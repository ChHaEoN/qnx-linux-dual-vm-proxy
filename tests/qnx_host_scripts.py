"""Which lines of a script for the QNX host ask for every mounted file system: `mount` with no argument, or `df` with no path.

The rule for a QNX host here: a script asks about the one path it needs (`df -k /tmp_discovery`), never about all of them.
tests/test_qnx_host_scripts.py holds this tree's scripts to it. By hand, for files outside the tree:

    python3 tests/qnx_host_scripts.py FILE...        prints each such line; exit 1 when there is one

It reads shell by its words, no more: a command put together from variables is not seen.
"""
import re
import sys
from pathlib import Path
from typing import List, Tuple

# where a command begins: a line, after ; & | ( { ` or a word of the shell's that a command follows
START = r"(?:^|[;&|({`]|\b(?:do|then|else|elif|if|while|until|exec|time|command)\s|!\s)\s*"
END = r"\s*(?:$|[;&|)}`<>]|\d>)"
BARE = re.compile(START + r"(?:/\S*/)?(mount|df(?:\s+-[A-Za-z]+)*)" + END)


def code(line: str) -> str:
    """The line without its comment and without the text in quotes, but with the commands that stand in double quotes."""
    out, k, quote, depth = "", 0, "", 0
    while k < len(line):
        c = line[k]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            k += 1
        elif quote == '"' and depth == 0:
            if c == '"':
                quote = ""
            elif line.startswith("$(", k):
                depth, k, out = 1, k + 1, out + "$("
            elif c == "`":
                out += c
                end = line.find("`", k + 1)
                end = end if end > 0 else len(line) - 1
                out, k = out + line[k + 1:end + 1], end
        else:
            if depth and c in "'\"":              # a text inside $(...) of a text
                k, out = line.find(c, k + 1) if line.find(c, k + 1) > 0 else len(line), out + "Q"
            elif depth:
                depth += {"(": 1, ")": -1}.get(c, 0)
                out += c
            elif c in "'\"":
                quote, out = c, out + "Q"             # one word stands for the text: `mount "$x"` has an argument
            elif c == "#" and (k == 0 or line[k - 1] in " \t;"):
                break
            else:
                out += c
        k += 1
    return out


def bare(text: str) -> List[Tuple[int, str]]:
    joined = re.sub(r"\\\r?\n", "  ", text)              # a line that goes on is one command; its number is the first line's
    return [(n, line.strip()) for n, line in enumerate(joined.splitlines(), 1) if BARE.search(code(line))]


def main(names: List[str]) -> int:
    found = [(name, n, line) for name in names for n, line in bare(Path(name).read_text(encoding="utf-8", errors="replace"))]
    for name, n, line in found:
        print("%s:%d: %s" % (Path(name).name, n, line))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) if len(sys.argv) > 1 else 2)
