"""wish.py -- the operator's orders from a shadow the device may only read, joined with `config` (sdv/connector).

Standard library only.

WHY. An order is the cloud side's to give, and a misused device key must not be able to give one. With SDV_TWIN_ORDERS=wish
the orders stand in a named shadow of their own, `wish`: the device may get it and receive its deltas, and has no topic that
writes it. What stands in `config` desired is then no order.

WHAT THE CONNECTOR SEES. The rest of the connector works on one document, a `config` get's answer or a delta. Join makes
that document out of the two shadows and hands it on under the `config` topics:
    a get alone  the get that keeps an open wish up to date asks `wish` only (asked(alone=True)). Its answer goes on joined with the
                 `config` half of the last pair of this connection: what is reported there is the car's own to know.
                 `alone` says so to the connector, which takes nothing reported from it.
    a get        is a pair, `wish` first, then `config`. When both answers are in, one get/accepted goes on: the desired
                 part, its stamps and its version from `wish`, the reported part and its stamps from `config`. The
                 desired part of the `config` answer is thrown away. One half alone goes nowhere: the get counts as
                 unanswered and is asked again under the connector's own rules, which drops the half.
    404          a shadow that is not there is an empty half. The other rejections go on as the get's rejection.
    a delta      of `wish` goes on as the `config` delta. One that comes before this connection's first joined answer
                 waits for it (the newest one alone).
    a bad half   (no JSON object, no state, too large) goes on as an answer nothing can be taken from.
THE ACKNOWLEDGEMENT. The device cannot take a decided wish out of `wish`. It reports the wish's stamp in `config` reported,
`cockpit_decided` {key: "<stamp>-<start of the value's sha256>"} (cockpit.decided_mark), and Join leaves a cockpit key out whose
stamp and value are the ones reported there: decided once, also when the agent's own record of it is lost. The operator's
`cockpit-desired --clear` removes the wish itself. The service stamps in whole seconds, so the stamp alone would take a second value
of a key, written in the second of a decided one, for the decided one, after a restart too. The same value written twice
in one second is one wish. A mark of any other form (a stamp alone, an earlier connector's) marks nothing.
  The mark is not the only record: Join also keeps, for as long as the process runs, what this process itself acknowledged
  (acknowledged(), rejected()); no message changes that. With every record gone, a wish the operator gave, and has not cleared,
  is decided once more, by the agent's rules: not after its TTL_S (ten minutes), and not over a later local change. It is
  never a value the operator did not write.

WHO READS `wish`. The report carries `orders`: "wish" (ORDERS_KEY), so the cloud side can see that this car is changed over
(exit-checks, the twin's page). A connector with its orders in `config` that finds the key in the shadow takes it out. It is
the car's own word.

AN OLDER ORDER. The spool record that stands at the start may be one an earlier process took from `config`: drop_record()
takes it away before anything else, at a refused start too. spool.py, whose bytes are the record's definition, stays as it is.

A delta of `wish` names every order that stands, since that shadow has no reported part. One withdrawn is learnt from the
next get's answer, as in `config`.

Does not demonstrate: the shadow service's real replies (the tests' fake shadow is our reading of its documentation), or
that the device's policy holds the grant away (the policy is sdv/cloud's).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import cockpit
import config
import limits
import spool

DECIDED_KEY = "cockpit_decided"
ORDERS_KEY = "orders"        # reported: which shadow this connector takes its orders from
BAD = b""                    # what config.parse() takes nothing from
Message = Tuple[str, Any]


def _part(doc: Any, *path: str) -> Dict[str, Any]:
    """The object at `path` in `doc`, or an empty one."""
    for key in path:
        doc = doc.get(key) if isinstance(doc, dict) else None
    return doc if isinstance(doc, dict) else {}


def _stamp(meta: Dict[str, Any], key: str) -> Any:
    return _part(meta, key).get("timestamp")


def _time(doc: Dict[str, Any]) -> int:
    value = doc.get("timestamp")
    return value if type(value) is int else 0


def _missing(payload: Any) -> bool:
    """A rejection that says the shadow is not there."""
    code = (config.parse(payload) or {}).get("code")
    return type(code) is int and code == 404


def _encode(doc: Dict[str, Any]) -> bytes:
    return json.dumps(doc, separators=(",", ":")).encode("ascii")


def drop_record(directory: Any) -> None:
    """Take the spool record away, whoever wrote it (connector.start()). Raises OSError when it stands and cannot be removed."""
    (Path(directory) / spool.FILE).unlink(missing_ok=True)


class Join:
    """One connection's two shadows as one document. take() turns a message into what the connector handles."""

    def __init__(self, topics: Any) -> None:
        self._t = topics
        self._own: Set[Tuple[str, int, str]] = set()    # what this process acknowledged: over every connection, by no message
        self.reset()

    def reset(self) -> None:
        """A new connection: nothing of the old one's answers counts."""
        self._halves: Dict[str, Any] = {}          # shadow: its answer's document, or None for a bad one
        self._config: Any = None                   # the `config` half of the last joined pair
        self.alone = False                         # the last message made has no reported part of its own
        self._ask_alone = False
        self._waiting: Any = None                  # the newest delta that came before the first joined answer
        self._answered = False
        self._version = 0                          # the highest `wish` version seen on this connection
        self._decided: Set[Tuple[str, str]] = set()          # the marks the last joined answer reported

    @property
    def whole(self) -> bool:
        """Whether a pair was joined on this connection: from then on `wish` may be asked alone."""
        return self._config is not None

    def asked(self, alone: bool = False) -> None:
        """A new pair of gets goes out, or `wish`'s alone: a half of an earlier one is not joined with it."""
        self._halves = {}
        self._ask_alone = alone and self.whole

    def acknowledged(self, wishes: Iterable[Tuple[str, int, str]]) -> None:
        """A report that marks these wishes (cockpit.wish) as decided went out: they are not handed on again."""
        self._own.update(wishes)

    def rejected(self, wishes: Iterable[Tuple[str, int, str]]) -> None:
        """The service refused that report: the next one marks them again."""
        self._own.difference_update(wishes)

    def take(self, topic: str, payload: Any) -> List[Message]:
        """The messages the connector handles for this one."""
        t = self._t
        self.alone = False
        if topic == t.wish_update_delta:
            if not self._answered:
                self._waiting = payload
                return []
            return [self._delta(payload)]
        if topic in (t.wish_get_accepted, t.config_get_accepted):
            half = config.parse(payload)
            if half is not None and not isinstance(half.get("state"), dict):
                half = None
        elif topic in (t.wish_get_rejected, t.config_get_rejected):
            if not _missing(payload):
                self.alone = self._ask_alone and topic == t.wish_get_rejected
                return [(t.config_get_rejected, payload)]
            half = {"state": {}, "version": self._version, "timestamp": _time(config.parse(payload) or {})}
        elif topic == t.config_update_delta:
            return [("", payload)]                 # not subscribed to: counted as unexpected, never an order
        else:
            return [(topic, payload)]
        of_wish = topic in (t.wish_get_accepted, t.wish_get_rejected)
        if self._ask_alone:
            if not of_wish:
                return []                          # late, of a pair that was given up
            self.alone, self._halves["config"] = True, self._config
        self._halves["wish" if of_wish else "config"] = half
        if len(self._halves) < 2:
            return []
        kept = self._halves["config"]
        out = [(t.config_get_accepted, self._joined())]
        self._halves = {}
        if out[0][1] != BAD:
            self._answered = True
            self._config = kept
            if self._waiting is not None:
                out.append(self._delta(self._waiting))
                self._waiting = None
        return out

    def _joined(self) -> bytes:
        orders: Optional[Dict[str, Any]] = self._halves["wish"]
        answer: Optional[Dict[str, Any]] = self._halves["config"]
        if orders is None or answer is None or not self._seen(orders):
            return BAD
        reported = _part(answer, "state", "reported")
        self._decided = {(key, mark) for key, mark in _part(reported, DECIDED_KEY).items()
                         if cockpit.is_key(key) and isinstance(mark, str)}
        meta = _part(orders, "metadata", "desired")
        desired = orders["state"].get("desired", {})
        if isinstance(desired, dict):
            desired = {k: v for k, v in desired.items() if not self._done(k, _stamp(meta, k), v)}
        return _encode({"state": {"desired": desired, "reported": reported},
                        "metadata": {"desired": meta, "reported": _part(answer, "metadata", "reported")},
                        "version": orders["version"], "timestamp": max(_time(orders), _time(answer))})

    def _delta(self, payload: Any) -> Message:
        doc = config.parse(payload)
        if doc is None or not isinstance(doc.get("state"), dict) or not self._seen(doc):
            return self._t.config_update_delta, BAD
        meta = _part(doc, "metadata")
        doc["state"] = {k: v for k, v in doc["state"].items() if not self._done(k, _stamp(meta, k), v)}
        return self._t.config_update_delta, _encode(doc)

    def _done(self, key: str, stamp: Any, value: Any) -> bool:
        if type(stamp) is not int or not cockpit.is_key(key):
            return False
        wish = cockpit.wish_of(key, stamp, value)
        return (key, cockpit.decided_mark(wish)) in self._decided or wish in self._own

    def _seen(self, doc: Dict[str, Any]) -> bool:
        """The document's version taken note of; False for one with none, or one no shadow reaches."""
        version = config.version_of(doc)
        if version is None or version > limits.SHADOW_VERSION_MAX:
            return False
        self._version = max(self._version, version)
        return True
