"""Flow on: one timed switch for a session of lines laid over music.

``mouth flow on [--for T]`` (default 2 h), ``mouth flow off``, ``mouth flow`` (the
state). While it is on, host-wide:

- barge-in: no cut on a word count, as ``mouth barge off`` gives (a spoken stop ask
  still cuts, ``mouth stop``, retract, amend and ``--now`` are untouched);
- the ducks: a line does not dip under the user's voice (the barge duck level is
  100), and the music does not dip under a line;
- the hold: a line held for the end of the user's turn does not wait when mapped music
  plays on its device (``flow.would_flow``, its own no-hold ask aside); with no mapped
  music under it, it holds as before. Its expiry and stale rules are unchanged.

It is a layer of its own, above the ``mouth barge`` and ``mouth duck`` overrides and
below a line's own argument (``--barge-words``, a file's ``--duck``/``--no-duck``).
It never writes barge.json or duck.json, so ``flow off``, or its time running out, puts
back exactly what was there.

Built in bargeswitch's and duckswitch's shape: one JSON file, ``<mouth dir>/flow.json``,
written by rename; expiry worked out by the READER against ``now`` (epoch seconds), so
nothing has to run when it ends. Every function takes ``now``; None asks :data:`clock`,
which a test may replace. Nothing here raises on a bad or missing file: a reader that
cannot read the switch answers as if flow were off.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import scopes

FLOW_JSON = "flow.json"
#: Where flow sits, said once: ``mouth flow --help`` carries this exact line.
PRECEDENCE = ("a line's own argument > mouth flow on (call > device > host) > the mouth barge and mouth duck "
              "overrides (call > device > host) > standing device values (mouth.json devices) > the settings > built-in")
#: ``mouth flow on`` with no ``--for`` lasts two hours.
FLOW_DEFAULT_S = 7200.0
#: The ``by`` every reader names when flow decided.
BY = "flow"

#: The clock every ``now=None`` reads: epoch seconds. Tests replace it.
clock: Callable[[], float] = time.time


def path(d: Path, scope: str = "host", key: Optional[str] = None) -> Path:
    return scopes.path_for(d, FLOW_JSON, scope, key)


def _now(now: Optional[float]) -> float:
    return float(clock() if now is None else now)


def _num(v) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _valid(rec) -> Optional[dict]:
    """The record if it has the shape ``set`` writes, else None."""
    if not isinstance(rec, dict) or rec.get("on") is not True:
        return None
    if not _num(rec.get("set_t")):
        return None
    if not _num(rec.get("until")) and not (rec.get("until") is None and "until" in rec
                                           and rec.get("scope") == "call"):
        return None
    return rec


def read(d: Path, *, scope: str = "host", key: Optional[str] = None) -> Optional[dict]:
    """The switch as written, expired or not; None if there is none or it is unreadable."""
    try:
        return _valid(json.loads(path(d, scope, key).read_text()))
    except (OSError, ValueError):
        return None


def state(d: Optional[Path], now: Optional[float] = None, *, scope: str = "host", key: Optional[str] = None) -> Optional[dict]:
    """The LIVE switch at ``now``, or None (off, expired, or no mouth dir)."""
    if d is None:
        return None
    rec = read(d, scope=scope, key=key)
    if rec is None or (rec["until"] is not None and _now(now) >= rec["until"]):
        return None
    return rec


def on(d: Optional[Path], now: Optional[float] = None, *, scope: str = "host", key: Optional[str] = None) -> bool:
    """Is flow on at ``now``?"""
    return state(d, now, scope=scope, key=key) is not None


#: The layer that answered: a switch file, or the device's standing value in mouth.json.
LAYER_SWITCH = "switch"
LAYER_SETTING = "setting"


def answer_for(d: Optional[Path], device: Optional[str], now: Optional[float] = None, *,
               live_calls=None) -> tuple[bool, Optional[str], Optional[str]]:
    """``(on, scope, layer)``: as :func:`on_for`, and which layer answered,
    :data:`LAYER_SWITCH` (a switch file) or :data:`LAYER_SETTING` (the device's
    standing ``flow``); ``(False, None, None)`` when none did."""
    for scope, key in scopes.chain(device):
        if scope == "call" and live_calls is not None and key not in live_calls:
            continue    # the call is gone: its record no longer answers
        if state(d, now, scope=scope, key=key) is not None:
            return True, scope, LAYER_SWITCH
    from . import standing, voices
    try:
        if d is not None and device is not None \
                and standing.device_values(device, voices.settings(d)).get("flow") is True:
            return True, "device", LAYER_SETTING    # the device's standing flow, after the scoped files
    except Exception:  # noqa: BLE001
        pass
    return False, None, None


def on_for(d: Optional[Path], device: Optional[str], now: Optional[float] = None, *,
           live_calls=None) -> tuple[bool, Optional[str]]:
    """Is flow on for ``device`` at ``now``: ``(True, scope)`` for the first live scope
    down ``scopes.chain(device)``, then the device's standing ``flow``, else ``(False, None)``."""
    on, scope, _ = answer_for(d, device, now, live_calls=live_calls)
    return on, scope


