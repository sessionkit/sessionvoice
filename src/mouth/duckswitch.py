"""Ducking's one switch: a timed override, and the decision every duck asks.

Ducking can be turned on and off, and overridden for a while: someone
singing along to karaoke does not want the karaoke to duck, so a
temporary override turns it off and the music plays on at its own
level.

Whether a played file dips under speech is decided here, and nowhere else. The
order, highest first:

1. the line's own argument: ``mouth play --duck`` / ``--no-duck`` (the item's
   ``duck.from == "flag"``);
2. the override: ``mouth duck off|on [--for T]``, until it expires;
3. the ``music_duck`` cascade, as stamped on the item at enqueue: session,
   seat, agent, then the settings file;
4. the built-in: on.

The override lives in ``<mouth dir>/duck.json``, beside ``bed.json``: the CLI
that sets it is not the player, and the player starts on demand and idles out.
Expiry is worked out by the READER against ``now`` (epoch seconds, shared
between processes): nothing has to run at the moment it ends. Every function
takes ``now``; None asks :data:`clock`, which a test may replace.

Nothing here raises on a bad or missing file: a duck that cannot read its
switch falls back to the cascade, and never stops the music.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import scopes
from . import voices as _voices

DUCK_JSON = "duck.json"
#: The order, said once: the schema text and ``mouth duck --help``
#: carry this exact line, and a test holds them to it.
PRECEDENCE = ("per-call --duck/--no-duck > mouth flow on (call > device > host) > the mouth duck override "
              "(call > device > host) > standing device values (mouth.json devices) > the music_duck cascade (session > seat > agent > settings) > built-in on")
#: An override with no ``--for`` lasts an hour.
OVERRIDE_DEFAULT_S = 3600.0

#: The clock every ``now=None`` reads: epoch seconds. Tests replace it.
clock: Callable[[], float] = time.time

_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()


def path(d: Path, scope: str = "host", key: Optional[str] = None) -> Path:
    return scopes.path_for(d, DUCK_JSON, scope, key)


def _now(now: Optional[float]) -> float:
    return float(clock() if now is None else now)


def _valid(rec) -> Optional[dict]:
    """The record if it has the shape ``set`` writes, else None."""
    if not isinstance(rec, dict) or not isinstance(rec.get("on"), bool):
        return None
    for k in ("until", "set_t"):
        v = rec.get(k)
        if k == "until" and v is None and "until" in rec and rec.get("scope") == "call":
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
    return rec


def read(d: Path, *, scope: str = "host", key: Optional[str] = None) -> Optional[dict]:
    """The override as written, expired or not; None if there is none or it is
    unreadable. Re-read only when the file changes (``decide`` runs every bed
    poll): one ``stat`` otherwise."""
    p = path(d, scope, key)
    try:
        st = os.stat(p)
    except OSError:
        with _CACHE_LOCK:
            _CACHE.pop(str(p), None)
        return None
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        hit = _CACHE.get(str(p))
    if hit is not None and hit[0] == key:
        return hit[1]
    try:
        rec = _valid(json.loads(p.read_text()))
    except (OSError, ValueError):
        rec = None
    with _CACHE_LOCK:
        _CACHE[str(p)] = (key, rec)
    return rec


def state(d: Path, now: Optional[float] = None, *, scope: str = "host", key: Optional[str] = None) -> Optional[dict]:
    """The LIVE override at ``now``: ``{"on", "until", "set_t", ...}``, or None
    when there is none or it has expired (``now >= until``)."""
    rec = read(d, scope=scope, key=key)
    if rec is None or (rec["until"] is not None and _now(now) >= rec["until"]):
        return None
    return rec


def state_for(d: Path, device: Optional[str], now: Optional[float] = None, *,
              live_calls=None) -> tuple[Optional[dict], Optional[str]]:
    """The first LIVE override down ``scopes.chain(device)``: ``(record, scope)``, or ``(None, None)``."""
    for scope, key in scopes.chain(device):
        if scope == "call" and live_calls is not None and key not in live_calls:
            continue    # the call is gone: its record no longer answers
        rec = state(d, now, scope=scope, key=key)
        if rec is not None:
            return rec, scope
    return None, None


def set(d: Path, *, on: bool, for_s: Optional[float] = None, now: Optional[float] = None,
        by: Optional[str] = None, scope: str = "host", key: Optional[str] = None) -> dict:  # noqa: A001 - the verb's own name
    """Write an override: ducking ``on`` (or off) for ``for_s`` seconds, else
    :data:`OVERRIDE_DEFAULT_S`. Replaces any override. Returns what it wrote.
    ValueError for a bad ``on`` or ``for_s``, before anything is written."""
    if not isinstance(on, bool):
        raise ValueError("duckswitch: on is true or false")
    p = path(d, scope, key)   # ValueError for a bad scope or key, before a write
    until_call = scope == "call" and for_s is None
    if for_s is None:
        for_s = OVERRIDE_DEFAULT_S
    if isinstance(for_s, bool) or not isinstance(for_s, (int, float)) or not math.isfinite(for_s) \
            or for_s <= 0:
        raise ValueError("duckswitch: for_s is a number of seconds above 0")
    t = _now(now)
    rec = {"on": on, "set_t": t, "until": None if until_call else t + float(for_s)}
    if scope != "host":
        rec.update(scope=scope, key=key)
    if by:
        rec["by"] = str(by)
    scopes.write_json(p, rec)
    scopes.prune_calls(Path(d), DUCK_JSON, t)
    return rec


def reset(d: Path, *, scope: str = "host", key: Optional[str] = None) -> bool:
    """Drop the override: the cascade answers again at once. True if there was a file."""
    try:
        path(d, scope, key).unlink()
    except FileNotFoundError:
        return False
    return True


_FOR_UNITS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_for(text: str) -> float:
    """``mouth duck --for``'s value, in seconds: ``90s``, ``30m``, ``1h`` or plain
    seconds (``1.5h`` too). ValueError for anything else, or for zero: there is
    no "forever", a standing change is the setting's job."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)\s*([smh]?)\s*", str(text).lower())
    s = float(m.group(1)) * _FOR_UNITS[m.group(2)] if m else 0.0
    if not (s > 0 and math.isfinite(s)):
        raise ValueError(f"mouth duck: --for {text!r} is not a time: say 90s, 30m, 1h or seconds")
    return s


