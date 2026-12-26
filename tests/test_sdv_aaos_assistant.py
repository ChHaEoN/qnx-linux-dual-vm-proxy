"""The cockpit app's on-device assistant (sdv/aaos/cockpit-app/assistant/, app/src/assistant/, sdv/aaos/assistant/),
read as text, and head.py on made vectors.

Held here, without a JDK or a model file:

- The switch: the module, its screen's sources and its dependency are in the build only behind the one property, and no
  file under app/src/main names the assistant.
- The route to a write: the assistant names no set call and makes no write; its screen writes in one place, from the
  Confirm button's tap, what the write model returned for the pending proposal; typing, a new sentence, Cancel
  and leaving the screen drop the proposal, and the end of a write does not touch the one shown. The module names no vehicle property.
- The keys and codes AssistantModel asks for are entries of the cockpit table, settable but for the speed unit.
- The manifest asks for no permission and does not mark the screen distraction optimised.
- The phrase lists: no phrase in both, every command in both languages, the labels those of the Kotlin enum.
- The head as built holds those labels, and head.py learns a made problem and writes the form Head.kt reads.

What this does NOT show: that the app builds, what the model answers (the JVM tests, on the PC only), or anything on a
device.
"""
from __future__ import annotations

import base64
import importlib.util
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType
from typing import Dict, List, Set, Tuple

import pytest

REPO = Path(__file__).resolve().parent.parent
AAOS = REPO / "sdv" / "aaos"
APP = AAOS / "cockpit-app"
LISTS = AAOS / "assistant"
MODULE = APP / "assistant" / "src" / "main"
MODULE_KT = MODULE / "kotlin" / "sdv" / "cockpit" / "assistant"
SCREEN = APP / "app" / "src" / "assistant" / "kotlin" / "sdv" / "cockpit" / "AssistantActivity.kt"
MODEL = SCREEN.with_name("AssistantModel.kt")
HEAD = MODULE / "resources" / "sdv" / "cockpit" / "assistant" / "head.txt"
ANDROID = "{http://schemas.android.com/apk/res/android}"
SPEED_KEY = "0x11400605"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import cockpit_table as ct  # noqa: E402
sys.dont_write_bytecode = _saved


def text(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def code(p: Path) -> str:
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text(p), flags=re.S))


def body(src: str, name: str) -> str:
    """The body of the member function `name`, up to its closing brace at four spaces."""
    return re.split(r"fun %s\(.*\{\n" % name, src, maxsplit=1)[1].split("\n    }\n", 1)[0]


def commands() -> Set[str]:
    enum = re.search(r"enum class Command \{\n(.*?);", code(MODULE_KT / "Interpreter.kt"), re.S)
    assert enum
    return set(re.findall(r"[A-Z_]+", enum.group(1)))


def phrases(name: str) -> List[List[str]]:
    return [ln.split("\t") for ln in text(LISTS / name).split("\n") if ln and not ln.startswith("#")]


# --- the switch ------------------------------------------------------------------------------------------------------

def test_the_assistant_is_in_the_build_only_behind_its_property():
    settings = text(APP / "settings.gradle.kts")
    assert [ln for ln in settings.split("\n") if ":assistant" in ln] == [
        'if (providers.gradleProperty("cockpitAssistant").orNull == "true") include(":assistant")']
    assert "cockpitAssistant" not in text(APP / "gradle.properties")
    for p in (APP / "app" / "src" / "main").rglob("*"):
        if p.is_file():
            assert "assistant" not in text(p).lower(), p


# --- the route to a write --------------------------------------------------------------------------------------------

def test_the_module_names_no_property_and_nothing_of_the_car():
    for p in MODULE_KT.glob("*.kt"):
        src = code(p)
        assert "android.car" not in src and "WriteModel" not in src and "CarWriter" not in src, p
        assert not re.search(r"0x[0-9a-fA-F]{6,}", src), p


