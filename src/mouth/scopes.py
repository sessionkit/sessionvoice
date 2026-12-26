"""Scoped switch files: one file per scope, beside the host's own.

The host scope keeps ``<mouth dir>/<switch>.json``. Any other scope is one file,
``<mouth dir>/scopes/<switch>/<scope>--<key>.json``. Call files outlive nothing
by themselves: any write prunes those older than a day. A read never deletes.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Optional

SCOPES = ("call", "device", "host")
CALL_MAX_AGE_S = 86400.0


def fold_key(key: str) -> str:
    """Lower case; each run of characters outside ``[a-z0-9._-]`` is one ``-``;
    ``-`` stripped from both ends. ValueError if nothing is left."""
    out = re.sub(r"[^a-z0-9._-]+", "-", str(key).lower()).strip("-")
    if not out:
        raise ValueError(f"scope key {key!r} has no usable character")
    return out


def scope_of(device: Optional[str] = None, call: Optional[str] = None) -> tuple[str, Optional[str]]:
    if device is not None and call is not None:
        raise ValueError("name a device or a call, not both")
    if call is not None:
        if not re.fullmatch(r"call:\d+", str(call)):
            raise ValueError(f"call {call!r} is not call:N")
        return ("call", call)
    if device is None:
        return ("host", None)
    if str(device).startswith("call:"):
        return ("call", device)
    return ("device", device)


def path_for(d: Path, filename: str, scope: str = "host", key: Optional[str] = None) -> Path:
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    if scope == "host":
        return Path(d) / filename
    if key is None:
        raise ValueError(f"scope {scope} needs a key")
    return Path(d) / "scopes" / Path(filename).stem / f"{scope}--{fold_key(key)}.json"


def chain(device: Optional[str]) -> list[tuple[str, Optional[str]]]:
    if device is None:
        return [("host", None)]
    if str(device).startswith("call:"):
        return [("call", device), ("host", None)]
    return [("device", device), ("host", None)]


def write_json(p: Path, rec: dict) -> None:
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.name}.{os.getpid()}.{threading.get_ident()}.part"
    tmp.write_text(json.dumps(rec))
    tmp.rename(p)


def prune_calls(d: Path, filename: str, now: float, max_age_s: float = CALL_MAX_AGE_S) -> int:
    """Delete call files whose ``set_t`` is older than ``now - max_age_s`` or that
    cannot be read. Device and host files are never touched."""
    n = 0
    base = Path(d) / "scopes" / Path(filename).stem
    try:
        files = sorted(base.glob("call--*.json"))
    except OSError:
        return 0
    for f in files:
        try:
            t = json.loads(f.read_text())["set_t"]
            old = isinstance(t, bool) or not isinstance(t, (int, float)) or t < now - max_age_s
        except (OSError, ValueError, KeyError, TypeError):
            old = True
        if old:
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    return n
