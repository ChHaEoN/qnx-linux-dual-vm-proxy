"""The converter from a query's pages to the view's series (sdv/cloud/twin_series.py).

No call is made and no state directory is read: the pages are written here by hand, in the form the service's documentation
gives a reply of get-query-results, with documentation values. Held: the cells and their order, an empty cell, rows out of order
and given twice; a cut, missing, extra or partial page, another column set, another car, a cell off its form and two drives in
one result refused with nothing written; and that the view shows what the converter writes.

Does not demonstrate: that the account answers in this form.
"""
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "cloud" / "twin_view"
THING = "example-" + "thing-a"
T0 = 1767225600000                              # 2026-01-01 00:00 UTC
COLUMNS = ["thing", "t_ms", "speed", "gear", "hazard", "rx_ms"]


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


TS = _load("sdv_cloud_twin_series_under_test", REPO / "sdv" / "cloud" / "twin_series.py")


def sample(k: int, *cells: Optional[str], thing: str = THING, t: Optional[str] = None, rx: Optional[str] = None) -> List[Optional[str]]:
    return [thing, t if t is not None else "%d" % (T0 + k * 1000)] + list(cells) + [rx if rx is not None else "%d" % (T0 + 60000)]


def page(rows: List[List[Optional[str]]], more: bool = False, columns: Optional[List[str]] = None) -> Dict[str, Any]:
    names = COLUMNS if columns is None else columns
    doc: Dict[str, Any] = {"ResultSet": {
        "Rows": [{"Data": [{} if c is None else {"VarCharValue": c} for c in row]} for row in rows],
        "ResultSetMetadata": {"ColumnInfo": [{"Name": n, "Type": "varchar" if n == "thing" else "double"} for n in names]}}}
    return dict(doc, NextToken="example-token") if more else doc


HEAD: List[Optional[str]] = list(COLUMNS)
GOOD = [page([HEAD, sample(2, "18.5", "2.0", "1.0"), sample(0, "36.0", "1.0", "0.0", t="1.7672256E12")], more=True),
        page([sample(1, "30.25", None, "0.0"), sample(3, None, None, None), sample(2, "18.5", "2.0", "1.0")])]


def left(tmp_path: Path, replies: List[Any], car: int = 0, **query: Any) -> Path:
    d = tmp_path / "query"
    d.mkdir()
    for k, doc in enumerate(replies, 1):
        (d / ("page-%04d.json" % k)).write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="ascii")
    (d / "query.json").write_text(json.dumps(dict({"v": 1, "car": car, "thing": THING, "pages": len(replies)}, **query)), encoding="ascii")
    return d


def refused(d: Path, tmp_path: Path, capsys: Any, words: str) -> None:
    out = tmp_path / "series.json"
    assert TS.main(["--in", str(d), "--out", str(out)]) == 2
    said = capsys.readouterr()
    assert words in said.err and said.err.count("\n") == 1 and said.out == ""
    assert THING not in said.err and str(tmp_path) not in said.err and "other-thing" not in said.err
    assert not out.exists() and not list(tmp_path.glob(".*.tmp"))


def test_two_pages_make_the_stored_form_in_the_order_of_time(tmp_path: Path, capsys: Any) -> None:
    out = tmp_path / "series.json"
    assert TS.main(["--in", str(left(tmp_path, GOOD, car=2)), "--out", str(out)]) == 0, capsys.readouterr().err
    text = out.read_text(encoding="ascii")
    assert json.loads(text) == {"v": 1, "local": False, "car": 2, "paths": list(TS.TV.SERIES_PATHS), "rows": [
        [T0, 36.0, 1, 0], [T0 + 1000, 30.25, None, 0], [T0 + 2000, 18.5, 2, 1]]}
    assert '[%d,36.0,1,0]' % T0 in text and THING not in text


def test_one_joined_reply_without_the_columns_description_is_taken() -> None:
    doc = page([HEAD, sample(0, "-3.5E-1", "-1.0", "0.0")])
    del doc["ResultSet"]["ResultSetMetadata"]
    assert TS.convert([doc], THING, 0)[0]["rows"] == [[T0, -0.35, -1, 0]]


