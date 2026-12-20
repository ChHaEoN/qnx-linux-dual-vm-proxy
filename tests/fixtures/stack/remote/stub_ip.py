"""A stand-in for `ip` (tests/test_sdv_stack.py): the test copies it to a directory of its own as `ip`, marks it
executable and puts that directory first on PATH. `ip -j -4 addr show` prints the file RM_STUB_IP_ADDR names; `ip -j route
get ADDR` prints the file RM_STUB_IP_ROUTE names, with the exit status RM_STUB_IP_ROUTE_RC gives (0 when unset). Every
call's argument vector is appended to the file RM_STUB_IP_LOG names, one JSON list a line. Anything else exits 2."""
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["RM_STUB_IP_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
if args == ["-j", "-4", "addr", "show"]:
    with open(os.environ["RM_STUB_IP_ADDR"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(0)
if args[:3] == ["-j", "route", "get"] and len(args) == 4:
    with open(os.environ["RM_STUB_IP_ROUTE"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(int(os.environ.get("RM_STUB_IP_ROUTE_RC", "0")))
sys.exit(2)
