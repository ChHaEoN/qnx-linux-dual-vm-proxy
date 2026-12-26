#!/usr/bin/env python3
"""Trains the cockpit assistant's linear head from the training phrases' vectors and writes its file.

    python sdv/aaos/assistant/head.py VECTORS [--out FILE]

VECTORS is what the assistant module's JVM test writes with -PassistantDump: one line per phrase of train.tsv, in its
order, the model's vector as Base64 of little-endian floats. The head is a softmax regression with an L2 penalty, each
label weighted alike, trained by full-batch gradient steps from zero, so the same vectors on the same machine give the
same file. The threshold is a design value: the head is one of two checks, and Evidence.kt's word check behind it refuses
a command the sentence's words do not support. The cross-validation printed here is on the training phrases and without
that word check; it chooses nothing. heldout.tsv is never read here.

What this does not show: how the head does on phrases another person writes. One author wrote the
training list and the first two test lists.
"""
from __future__ import annotations

import argparse
import base64
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "cockpit-app" / "assistant" / "src" / "main" / "resources" / "sdv" / "cockpit" / "assistant" / "head.txt"
NONE = "NONE"
THRESHOLD = 0.6
FOLDS = 5


def phrases(path: Path) -> List[Tuple[str, str, str]]:
    """(label, language, text) of each line that is no comment."""
    out = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line and not line.startswith("#"):
            label, lang, text = line.split("\t")
            out.append((label, lang, text))
    return out


def vectors(path: Path) -> np.ndarray:
    rows = [np.frombuffer(base64.b64decode(ln), dtype="<f4") for ln in path.read_text(encoding="ascii").split()]
    return np.stack(rows).astype(np.float32)


def softmax(z: np.ndarray) -> np.ndarray:
    e = np.exp(z - z.max(axis=1, keepdims=True))
    return np.asarray(e / e.sum(axis=1, keepdims=True))


def train(x: np.ndarray, y: np.ndarray, classes: int, rounds: int = 800, rate: float = 60.0,
          penalty: float = 2e-6) -> Tuple[np.ndarray, np.ndarray]:
    """The weights (classes by size) and biases, by Nesterov's accelerated gradient."""
    target = np.eye(classes, dtype=x.dtype)[y]
    weight = 1 / np.maximum(target.sum(axis=0), 1)[y]
    weight /= weight.sum()
    w = np.zeros((classes, x.shape[1]), x.dtype)
    b = np.zeros(classes, x.dtype)
    vw, vb = np.zeros_like(w), np.zeros_like(b)
    for _ in range(rounds):
        aw, ab = w + 0.9 * vw, b + 0.9 * vb
        err = (softmax(x @ aw.T + ab) - target) * weight[:, None]
        vw = 0.9 * vw - rate * (err.T @ x + penalty * aw)
        vb = 0.9 * vb - rate * err.sum(axis=0)
        w, b = w + vw, b + vb
    return w, b


def quantised(w: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Each row as signed bytes and the scale that multiplies them."""
    scale = np.maximum(np.abs(w).max(axis=1), 1e-12) / 127
    return np.rint(w / scale[:, None]).astype(np.int8), scale


def cross_validated(x: np.ndarray, y: np.ndarray, classes: int) -> np.ndarray:
    """Each phrase's probabilities from a head trained without its fold."""
    fold = np.random.default_rng(0).permutation(len(y)) % FOLDS
    p = np.zeros((len(y), classes))
    for f in range(FOLDS):
        w, b = train(x[fold != f], y[fold != f], classes)
        p[fold == f] = softmax(x[fold == f] @ w.T + b)
    return p


def render(labels: Sequence[str], q: np.ndarray, scale: np.ndarray, b: np.ndarray) -> str:
    lines = ["threshold %.2f" % THRESHOLD]
    for i, name in enumerate(labels):
        lines.append("%s %.9g %.9g %s" % (name, scale[i], b[i], base64.b64encode(q[i].tobytes()).decode("ascii")))
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("vectors", type=Path)
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    rows = phrases(HERE / "train.tsv")
    x = vectors(a.vectors)
    if len(x) != len(rows):
        ap.error("%d vectors for %d phrases" % (len(x), len(rows)))
    labels = sorted({r[0] for r in rows})
    y = np.array([labels.index(r[0]) for r in rows])
    p = cross_validated(x, y, len(labels))
    best, sure, none = p.argmax(axis=1), p.max(axis=1) >= THRESHOLD, labels.index(NONE)
    print("cross-validation: %d wrong commands, %d commands not understood, of %d phrases"
          % ((sure & (best != none) & (best != y)).sum(), ((y != none) & (~sure | (best == none))).sum(), len(y)))
    w, b = train(x, y, len(labels))
    q, scale = quantised(w)
    a.out.write_bytes(render(labels, q, scale, b).encode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