def test_a_result_with_no_row_is_an_empty_series() -> None:
    assert TS.convert([page([HEAD])], THING, 0)[0]["rows"] == []


def test_a_result_that_is_not_whole_is_refused(tmp_path: Path, capsys: Any) -> None:
    d = left(tmp_path, GOOD[:1])
    refused(d, tmp_path, capsys, "the result is not whole")
    (d / "page-0002.json").write_text(json.dumps(GOOD[1]), encoding="ascii")
    refused(d, tmp_path, capsys, "the pages are not the ones")                              # one more than was counted
    (d / "query.json").write_text(json.dumps({"v": 1, "car": 0, "thing": THING, "pages": 2}), encoding="ascii")
    (d / "page-0002.json").write_text(json.dumps(GOOD[1])[:-20], encoding="ascii")
    refused(d, tmp_path, capsys, "may be cut")
    (d / "page-0002.json").rename(d / "page-0003.json")
    refused(d, tmp_path, capsys, "the pages are not the ones")
    (d / "query.json").unlink()
    refused(d, tmp_path, capsys, "query.json cannot be read")


def test_an_early_end_between_the_pages_is_refused(tmp_path: Path, capsys: Any) -> None:
    refused(left(tmp_path, [page([HEAD]), page([])]), tmp_path, capsys, "before the last")


@pytest.mark.parametrize("doc,words", [
    (page([["thing", "t_ms", "speed", "gear"], [THING, "%d" % T0, "1.0", "1.0"]], columns=COLUMNS[:4]), "columns are not"),
    (page([HEAD], columns=["thing", "t_ms", "gear", "speed", "hazard", "rx_ms"]), "columns are not"),
    (page([HEAD, sample(0, "1.0", "1.0")]), "another width"),
    (page([["thing", "t_ms", "gear", "speed", "hazard", "rx_ms"]]), "does not name"),
    (page([sample(0, "1.0", "1.0", "0.0")]), "does not name"),
    (page([]), "does not name"),
    ({"ResultSet": []}, "not a reply"), ([], "not a reply"), ('{"ResultSet": {}, "ResultSet": {}}', "does not parse"),
    (page([HEAD, sample(0, "20.0", "1.0", "0.0"), sample(1, "20.0", "1.0", "0.0", thing="other-thing")]), "another car"),
    (page([HEAD, sample(0, "20.0", "1.0", "0.0", thing=THING + " ")]), "another car"),
    (page([HEAD, [None, "%d" % T0, "20.0", "1.0", "0.0", "%d" % T0]]), "another car"),
    (page([HEAD, sample(0, "20.0", "1.0", "0.0"), sample(0, "21.0", "1.0", "0.0")]), "two rows of one time"),
    (page([HEAD, sample(0, "1.0", "1.5", "0.0")]), "a gear cell is not a whole number"),
    (page([HEAD, sample(0, "NaN", "1.0", "0.0")]), "a speed cell"), (page([HEAD, sample(0, "1_0", "1.0", "0.0")]), "a speed cell"),
    (page([HEAD, sample(0, "1.0", "1.0", "true")]), "a hazard cell"), (page([HEAD, sample(0, "1.0E300", "1.0", "0.0")]), "a speed cell"),
    (page([HEAD, sample(0, "1.0", "1.0", "0.0", t="1767225600")]), "Unix milliseconds"),
    (page([HEAD, sample(0, "1.0", "1.0", "0.0", t="1.7672256005E9")]), "a time cell"),
])
def test_a_result_off_the_form_or_of_another_car_is_refused(tmp_path: Path, capsys: Any, doc: Any, words: str) -> None:
    refused(left(tmp_path, [doc]), tmp_path, capsys, words)