def shown_for(d: Path, device: Optional[str], now: Optional[float] = None, *, live_calls=None) -> dict:
    """The readout of the layer that answers for ``device``: :func:`shown` of its switch
    file, or for a standing value ``{"on": True, "scope": "device", "key": ..., "by": "setting"}``.
    With none on, the host file's :func:`shown`."""
    on, scope, layer = answer_for(d, device, now, live_calls=live_calls)
    if layer == LAYER_SETTING:
        return {"on": True, "scope": "device", "key": device, "by": LAYER_SETTING}
    return shown(d, now, scope=scope or "host", key=dict(scopes.chain(device)).get(scope),
                 live_calls=live_calls)


def set(d: Path, *, for_s: Optional[float] = None, now: Optional[float] = None,  # noqa: A001
        by: Optional[str] = None, scope: str = "host", key: Optional[str] = None) -> dict:
    """Turn flow on for ``for_s`` seconds (else :data:`FLOW_DEFAULT_S`), replacing any
    earlier switch. Returns what it wrote. ValueError for a bad ``for_s``."""
    p = path(d, scope, key)   # ValueError for a bad scope or key, before a write
    until_call = scope == "call" and for_s is None
    if for_s is None:
        for_s = FLOW_DEFAULT_S
    if not _num(for_s) or for_s <= 0:
        raise ValueError("mouth flow: for_s is a number of seconds above 0")
    t = _now(now)
    rec = {"on": True, "set_t": t, "until": None if until_call else t + float(for_s)}
    if scope != "host":
        rec.update(scope=scope, key=key)
    if by:
        rec["by"] = str(by)
    scopes.write_json(p, rec)
    scopes.prune_calls(Path(d), FLOW_JSON, t)
    return rec


def reset(d: Path, *, scope: str = "host", key: Optional[str] = None) -> bool:
    """Flow off now. True if there was a file."""
    try:
        path(d, scope, key).unlink()
    except FileNotFoundError:
        return False
    return True


def parse_for(text: str) -> float:
    """``mouth flow on --for``'s value, in seconds: ``90s``, ``30m``, ``2h`` or plain
    seconds (the one parser is ``duckswitch.parse_for``)."""
    from . import duckswitch

    try:
        return duckswitch.parse_for(text)
    except ValueError as e:
        raise ValueError(str(e).replace("mouth duck:", "mouth flow:", 1)) from None


def _local(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def shown(d: Path, now: Optional[float] = None, *, scope: str = "host", key: Optional[str] = None,
          live_calls=None) -> dict:
    """``mouth flow`` and ``mouth status``'s ``flow``: ``on``, and while it is,
    ``remaining_s``, ``until`` and ``by``; ``expired_at`` once a switch has run out
    (the file stays until the next on or off)."""
    if scope == "call" and live_calls is not None and key not in live_calls:
        return {"on": False}
    rec = read(d, scope=scope, key=key)
    t = _now(now)
    if rec is None:
        return {"on": False}
    if rec["until"] is None:
        out = {"on": True, "until_call_ends": True}
    elif t < rec["until"]:
        out = {"on": True, "remaining_s": math.ceil(rec["until"] - t), "until": _local(rec["until"])}
    else:
        out = {"on": False, "expired_at": _local(rec["until"])}
    if scope != "host":
        out.update(scope=scope, key=key)
    if rec.get("by"):
        out["by"] = rec["by"]
    return out
