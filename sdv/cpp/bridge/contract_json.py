#!/usr/bin/env python3
"""contract_json.py -- the kind 4 contract as JSON for the C++ claim bridge (sdv/cpp/bridge; the cpp-rewrite plan's CPP-B).

The C++ bridge does not execute Python, so the kind 4 contract (vss_contract.py, written by sdv/vss/generate.py) reaches
it as JSON, baked beside the .py in the runtime image. This converter loads vss_contract.py through
sdv/frame/vssframe.py's load_contract, so the loader's rules stay in one place, and writes vss_contract.json:

    python3 sdv/cpp/bridge/contract_json.py SRC_VSS_CONTRACT_PY OUT_VSS_CONTRACT_JSON

exit 0 with the file written, 2 with `contract_json: refused: ...` on stderr and nothing written (a contract the
loader refuses, an output that exists, a value JSON cannot carry). The document is one compact JSON object, the form of
sdv/ctlcpp/contract_json.py:

    {"format": "bridgecpp-contract", "version": 1, "source_sha256": <sha256 of SRC's bytes>, "module": {...}}

and "module" holds the module's names the bridge reads (NAMES), each present exactly when the module has it. Tuples
become arrays; a dict's int keys become their decimal strings, in ascending order (ATTRIBUTION_SPREAD_MS); ints stay
ints and floats stay floats, because the bridge's checks tell them apart (l_mm, run_window_max_ms, AGE_MAX_MS). The C++
re-checks the slot UIDs' count, the FNV digest and each compiled profile's rules on what it reads, and refuses the JSON
when source_sha256 is not the sha256 of the vss_contract.py beside it; it reports source_sha256 as the contract's
sha256, which is what the Python bridge reports (the .py's bytes).

Standard library only (and vssframe.py, loaded from sdv/frame). Does not demonstrate: that the C++ reads the JSON as the
Python reads the module (tests/test_sdv_bridgecpp.py's shared vectors hold that).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Optional, Sequence

FRAME_DIR = Path(__file__).resolve().parents[2] / "frame"
DOC_FORMAT = "bridgecpp-contract"
DOC_VERSION = 1
NAMES = ("FORMAT", "PROJECT_BRANCH", "SLOT_PATHS", "SLOT_DATATYPES", "SLOT_UIDS", "CATALOG_DIGEST", "AGE_MAX_MS",
         "SPREAD_EXCEEDED_MS", "ATTRIBUTION_SPREAD_MS", "DEG_PER_RAD", "RAD_PER_DEG", "M_PER_MM", "PROFILES",
         "COMPILED_PROFILE_IDS")
INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1


class ConvertError(ValueError):
    """A contract this converter does not write."""


def vssframe() -> ModuleType:
    """sdv/frame/vssframe.py, imported by name from its own directory, no bytecode."""
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        if str(FRAME_DIR) not in sys.path:
            sys.path.insert(0, str(FRAME_DIR))
        return importlib.import_module("vssframe")
    finally:
        sys.dont_write_bytecode = saved


def _value(x: Any, where: str) -> Any:
    """A module value as JSON: None, a bool, an int inside int64, a float, a str, a tuple or list (an array), a dict with
    str keys or int keys (an object; int keys as decimal strings, ascending). Anything else is refused."""
    if x is None or isinstance(x, (bool, str, float)):
        return x
    if isinstance(x, int):
        if not INT64_MIN <= x <= INT64_MAX:
            raise ConvertError("%s: the int %d is outside int64, which the C++ bridge reads" % (where, x))
        return x
    if isinstance(x, (tuple, list)):
        return [_value(v, "%s[%d]" % (where, i)) for i, v in enumerate(x)]
    if isinstance(x, dict):
        if all(isinstance(k, int) and not isinstance(k, bool) for k in x):
            return {str(k): _value(x[k], "%s[%d]" % (where, k)) for k in sorted(x)}
        if not all(isinstance(k, str) for k in x):
            raise ConvertError("%s: a dict whose keys are neither all str nor all int" % where)
        return {k: _value(v, "%s.%s" % (where, k)) for k, v in x.items()}
    raise ConvertError("%s: a %s, which JSON does not carry" % (where, type(x).__name__))


def module_dict(mod: Any) -> Dict[str, Any]:
    """The "module" object for a module, without judging it: each of NAMES the module has."""
    return {name: _value(getattr(mod, name), name) for name in NAMES if hasattr(mod, name)}


def dumps(doc: Dict[str, Any]) -> str:
    """One compact line, ASCII, floats by their repr."""
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=True, allow_nan=True) + "\n"


def convert(src: Path, out: Path) -> Dict[str, Any]:
    """Load src's directory through vssframe.load_contract (a refusal is a ConvertError) and write out, which must not
    exist."""
    vf = vssframe()
    src = Path(src)
    if src.name != "vss_contract.py":
        raise ConvertError("%s is not a vss_contract.py" % src)
    try:
        mod = vf.load_contract(src.parent)
    except vf.ContractError as err:
        raise ConvertError(str(err)) from None
    doc = {"format": DOC_FORMAT, "version": DOC_VERSION, "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
           "module": module_dict(mod)}
    text = dumps(doc)
    try:
        with open(out, "x", encoding="ascii", newline="\n") as f:
            f.write(text)
    except FileExistsError:
        raise ConvertError("%s exists (the JSON is written once, never over another)" % out) from None
    except OSError as err:
        raise ConvertError("%s cannot be written: %s" % (out, err)) from None
    return doc


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="contract_json.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", help="the kind 4 contract vss_contract.py")
    ap.add_argument("out", help="the vss_contract.json to write (it must not exist)")
    args = ap.parse_args(argv)
    try:
        convert(Path(args.src), Path(args.out))
    except ConvertError as err:
        print("contract_json: refused: %s" % err, file=sys.stderr, flush=True)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
