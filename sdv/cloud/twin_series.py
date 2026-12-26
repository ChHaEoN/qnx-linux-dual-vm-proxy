#!/usr/bin/env python3
"""twin_series.py -- from the pages of one stored-telemetry query to the series twin_view.py's --series takes. Offline.

    python3 sdv/cloud/twin_series.py --in DIR --out FILE

  DIR   the query's replies and a note beside them, in the state directory:
          page-0001.json, page-0002.json, ...   each reply of `athena get-query-results`, as it came
          query.json                            {"v": 1, "car": K, "thing": NAME, "pages": N}, written last
  FILE  the series ({"v": 1, "local": false, "car": K, "paths": [...], "rows": [[t_ms, speed, gear, hazard], ...]}), outside
        every work tree. It holds no name. It is written to a temporary name and renamed into place.

THE QUERY gives the columns of COLUMNS, in that order: the thing, the sample's time in Unix milliseconds, the three cells,
and rx_ms, the service's time of the arrival in Unix milliseconds.
The table's cells are doubles, so a gear comes as 2.0 and a time as 1.7672256E12; an empty cell comes with no value.

LEFT OUT: a sample whose own time is more than twin_view.CLOCK_MS after its arrival. No sample is made after it arrives, so its
sender's clock was fast, and it would stand as the last drive until real time passes it. The last line says how many were left
out. A clock that was slow is not seen: a late arrival is also what a link that was down gives.

REFUSED WHOLE, nothing written: a page that is missing, is one too many or does not parse; a last page that says there is
more, or an earlier one that does not; another column, a missing one or another order; a row of another width; a row of
another thing than query.json's; a time, an arrival or a gear or hazard cell that is not a whole number, a time or an arrival
outside the view's range; two rows of one time with different cells; a series larger than the view takes. Rows out of order
are sorted, a row given twice counts once, and one with none of the three cells is left out. Whether a value is one its leaf
can hold is the view's to judge.

EXIT  0 written; 2 refused (one line on stderr that holds no value read, no name and no path).

Does not demonstrate: that the account's reply has this form (the tests' pages are written by hand from the documentation);
that the query found all that was sent; anything of the account. Nothing here opens a socket or runs a command.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
COLUMNS = ("thing", "t_ms", "speed", "gear", "hazard", "rx_ms")
QUERY = "query.json"
PAGE = "page-%04d.json"
PAGE_NAME = re.compile(r"page-.*\.json")
PAGE_MAX_BYTES = 64 << 20                       # design values, as the next two: the CLI may join all pages into one
PAGES_MAX = 9999
CELL_MAX = 1e15
NUMBER = re.compile(r"-?[0-9]{1,20}([.][0-9]{1,20})?(E-?[0-9]{1,3})?")


def _view() -> Any:
    """twin_view.py by its file: the series' form, its bounds and the work-tree check are read there."""
    name = "_sdv_twin_series_view"
    spec = importlib.util.spec_from_file_location(name, str(HERE / "twin_view.py"))
    if spec is None or spec.loader is None:
        raise ImportError("no twin_view.py beside this file")
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


TV = _view()


class SeriesError(Exception):
    """A refusal. Its text holds no value read, no name and no path."""


def _number(cell: Any, what: str, whole: bool) -> Any:
    """The number of one cell, or None for an empty one."""
    if cell is None:
        return None
    if not isinstance(cell, str) or not NUMBER.fullmatch(cell) or abs(float(cell)) > CELL_MAX:
        raise SeriesError("a %s cell is not a number" % what)
    value = float(cell)
    if not whole:
        return value
    if not value.is_integer():
        raise SeriesError("a %s cell is not a whole number" % what)
    return int(value)


def page_rows(page: Any) -> List[List[Any]]:
    """The cells of one reply's rows, as text or None."""
    result = page.get("ResultSet") if isinstance(page, dict) else None
    rows = result.get("Rows") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(rows, list):
        raise SeriesError("a page is not a reply of get-query-results")
    meta = result.get("ResultSetMetadata")
    if meta is not None:
        info = meta.get("ColumnInfo") if isinstance(meta, dict) else None
        if not isinstance(info, list) or [c.get("Name") if isinstance(c, dict) else None for c in info] != list(COLUMNS):
            raise SeriesError("a page's columns are not the query's")
    out = []
    for row in rows:
        cells = row.get("Data") if isinstance(row, dict) else None
        if not isinstance(cells, list) or len(cells) != len(COLUMNS) or not all(isinstance(c, dict) for c in cells):
            raise SeriesError("a page holds a row of another width than the query's")
        out.append([c.get("VarCharValue") for c in cells])
    return out