def test_the_screen_writes_once_from_the_confirm_tap_what_the_write_model_returned():
    src = code(SCREEN)
    assert src.count("writer.write(") == 1 and src.count("CarWriter(") == 1
    confirmed = body(src, "confirmed")
    assert confirmed.startswith("        val p = state.confirm(shown) ?: return\n"
                                "        when (val r = AssistantModel.confirmed(p, reader.grids)) {\n"
                                "            is WriteResult.Set -> {\n")
    assert "writer.write(r)" in confirmed
    assert re.findall(r"(?<!fun )(?<!\.)\bconfirmed\(\w*\)", src) == ["confirmed(p)"]
    assert "performClick" not in src and "callOnClick" not in src
    model = code(MODEL)
    assert "fun confirmed(p: Pending, grids: Map<Int, TempGrid>): WriteResult = WriteModel.plan(p.key, p.value, grids)" in model
    for s in (src, model):
        assert not re.search(r"\.copy\(|WriteResult\.Set\(|^import .*\.Set$", s, re.M)


def test_the_question_has_its_own_line_and_confirm_is_bound_to_the_proposal_in_it():
    src = code(SCREEN)
    show = body(src, "show")
    assert show.startswith("        val p = state.shown\n        proposal.text = if (p == null) \"\" else ")
    assert "confirm.setOnClickListener(if (p == null) null else View.OnClickListener { confirmed(p) })" in show
    assert "confirm.isEnabled = state.canConfirm" in show
    assert src.count("proposal.text = ") == src.count("confirm.setOnClickListener") == src.count("status.text = ") == 1
    assert "status.setText" not in src and "proposal.setText" not in src
    assert "state.written(ok)" in src and src.count("state.confirm(") == 1


def test_typing_a_new_sentence_cancel_and_leaving_drop_the_proposal():
    src = code(SCREEN)
    assert body(src, "onStop").startswith("        drop()\n")
    assert body(src, "drop").startswith("        state.drop()\n        show()")
    assert body(src, "askModel").startswith("        val mine = state.asked()\n        show()\n")
    assert "if (state.answered(mine, o)) show()" in src
    assert "        cancel.setOnClickListener { drop() }\n" in src
    typed = src.split("fun afterTextChanged(s: Editable) {\n", 1)[1].split("        })\n", 1)[0]
    assert "drop()" in typed


def test_the_screen_drops_a_tap_made_through_another_window_and_closes_when_the_car_asks():
    src = code(SCREEN)
    assert "        scroll.filterTouchesWhenObscured = true\n" in src and "        return scroll\n" in src
    assert src.count("reader.onLocked = { finish() }") == 1


def test_the_keyboard_is_asked_not_to_learn():
    assert "input.imeOptions = input.imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING\n" in code(SCREEN)


def test_the_screen_takes_nothing_from_the_intent_that_opened_it():
    assert not re.search(r"\bintent\b|getIntent|onNewIntent", code(SCREEN))


def test_the_model_asks_for_table_entries_only_settable_but_for_the_speed_unit():
    asked: Dict[str, Tuple[str, str]] = {}
    for name, key, kind, value in re.findall(
            r'Command\.(\w+) to Pending\("([^"]+)", Reading\.(Int32|Bool)\((\w+)\)\)', code(MODEL)):
        asked[name] = (key, value)
        e = {e.key: e for e in ct.ENTRIES}[key]
        assert e.settable == (key != SPEED_KEY), name
        assert (kind == "Int32" and int(value, 16) in e.allowed) or (kind == "Bool" and e.kind == "bool"), name
    units = {c for c in commands() if not c.startswith(("LEFT_", "RIGHT_"))}
    assert set(asked) == units
    sides = dict(re.findall(r'const val (LEFT|RIGHT) = "([^"]+)"', code(MODEL)))
    row1 = [e.key for e in ct.ENTRIES if e.kind == "temp" and e.settable]
    assert [sides["LEFT"], sides["RIGHT"]] == row1


# --- the manifest ----------------------------------------------------------------------------------------------------

def test_the_manifest_adds_one_screen_no_permission_and_no_distraction_mark():
    root = ET.parse(str(MODULE / "AndroidManifest.xml")).getroot()
    assert [c.tag for c in root] == ["application"]
    acts = list(root[0])
    assert [(a.tag, a.get(ANDROID + "name")) for a in acts] == [("activity", "sdv.cockpit.AssistantActivity")]
    assert not acts[0].findall("meta-data")


# --- the model file and the phrase lists -----------------------------------------------------------------------------

