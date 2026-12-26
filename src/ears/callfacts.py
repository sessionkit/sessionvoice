"""ears.callfacts - the facts a call's line should carry, for sessionphone's bridge.

The keeper (keeper/ears-mail.py) stamps a room turn's mail with Ears-Rule and the
three Ears-Said headers. A Delta call's line is mailed by sessionphone's bridge,
which has none of those facts; it imports this module, as it imports
ears.previews, and asks facts() for them. There is ONE definition of each rule:
the keeper's file is loaded as a module by path, once, and its own load_rules,
call_hits, rule_header, spoken_entry and said_headers answer.

facts() never raises: whatever fails, it returns the headers it could make.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

#: the headers facts() can give, in mail order
HEADERS = ("Ears-Rule", "Ears-Said", "Ears-Said-Asked", "Ears-Said-Id")

#: how far back a said row still counts (the keeper's SAID_HORIZON_S)
HORIZON_S = 600.0
#: at most this much of the end of a heard log is read
TAIL_BYTES = 4 * 1024 * 1024

_LOCK = threading.Lock()
_KEEPER: Any = None
_RULES: dict = {}            # path -> (mtime_ns, rules or None)


def _keeper():
    """keeper/ears-mail.py, loaded by path once (the checkout's, else the wheel's copy)."""
    global _KEEPER
    with _LOCK:
        if _KEEPER is None:
            from ears import services
            path = services._keeper_file("ears-mail.py", services.NoMailer)
            spec = importlib.util.spec_from_file_location("ears._callfacts_keeper", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _KEEPER = mod
        return _KEEPER


def _rules(km, wake_file):
    """The wake rules, loaded again when the file's mtime changes; None if missing or bad."""
    from ears import wake
    path = str(wake.target(wake_file))
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return None
    with _LOCK:
        got = _RULES.get(path)
        if got and got[0] == mtime:
            return got[1]
    try:
        rules = km.load_rules(path, ())
    except Exception:
        rules = None
    with _LOCK:
        _RULES[path] = (mtime, rules)
    return rules


def _domain(domain):
    if domain:
        return domain
    return os.environ.get("EARS_MAIL_DOMAIN", socket.gethostname().split(".")[0])


def _tail_rows(path: Path):
    """The JSON rows of the last TAIL_BYTES of PATH; a first partial line is skipped."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - TAIL_BYTES)
            f.seek(start)
            data = f.read()
    except OSError:
        return
    lines = data.split(b"\n")
    if start > 0 and lines:
        lines = lines[1:]
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if isinstance(rec, dict):
            yield rec


def _said_facts(km, start, log_dir, domain):
    """The three Ears-Said headers from the heard log's said rows: it READS them (named
    apart from the mouth's _said, which writes one: the writer census matches by name)."""
    from ears import heard

    class _Room:
        spoken: list = []

    room = _Room()
    room.spoken = []
    when = datetime.fromtimestamp(start)
    days = [when.date()]
    if (when - datetime.combine(when.date(), datetime.min.time())).total_seconds() < HORIZON_S:
        days.insert(0, when.date() - timedelta(days=1))
    for day in days:
        for rec in _tail_rows(heard.log_path(day, Path(log_dir) if log_dir else None)):
            try:
                if rec.get("kind") != "said":
                    continue
                entry = km.spoken_entry(rec)
            except Exception:
                continue
            if entry is not None:
                room.spoken.append(entry)
    return km.said_headers(room, start, domain)


def facts(text: str, start: float, *, wake_file=None, log_dir=None,
          domain=None) -> dict[str, str]:
    """The headers a call's line should carry, for the caller's words TEXT and the epoch
    time START when he began them: Ears-Rule from the wake file (WAKE_FILE, else as
    ears.wake.target() resolves it), and Ears-Said, Ears-Said-Asked and Ears-Said-Id from
    the heard log's said rows of the 600 s before START (LOG_DIR, else the heard log's
    own). DOMAIN defaults as ears-mail.py's --domain: $EARS_MAIL_DOMAIN, else the short
    hostname. Only headers with a value are in the dict; it never raises."""
    out: dict[str, str] = {}
    try:
        km = _keeper()
        dom = _domain(domain)
    except Exception:
        return out
    try:
        rules = _rules(km, wake_file)
        if rules:
            rule = km.rule_header(km.call_hits(str(text or ""), rules), dom)
            if rule:
                out["Ears-Rule"] = rule
    except Exception:
        pass
    try:
        said = _said_facts(km, float(start), log_dir, dom)
        for name, value in zip(HEADERS[1:], said):
            if value:
                out[name] = value
    except Exception:
        pass
    return out
