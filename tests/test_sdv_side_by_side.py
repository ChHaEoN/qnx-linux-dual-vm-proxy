"""test_sdv_side_by_side.py -- the drill of two applications beside each other (sdv/drill/side_by_side.py), on stand-ins.

Does not demonstrate: the two real images beside each other; that is the drill's own run, on a host with the stack up.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdv" / "drill"))
import side_by_side as sbs  # noqa: E402

sys.dont_write_bytecode = _saved

ONE, TWO = "hard-brake-hazard", "overspeed-warning"


def manifest(app: str) -> Dict[str, Any]:
    return {"host_role": "pc", "arch": "amd64", "scenarios": [], "components": [
        {"name": app, "class": "app", "app_version": v, "image_id": "%s %s" % (app, v)} for v in (sbs.GOOD, sbs.NEXT, sbs.BROKEN)]}


class World:
    """The updaters and the two applications: a request is answered at the next second, and each app beats once a second."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.spool, self.status, self.t, self.n = tmp / "desired.json", tmp / "status.json", 0.0, 0
        self.has: Dict[str, str] = {}
        self.seq: Dict[str, int] = {ONE: 0, TWO: 0}
        self.asked: List[str] = []
        self.quiet: List[str] = []               # apps whose heartbeat stands still
        self.again: List[str] = []               # apps that start anew at each request
        monkeypatch.setattr(sbs, "beat", lambda _source, app: {"image_id": self.has[app], "seq": self.seq[app]})

    def sleep(self, s: float) -> None:
        self.t += s
        for a in self.has:
            self.seq[a] += a not in self.quiet
        if self.spool.exists() and int(self.t) % 4 == 0:
            image = json.loads(self.spool.read_bytes())["image_id"]
            self.spool.unlink()
            self.asked.append(image)
            app = image.split()[0]
            for a in self.again:
                self.seq[a] = 0
            broken = image.endswith(sbs.BROKEN)
            self.has[app] = self.has[app] if broken else image
            self.n += 1
            self.status.write_text(json.dumps({"image_id": self.has[app], "scenario": None, "result": "rolled-back" if broken else "applied"})
                                   + "\n" * self.n, encoding="utf-8")

    def run(self) -> Dict[str, Any]:
        m = sbs.merged(manifest(ONE), manifest(TWO))
        return sbs.run(m, self.spool, self.status, None, 60.0, clock=lambda: self.t, sleep=self.sleep)


def test_the_merged_manifest_gives_the_second_app_a_place():
    m = sbs.merged(manifest(ONE), manifest(TWO))
    assert m["places"] == [TWO] and [c["name"] for c in m["components"]] == [ONE] * 3 + [TWO] * 3
    for a, b in ((manifest(ONE), manifest(ONE)), (manifest(ONE), dict(manifest(TWO), arch="arm64"))):
        with pytest.raises(ValueError):
            sbs.merged(a, b)


def test_each_app_is_updated_and_rolled_back_beside_the_other(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    res = w.run()
    assert res["verdict"] == "ok", res
    assert w.asked == ["%s %s" % (a, v) for v in (sbs.GOOD, sbs.NEXT, sbs.BROKEN) for a in (ONE, TWO)]
    assert [s["other"] for s in res["steps"]] == [None, ONE, TWO, ONE, TWO, ONE] and all(s["rises"] >= 2 for s in res["steps"][1:])
    assert w.has == {ONE: "%s %s" % (ONE, sbs.NEXT), TWO: "%s %s" % (TWO, sbs.NEXT)}


@pytest.mark.parametrize("what, says", [("quiet", "no rising heartbeat"), ("again", "started again")])
def test_a_step_that_disturbs_the_other_app_is_not_ok_and_ends_the_drill(tmp_path, monkeypatch, what, says):
    w = World(tmp_path, monkeypatch)
    getattr(w, what).append(ONE)
    res = w.run()
    assert res["verdict"] == "not ok" and len(res["steps"]) == 2 and says in " ".join(res["steps"][-1]["why"])


def test_a_heartbeat_that_stands_still_or_comes_from_another_image_is_named():
    w = sbs.Watch("a", 0.0)
    w.look({"image_id": "a", "seq": 1}, 1.0)
    w.look(None, 1.0 + sbs.GAP_S)
    assert w.why == ""
    w.look(None, 1.5 + sbs.GAP_S)
    assert w.why == "its heartbeat stood still"
    w = sbs.Watch("a", 0.0)
    w.look({"image_id": "b", "seq": 1}, 1.0)
    assert w.why == "it reports another image"
