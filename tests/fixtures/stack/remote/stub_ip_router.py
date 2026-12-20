"""A stand-in for `ip` (tests/test_sdv_stack.py, the check-only entry): the test copies it to a directory of its own as
`ip`, marks it executable and puts that directory first on PATH. `ip -j route get ADDR` prints the file CS4P4_STUB_IP_ROUTE
names; `ip -j -4 route show dev DEV` prints the file CS4P4_STUB_IP_LINK names. Every call's argument vector is appended to
the file CS4P4_STUB_IP_LOG names, one JSON list a line. Anything else exits 2."""
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["CS4P4_STUB_IP_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
if args[:3] == ["-j", "route", "get"] and len(args) == 4:
    with open(os.environ["CS4P4_STUB_IP_ROUTE"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(0)
if args[:5] == ["-j", "-4", "route", "show", "dev"] and len(args) == 6:
    with open(os.environ["CS4P4_STUB_IP_LINK"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(0)
sys.exit(2)
