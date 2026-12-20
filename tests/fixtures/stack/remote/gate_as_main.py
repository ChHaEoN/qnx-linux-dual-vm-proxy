"""The T7b driver (tests/test_sdv_stack.py): sdv/stack/stack.py's remote gate run as the module `__main__`, as a script would.

    python3 gate_as_main.py <stack.py> <case.json>

The stack's code runs as the module `__main__`, with the script's directory first on sys.path and no module named `stack`
loaded, which is how the interpreter starts `python3 sdv/stack/stack.py`; its main() is not run (a whole replay needs Docker,
vcan0 and the containers). Then remote_verdicts() on the case's reply log, recording and contract, and replay_gates() on the
case's result with that verdict in it, are called on that module. The case's break_step3 makes `import step3` fail
(sys.modules["step3"] = None: ImportError). Prints one JSON object, {"remote_verdicts", "gates", "stack_is_main"}, and exits
0 when every gate holds, 1 otherwise."""
import json
import sys
import types
from pathlib import Path

stack_py = Path(sys.argv[1]).resolve()
case = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
sys.path[0] = str(stack_py.parent)
sys.modules.pop("stack", None)
if case.get("break_step3"):
    sys.modules["step3"] = None  # type: ignore[assignment]
mod = types.ModuleType("__main__")
mod.__file__ = str(stack_py)
sys.modules["__main__"] = mod
code = compile(stack_py.read_text(encoding="utf-8"), str(stack_py), "exec")
mod.__dict__["__name__"] = "__rm_gate_driver__"      # the module's code runs; its `if __name__ == "__main__":` does not
exec(code, mod.__dict__)
mod.__dict__["__name__"] = "__main__"
contract = types.SimpleNamespace(CATALOG_DIGEST=int(case["catalog_digest"]), __file__=case["contract_file"])
rv = mod.remote_verdicts(Path(case["replay_dir"]), dict(case["clock"]), Path(case["rec_dir"]), case["line"], case["rec_sha256"],
                         contract)
gates = mod.replay_gates(dict(case["result"], remote_verdicts=rv))
print(json.dumps({"remote_verdicts": rv, "gates": gates, "stack_is_main": sys.modules.get("stack") is mod}, sort_keys=True))
sys.exit(0 if all(gates.values()) else 1)
