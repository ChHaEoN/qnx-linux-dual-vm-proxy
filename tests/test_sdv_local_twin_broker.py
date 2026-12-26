"""A replay's vehicle values through the connector into the twin view, on this host alone (sdv/cloud/local_twin.py,
sdv/cloud/twin_view.py, the stack's --connector).

OPT-IN: skipped unless SDV_CONNECTOR_BROKER=1, on POSIX with docker, exactly as tests/test_sdv_connector_broker.py,
whose fixtures and helpers this file uses (the throwaway CA, the internal Docker network, the pinned test broker, the
observer, the slice). It needs what that file's full local slice needs: the connector image by its pinned ID, sudo -n
for vcan0, the sim venv and the recording.

NO CLOUD. The path is: the recording replayed on vcan0, the feeder, the pinned databroker, the hazard app, the
connector image, the local test broker; the observer's capture is written out as `<topic> <hex>` lines; local_twin.py
folds it into the two shadow documents; twin_view.py renders the page from them. Held here:
  * the page made after the stop has no row for a CAN-fed leaf: the feed's writer is gone, so the stop's document says null
    (test_sdv_connector_broker.py's assert_the_feeds_end). It keeps the row
    of the wheelbase, and the app's rows are the app's last heartbeat record;
  * the page of the moment before, made from the same capture with the last samples in the place of the stop's document,
    has a row for each CAN-fed leaf, with the databroker's last served value of it in this replay (the witness's log). The
    replay is hardly longer than the shadow's interval, so no document of the connector's own is sure to hold them;
  * the history section shows a drive from the run's own telemetry batches, and every speed, gear and hazard cell of
    the series is a value the databroker served;
  * the documents and the page hold no name of the device directory (the placeholder thing, the rule, the address);
  * the fold refused no update.
With SDV_LOCAL_TWIN_PAGE set to a file path outside every work tree, the page is also written there, for a person to
open; nothing else leaves pytest's temporary directory.

Does not demonstrate: anything of the account or of the shadow service (the fold is our reading of its merge); the
arm64 image; any timing. Every vehicle value is the recording's simulated one.
"""
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import test_sdv_connector_broker as B
from test_sdv_connector_broker import image, network, parts, pki  # noqa: F401 -- that file's fixtures, by name

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
pytestmark = B.pytestmark


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def table(page: str, section: str) -> Dict[str, List[str]]:
    body = page.split('<section id="%s">' % section, 1)[1].split("</section>", 1)[0]
    rows = re.findall(r'<tr><td class="l">[^<]*</td><td class="k">([^<]*)</td>((?:<td class="v">[^<]*</td>)+)</tr>', body)
    return {k: re.findall(r'<td class="v">([^<]*)</td>', cells) for k, cells in rows}