@pytest.mark.parametrize("change", [{"v": 2}, {"car": 1}, {"car": True}, {"thing": ""}, {"pages": 0}, {"note": "x"}])
def test_a_query_file_off_its_form_is_refused(tmp_path: Path, capsys: Any, change: Dict[str, Any]) -> None:
    refused(left(tmp_path, [page([HEAD])], **change), tmp_path, capsys, "query.json is not of its form")


def test_the_series_never_lands_in_a_work_tree(tmp_path: Path, capsys: Any) -> None:
    out = REPO / "sdv" / "cloud" / "series-of-a-test.json"
    assert TS.main(["--in", str(left(tmp_path, GOOD)), "--out", str(out)]) == 2 and not out.exists()
    assert "work tree" in capsys.readouterr().err


def test_a_series_the_view_would_not_take_is_refused(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(TS.TV, "SERIES_MAX_BYTES", 100)
    refused(left(tmp_path, GOOD), tmp_path, capsys, "shorter time")


def test_the_view_shows_the_converted_drive(tmp_path: Path, capsys: Any) -> None:
    rows = [sample(k, "36.5", "2.0", "1.0" if 10 <= k < 15 else "0.0") for k in range(30)]
    series, state, out = tmp_path / "series.json", tmp_path / "state", tmp_path / "twin.html"
    assert TS.main(["--in", str(left(tmp_path, [page([HEAD] + rows[15:], more=True), page(rows[:15])])), "--out", str(series)]) == 0
    state.mkdir()
    (state / "literals.json").write_text(json.dumps({"v": 1, "literals": {"thing": [THING]}}), encoding="ascii")
    assert TS.TV.main(["render", "--in", str(FIXTURES), "--out", str(out), "--state-dir", str(state), "--series", str(series)]) == 0
    text = out.read_text(encoding="ascii")
    assert re.findall(r'<td class="k">hazard-on</td><td class="v">([^<]*)<', text) == ["0:10 to 0:15"] and THING not in text
    assert "THE LAST DRIVE IN THE STORED TELEMETRY" in text


def test_a_drive_stamped_by_a_fast_clock_is_left_out_and_said(tmp_path: Path, capsys: Any) -> None:
    day = 86400 * 1000
    real = [sample(k, "36.5", "2.0", "0.0", rx="%d" % (T0 + k * 1000)) for k in range(3)]
    fast = [sample(0, "50.0", "2.0", "0.0", t="%d" % (T0 + 30 * day + k * 1000), rx="%d" % (T0 - day)) for k in range(4)]
    out = tmp_path / "series.json"
    assert TS.main(["--in", str(left(tmp_path, [page([HEAD] + fast + real)])), "--out", str(out)]) == 0
    assert [r[0] for r in json.loads(out.read_text(encoding="ascii"))["rows"]] == [T0, T0 + 1000, T0 + 2000]
    assert capsys.readouterr().out == "twin_series: the series is written; samples left out, stamped later than they arrived: 4\n"


def test_a_sample_up_to_a_minute_ahead_of_its_arrival_stays_and_one_that_arrived_late_too() -> None:
    rows = [sample(0, "1.0", "1.0", "0.0", rx="%d" % rx) for rx in (T0 - 60000,)]
    rows.append(sample(1, "2.0", "1.0", "0.0", rx="%d" % (T0 + 7 * 86400 * 1000)))
    rows.append(sample(2, "3.0", "1.0", "0.0", rx="%d" % (T0 + 2000 - 60001)))
    doc, ahead = TS.convert([page([HEAD] + rows)], THING, 0)
    assert [r[1] for r in doc["rows"]] == [1.0, 2.0] and ahead == 1


@pytest.mark.parametrize("rx, words", [("1767225600", "a time is not one in Unix milliseconds"), ("x", "a rx_ms cell is not a number"),
                                       ("1.5", "a rx_ms cell is not a whole number")])
def test_an_arrival_that_is_no_time_is_refused(tmp_path: Path, capsys: Any, rx: str, words: str) -> None:
    refused(left(tmp_path, [page([HEAD, sample(0, "1.0", "1.0", "0.0", rx=rx)])]), tmp_path, capsys, words)
