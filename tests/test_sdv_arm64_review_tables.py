"""test_sdv_arm64_review_tables.py -- sdv/arm64/review_tables.py and the overspeed app's REVIEWED entry in arm64.py.

A synthetic arm64 ELF holds the three tables in its executable section: its entry is made and excepts it, while other bytes
of the same file, or one more flagged word, still fail the A72 rule. The committed entry is held to the pinned binary's sha256,
and to the binary itself where the C++ build's cache has it. Does not demonstrate: that control never reaches a table.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path
from typing import Any, Dict, List

import pytest

import test_sdv_arm64 as ta
from test_sdv_arm64 import NOP, RET, SWPA, a64, arm64, make_elf

import review_tables as rt

IMAGE, PATH = "overspeed-warning", "app/bin/sdv-overspeed-warning"
PIN = json.loads((ta.STACK_DIR / "images.json").read_text(encoding="utf-8"))["cppbuild"]["binaries"]["arm64"]["sdv-overspeed-warning"]


@pytest.fixture(scope="module")
def tables() -> List[int]:
    data = b"".join(t for t, _what in rt.definitions())
    return list(struct.unpack("<%dI" % (len(data) // 4), data))


def elf(tables: List[int], *tail: int) -> bytes:
    return make_elf([NOP] * 9 + [RET] + tables + [RET, *tail, RET], [])


def record(data: bytes) -> Dict[str, Any]:
    col = a64.Collector()
    col.blob("L2:" + PATH, data)
    return {"summary": col.summary(), "objects": col.objects}


def problems(data: bytes) -> List[str]:
    rest, _taken, why = arm64.reviewed_split(record(data), IMAGE)
    return a64.clean(rest) + why


def reviewed_as(data: bytes) -> Dict[str, Dict[str, Any]]:
    held, loose = rt.review(data)
    assert loose == []
    return {hashlib.sha256(data).hexdigest(): {"path": PATH, "image": IMAGE, "tables": tuple(t for t, _w in held),
                                               "words": tuple(w for _t, ws in held for w in ws)}}


def test_the_sha2_constants_and_the_first_table_point_are_the_published_values():
    k256, k512, p256 = rt.round_constants(64, 32), rt.round_constants(80, 64), rt.p256_table()
    assert struct.unpack("<2I", k256[:8]) == (0x428A2F98, 0x71374491) and struct.unpack("<I", k256[-4:])[0] == 0xC67178F2
    assert struct.unpack("<Q", k512[:8])[0] == 0x428A2F98D728AE22 and struct.unpack("<Q", k512[-8:])[0] == 0x6C44198C4A475817
    x = int.from_bytes(bytes(p256[64 * b] for b in range(32)), "little")
    assert len(p256) == 37 * 64 * 64 and x * pow(2**256, -1, rt.P) % rt.P == rt.G[0]


def test_a_reviewed_binary_passes_and_another_hash_or_one_more_flagged_word_fails(tables, monkeypatch):
    data = elf(tables, NOP)
    assert problems(data)                                                   # unreviewed: gated
    monkeypatch.setattr(arm64, "REVIEWED", reviewed_as(data))
    assert problems(data) == []
    other = elf(tables, RET)                                                # the same flagged words in other bytes
    assert a64.flagged_words(record(other)["objects"][0]) == a64.flagged_words(record(data)["objects"][0])
    assert any("unguarded" in p for p in problems(other))
    more = elf(tables, SWPA)                                                # one more word, even listed under its own hash
    entry = dict(next(iter(arm64.REVIEWED.values())))
    monkeypatch.setattr(arm64, "REVIEWED", {hashlib.sha256(more).hexdigest(): entry})
    assert any("not in the review" in p for p in problems(more)) and any("unguarded" in p for p in problems(more))


def test_the_script_prints_the_entry_and_refuses_a_word_outside_the_tables(tables, tmp_path, capsys):
    good, bad, none = tmp_path / "good", tmp_path / "bad", tmp_path / "none"
    good.write_bytes(elf(tables, NOP))
    bad.write_bytes(elf(tables, SWPA))
    none.write_bytes(elf([NOP], NOP))
    args = ["--image", IMAGE, "--path", PATH]
    want = reviewed_as(good.read_bytes())
    assert rt.main([str(good)] + args, listed={}) == 0
    assert eval("{" + capsys.readouterr().out + "}") == want                # noqa: S307 -- the script's own output
    assert rt.main([str(good)] + args, listed=want) == 0
    sha = next(iter(want))
    assert rt.main([str(good)] + args, listed={sha: dict(want[sha], words=())}) == 1
    capsys.readouterr()
    assert rt.main([str(bad)] + args, listed={}) == 1 and capsys.readouterr().out == ""
    assert rt.main([str(none)] + args, listed={}) == 2
    changed = list(tables)
    changed[5000] ^= 1 << 7                                                 # one bit of the P-256 table: no longer the table
    bad.write_bytes(elf(changed, NOP))
    assert rt.main([str(bad)] + args, listed={}) == 1


def test_the_committed_entry_is_the_pinned_binarys():
    """Red after a new pin: make the entry anew (review_tables.py's docstring has the command)."""
    assert [sha for sha, e in arm64.REVIEWED.items() if e["image"] == IMAGE] == [PIN["sha256"]]
    cache = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
    binary = cache / "arm64" / "sdv-overspeed-warning" / PIN["sources_sha256"] / "sdv-overspeed-warning"
    if not binary.is_file():
        pytest.skip("the C++ build's cache has no arm64 binary of the pinned sources")
    data = binary.read_bytes()
    assert reviewed_as(data) == {PIN["sha256"]: arm64.REVIEWED[PIN["sha256"]]}