def _local(t: float) -> str:
    """Epoch seconds as a local time, the way a speaking agent can say it."""
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def shown(d: Path, now: Optional[float] = None, *, scope: str = "host", key: Optional[str] = None,
          live_calls=None) -> Optional[dict]:
    """The override as ``readout``'s ``override`` shows it, or None when there is
    no file (or its call is gone: ``live_calls`` is given and lacks ``key``). A read
    never deletes a file."""
    if scope == "call" and live_calls is not None and key not in live_calls:
        return None
    rec = read(d, scope=scope, key=key)
    if rec is None:
        return None
    t = _now(now)
    ov: dict = {"on": rec["on"]}
    if scope != "host":
        ov.update(scope=scope, key=key)
    if rec["until"] is None:
        ov["until_call_ends"] = True
    elif t < rec["until"]:
        ov.update(until=_local(rec["until"]), remaining_s=math.ceil(rec["until"] - t))
    else:
        ov["expired_at"] = _local(rec["until"])
    if rec.get("by"):
        ov["by"] = rec["by"]
    return ov


def readout(d: Path, now: Optional[float] = None, *, cascaded: Optional[dict] = None,
            device: Optional[str] = None, live_calls=None) -> dict:
    """``mouth duck`` with no arguments: what a duck does
    now and why, the override and the time it has left, and the setting under it.

    ``effective``/``by`` are :func:`decide`'s answer with no item (a spoken line;
    a played file's own ``--duck``/``--no-duck`` still beats it, and the caller
    shows those per bed). ``override`` is None when there is none, has
    ``until`` and ``remaining_s`` while it is live, and ``expired_at`` once it
    has run out (the file is left in place until the next off/on/reset). With a
    ``device`` (a name or ``call:N``) the scope that answered is read, and named
    in ``scope`` (None when none did); ``live_calls`` hides a call record whose call is gone."""
    t = _now(now)
    on, by = decide(None, d, now=t, cascaded=cascaded, device=device, live_calls=live_calls)
    host = _voices.duck_setting(cascaded=cascaded, d=d)
    from . import flowswitch
    out = {"effective": on, "by": by, "override": None,
           "setting": {"on": host["on"], "from": host["from"]}}
    if flowswitch.on_for(d, device, t, live_calls=live_calls)[0]:   # `mouth flow on` is over the override while it is on
        out["flow"] = flowswitch.shown_for(d, device, t, live_calls=live_calls)
    live, scope = state_for(d, device, t, live_calls=live_calls)
    out["scope"] = scope
    if scope is not None:
        key = dict(scopes.chain(device))[scope]
    else:
        scope, key = "host", None
    out["override"] = shown(d, t, scope=scope, key=key, live_calls=live_calls)
    return out


def decide(item: Optional[dict], d: Path, now: Optional[float] = None, *,
           cascaded: Optional[dict] = None, device: Optional[str] = None,
           live_calls=None) -> tuple[bool, str]:
    """Dip or not, and why: ``(on, by)``.

    ``by`` is ``"argument"``, ``"flow"`` (``mouth flow on``: no dip), ``"override"``, or the
    cascade layer the item's
    duck came from (``session``, ``seat``, ``agent``, ``settings``, ``builtin``).
    ``item`` is a played file's item (its stamped ``duck``); None (the DJ dip at
    a spoken line, which carries no duck of its own) reads the host's
    ``music_duck`` instead, with ``cascaded`` above it if the caller has one.
    ``device`` (a name or ``call:N``) reads flow and the override down
    ``scopes.chain``: call, device, host."""
    duck = item.get("duck") if isinstance(item, dict) else None
    if not isinstance(duck, dict):
        duck = None
    if duck is not None and duck.get("from") == "flag":
        return bool(duck.get("on", True)), "argument"
    from . import flowswitch
    if flowswitch.on_for(d, device, now, live_calls=live_calls)[0]:   # flow on: the music never dips under a line
        return False, flowswitch.BY
    live, _ = state_for(d, device, now, live_calls=live_calls)
    if live is not None:
        return live["on"], "override"
    from . import standing
    sv = standing.device_values(device, _voices.settings(d)).get("music_duck") if device else None
    if isinstance(sv, bool):    # the device's own standing choice, above the cascade
        return sv, "device-setting"
    if duck is not None:
        return bool(duck.get("on", True)), str(duck.get("from") or "builtin")
    if item is not None:
        # a file with no duck stamped: no layer set one, so the built-in (bed.ducks)
        return bool(_voices.BUILTIN_DUCK["music_duck"]), "builtin"
    host = _voices.duck_setting(cascaded=cascaded, d=d)
    return host["on"], host["from"]