def test_a_replays_values_reach_the_twin_view_through_the_connector_and_a_local_fold(image, pki, network, parts, tmp_path):  # noqa: F811
    LT = _load("sdv_cloud_local_twin_for_the_broker_run", REPO / "sdv" / "cloud" / "local_twin.py")
    TV = _load("sdv_cloud_twin_view_for_the_broker_run", REPO / "sdv" / "cloud" / "twin_view.py")
    allow = B.frozen_allowlist()
    B.start_broker(pki, tmp_path / "conf")
    s = B.Slice(image, pki, tmp_path, "local-twin-view")
    result = s.run()
    assert result["witness_values"]["ok"] and result["connector"]["ok"] and result["connector"]["exit"] == 0
    messages = [m for m in list(s.obs.messages) if m[0] in B.PUBLISH]
    B.assert_only_the_allowlist(messages, allow)

    state = tmp_path / "view-state"
    state.mkdir()
    (state / "literals.json").write_text(json.dumps({"v": 1, "literals": {"thing": [B.THING], "rule": [B.RULE]}}), encoding="ascii")

    def rendered(name: str, received: List[Any]) -> Any:
        """(the folded documents' directory, the page's file) of a capture, by the two programs' own command lines."""
        capture = tmp_path / (name + "-capture.txt")
        capture.write_text("".join("%s %s\n" % (topic, payload.hex()) for topic, payload in received), encoding="ascii")
        out = tmp_path / (name + "-docs")
        out.mkdir()
        assert LT.main(["fold", "--capture", str(capture), "--thing", B.THING, "--out", str(out)]) == 0
        file = tmp_path / (name + ".html")
        assert TV.main(["render", "--in", str(out), "--out", str(file), "--state-dir", str(state), "--series", str(out / "series.json")]) == 0
        return out, file

    docs, page_file = rendered("twin", messages)
    _docs, counts = LT.fold(messages, B.THING)
    assert counts["refused"] == 0 and counts["vss"] >= 2 and counts["config"] == 1, counts

    page = page_file.read_text(encoding="utf-8")

    # the vehicle rows: none of a CAN-fed leaf, whose writer is gone, nor the wheelbase, which goes with them
    served = B.witness_values(s.replay)
    last = json.loads([payload for topic, payload in messages if topic == B.PUBLISH[1]][-1])["state"]["reported"]
    batches = [json.loads(payload) for topic, payload in messages if topic == B.TELEMETRY]
    samples = B.assert_the_feeds_end(batches, s.replay, last, parts.limits)
    vss = table(page, "vss")
    fed = [path for path, _label, _unit, _kind in TV.VSS_FIELDS if path in served]
    assert len(fed) >= 4, "the replay fed fewer leaves of the view than a drive does: %s" % sorted(served)
    assert not (set(fed) | {"Vehicle.Chassis.Wheelbase"}) & set(vss), vss
    # the moment before: the last samples in the place of the stop's document give each its row
    at = max(i for i, (topic, _payload) in enumerate(messages) if topic == B.PUBLISH[1])
    before = json.dumps({"state": {"reported": dict(last, **samples)}}).encode("ascii")
    before_docs, before_file = rendered("before", messages[:at] + [(B.PUBLISH[1], before)] + messages[at + 1:])
    driving = table(before_file.read_text(encoding="utf-8"), "vss")
    for path in fed:
        assert driving[path] == [TV.shown(served[path][-1])], path
    # the app's rows: its last heartbeat record, field by field
    heartbeat = result["appstate_first_last"][-1]
    app = table(page, "app")
    props = {leaf: prop for leaf, prop in allow.APPSTATE_FIELDS.items() if leaf in TV.APP_KIND}
    assert len(props) == len(TV.APP_FIELDS) == len(app), (sorted(app), sorted(props))
    for leaf, prop in props.items():
        assert app[leaf] == [TV.shown(heartbeat[prop])], leaf
    assert table(page, "absent") == {key: [why] for _label, key, why in TV.ABSENT} and table(page, "releases") == {}
    # the drive: the batches' own rows, each cell a value the databroker served
    _drive, taken = LT.series(messages, B.THING)
    assert taken["refused"] == 0 and taken["batches"] >= 1, taken
    rows = json.loads((docs / "series.json").read_text(encoding="ascii"))["rows"]
    for col, path in enumerate(TV.SERIES_PATHS, 1):
        cells = {r[col] for r in rows if r[col] is not None}
        if path in served:
            assert cells and cells <= {float(v) for v in served[path]}, path
    history = table(page, "history")
    assert history["top-speed"] == ["%.1f" % max((r[1] for r in rows if r[1] is not None), key=abs)] and '<polyline class="speed"' in page
    # nothing of the device directory in what was written
    for path in sorted(docs.iterdir()) + sorted(before_docs.iterdir()) + [page_file, before_file]:
        text = path.read_text(encoding="utf-8")
        for word in (B.ADDRESS, B.THING, B.RULE, "connector.env", "device.key"):
            assert word not in text, (path.name, word)

    keep = os.environ.get("SDV_LOCAL_TWIN_PAGE")
    if keep:
        assert TV.main(["render", "--in", str(docs), "--out", keep, "--state-dir", str(state),
                        "--series", str(docs / "series.json")]) == 0
    print("local twin view: after the stop the page shows %d vehicle rows, none of them CAN-fed, and %d app rows; with the last samples "
          "%d rows, %d of them CAN-fed and equal to the databroker's last value" % (len(vss), len(app), len(driving), len(fed)))