def test_the_model_file_is_pinned_and_in_no_tree():
    src = code(MODULE_KT / "Embedder.kt")
    assert re.search(r'const val SHA256 = "[0-9a-f]{64}"', src)
    assert "        if (ModelFile.isPinned(model)) {\n" in code(SCREEN)
    for root in (APP, LISTS):
        assert not [p for p in root.rglob("*") if p.suffix in (".litertlm", ".tflite")]


def test_the_lists_share_no_phrase_and_hold_every_command_in_both_languages():
    def norm(t: str) -> str:
        return " ".join(re.sub(r"[^\w.,/]+", " ", t.lower()).split())
    held, second, trained = phrases("heldout.tsv"), phrases("heldout2.tsv"), phrases("train.tsv")
    assert all(len(r) == 4 for r in held + second) and all(len(r) == 3 for r in trained)
    assert not {norm(r[3]) for r in held + second} & {norm(r[2]) for r in trained}
    want = commands() | {"NONE"}
    for rows in (held, trained):
        for lang in ("en", "de"):
            assert {r[0].split("=")[0] for r in rows if r[1] == lang} == want
    assert {r[0].split("=")[0] for r in second} <= want
    assert {r[2] for r in held if r[0] == "NONE"} == {"near", "drive", "junk"}
    reviewed = phrases("reviewed.tsv")
    assert all(len(r) == 4 for r in reviewed) and not {r[3].lower() for r in reviewed} & {r[2].lower() for r in trained}


# --- the head --------------------------------------------------------------------------------------------------------

def head_rows(t: str) -> Tuple[float, Dict[str, int]]:
    lines = t.rstrip("\n").split("\n")
    rows = {}
    for ln in lines[1:]:
        label, _scale, _bias, weights = ln.split(" ")
        rows[label] = len(base64.b64decode(weights, validate=True))
    return float(lines[0].split(" ")[1]), rows


def test_the_built_head_holds_every_label_at_one_size():
    threshold, rows = head_rows(text(HEAD))
    assert 0.5 < threshold < 1.0
    assert set(rows) == commands() | {"NONE"} and len(set(rows.values())) == 1


@pytest.fixture(scope="module")
def head() -> ModuleType:
    pytest.importorskip("numpy")
    spec = importlib.util.spec_from_file_location("assistant_head", LISTS / "head.py")
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_head_py_learns_a_made_problem_and_writes_the_form_the_app_reads(head, tmp_path, monkeypatch):
    import numpy as np
    labels = ["A", "B", "NONE"]
    rng = np.random.default_rng(1)
    centres = np.eye(3, 8)
    y = [i % 3 for i in range(60)]
    x = np.array([centres[i] for i in y]) + rng.normal(0, 0.05, (60, 8))
    (tmp_path / "train.tsv").write_text("# c\n" + "".join("%s\ten\tp%d\n" % (labels[i], n) for n, i in enumerate(y)),
                                        encoding="utf-8")
    (tmp_path / "v").write_text("".join(base64.b64encode(r.astype("<f4").tobytes()).decode() + "\n" for r in x),
                                encoding="ascii")
    monkeypatch.setattr(head, "HERE", tmp_path)
    assert head.main([str(tmp_path / "v"), "--out", str(tmp_path / "h")]) == 0
    first = (tmp_path / "h").read_bytes()
    threshold, rows = head_rows(first.decode("ascii"))
    assert threshold == head.THRESHOLD and rows == {"A": 8, "B": 8, "NONE": 8}
    w, b = [], []
    for ln in first.decode("ascii").split("\n")[1:-1]:
        _label, scale, bias, data = ln.split(" ")
        w.append(np.frombuffer(base64.b64decode(data), dtype=np.int8) * float(scale))
        b.append(float(bias))
    p = head.softmax(x @ np.array(w).T + np.array(b))
    assert (p.argmax(axis=1) == np.array(y)).all() and p.max(axis=1).min() > threshold
    assert head.main([str(tmp_path / "v"), "--out", str(tmp_path / "h")]) == 0 and (tmp_path / "h").read_bytes() == first
    with pytest.raises(SystemExit):
        (tmp_path / "v").write_text((tmp_path / "v").read_text(encoding="ascii").split("\n", 1)[1], encoding="ascii")
        head.main([str(tmp_path / "v"), "--out", str(tmp_path / "h")])