def convert(pages: Sequence[Any], thing: str, car: int) -> Tuple[Dict[str, Any], int]:
    """(the series from the replies in their order, every row held to `thing`; how many samples of a fast clock it leaves out)."""
    if not pages:
        raise SeriesError("there is no page")
    rows: List[List[Any]] = []
    for k, page in enumerate(pages):
        got = page_rows(page)
        more = bool(page.get("NextToken"))
        if more is (k == len(pages) - 1):
            raise SeriesError("the last page says there is more: the result is not whole" if more else "a page before the last says it is the last")
        rows += got
    if not rows or rows[0] != list(COLUMNS):
        raise SeriesError("the first row does not name the query's columns")
    at: Dict[int, List[Any]] = {}
    ahead = 0
    for name, t_cell, speed, gear, hazard, rx_cell in rows[1:]:
        if name != thing:
            raise SeriesError("a row is of another car than the query's")
        t, rx = _number(t_cell, "time", True), _number(rx_cell, "rx_ms", True)
        if t is None or not TV.T_RANGE[0] <= t <= TV.T_RANGE[1] or rx is None or not TV.T_RANGE[0] <= rx <= TV.T_RANGE[1]:
            raise SeriesError("a time is not one in Unix milliseconds")
        row = [t, _number(speed, "speed", False), _number(gear, "gear", True), _number(hazard, "hazard", True)]
        if all(c is None for c in row[1:]):
            continue
        if t > rx + TV.CLOCK_MS:
            ahead += 1
            continue
        if at.setdefault(t, row) != row:
            raise SeriesError("two rows of one time differ: more than one drive may be in the result")
    return {"v": TV.SERIES_VERSION, "local": False, "car": car, "paths": list(TV.SERIES_PATHS), "rows": [at[t] for t in sorted(at)]}, ahead


def _constant(_name: str) -> NoReturn:
    raise ValueError("not a JSON number")


def _load(path: Path, what: str) -> Any:
    try:
        if path.stat().st_size > PAGE_MAX_BYTES:
            raise SeriesError("%s is larger than a reply is" % what)
        data = path.read_bytes()
    except OSError as e:
        raise SeriesError("%s cannot be read (%s)" % (what, type(e).__name__)) from None
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=TV._no_repeats, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise SeriesError("%s does not parse: it may be cut" % what) from None


def run(in_value: str, out_value: str) -> int:
    """Write the series; how many samples of a fast clock it leaves out."""
    out = Path(os.path.abspath(out_value))
    if TV.REDACT.in_a_work_tree(out):
        raise SeriesError("--out would lie in a work tree")
    if not out.parent.is_dir() or out.is_dir():
        raise SeriesError("--out is not a file in a directory that exists")
    top = Path(in_value)
    query = _load(top / QUERY, QUERY)
    if not isinstance(query, dict) or set(query) != {"v", "car", "thing", "pages"} or type(query["v"]) is not int or query["v"] != 1 \
            or type(query["car"]) is not int or query["car"] not in TV.CARS or not isinstance(query["thing"], str) or not query["thing"] \
            or type(query["pages"]) is not int or not 1 <= query["pages"] <= PAGES_MAX:
        raise SeriesError("%s is not of its form" % QUERY)
    names = [PAGE % k for k in range(1, query["pages"] + 1)]
    if sorted(p.name for p in top.iterdir() if PAGE_NAME.fullmatch(p.name)) != names:
        raise SeriesError("the pages are not the ones %s counts" % QUERY)
    doc, ahead = convert([_load(top / name, "a page") for name in names], query["thing"], query["car"])
    data = (json.dumps(doc, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
    if len(data) > TV.SERIES_MAX_BYTES:
        raise SeriesError("the series is larger than the view takes: ask for a shorter time")
    tmp = out.with_name("." + out.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(out))
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise SeriesError("the series cannot be written (%s)" % type(e).__name__) from None
    return ahead


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(2, "twin_series: refused: the command line is not of the form (twin_series.py -h shows it)\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = Parser(prog="twin_series.py", description="From one query's pages to the series twin_view.py's --series takes.")
    ap.add_argument("--in", dest="in_dir", required=True, metavar="DIR", help="query.json and page-0001.json, ...")
    ap.add_argument("--out", required=True, metavar="FILE", help="the series, outside every work tree")
    args = ap.parse_args(argv)
    try:
        ahead = run(args.in_dir, args.out)
    except SeriesError as e:
        print("twin_series: refused: %s (nothing was written)" % e, file=sys.stderr)
        return 2
    except Exception as e:                      # noqa: BLE001 - the last net: its own message may name a path or quote a value
        print("twin_series: refused: stopped on an error no check names (%s)" % type(e).__name__, file=sys.stderr)
        return 2
    print("twin_series: the series is written%s" % ("; samples left out, stamped later than they arrived: %d" % ahead if ahead else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
