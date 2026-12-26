"""over - the mark a ``mouth say --over`` leaves once its line is accepted.

A seat's last word of a turn is often a spoken line, and the model is then
called once more only to stop. sessionmail's pager can end the turn at the
say instead (its ``over`` switch, off by default). It reads the mouth's
mark: ``<session dir>/turn/over``, JSON ``{"utt", "at_ns"}``.

- The mark is written only once the say is ACCEPTED (queued, or with
  ``--wait`` said to the end), so it is the proof that the line went out. A
  say that is refused or fails leaves none; neither does a line cut while a
  ``--wait`` waits (that exit is not 0).
- It is written as a temporary file renamed into place, so the pager never
  reads half of one. ``at_ns`` is the wall clock in ns, which the pager
  holds against its own stamp to tell this batch's mark from an older one.
- The session is the caller's (``sender.SESSION_VARS``, the names
  sessionmail reads). Its dir is what ``session path sessions SID`` prints
  (``MOUTH_SESSION_BIN``; empty: no ``session`` at all). The mouth never
  makes a session dir; ``turn/`` in it is made 0700 with a ``.gitignore``
  of ``*``, as the pager makes it, since a session dir can sit under a git
  repo.
- No session, no ``session``, no dir, or a write that fails: one line on
  stderr, and the say still exits 0. The line was spoken; only the early end
  of the turn is lost, and the turn goes on as it would without the flag.

What follows the say in the same command is the caller's to keep honest: a
chain's exit status is its last command's, so join it with ``&&`` and do not
pipe it, or a failure after the say can end the turn unread.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path

TURN_DIR = "turn"
OVER_FILE = "over"
#: The prefix of the one stderr line a say with no mark prints.
NO_MARK = "mouth say --over: no mark, so the turn goes on"


def session_id(env: Mapping[str, str] | None = None) -> str | None:
    """The caller's session id: the first of ``sender.SESSION_VARS`` that is
    set and not blank, stripped; None when none is."""
    from .sender import SESSION_VARS

    env = os.environ if env is None else env
    for name in SESSION_VARS:
        value = (env.get(name) or "").strip()
        if value:
            return value
    return None


def session_dir(sid: str) -> tuple[Path | None, str]:
    """``(dir, "")`` from ``session path sessions SID``, or ``(None, why)``.
    The dir must be absolute and already there. Never raises."""
    import shutil
    import subprocess  # here, not at the top: importing mouth stays cheap

    from ears import envnames

    from .voices import SESSION_BIN_ENV

    exe = envnames.get(SESSION_BIN_ENV)
    if exe is None:
        exe = shutil.which("session")
    if not exe:
        return None, "no `session` command to name the session dir"
    try:
        r = subprocess.run([exe, "path", "sessions", sid], capture_output=True, text=True,
                           timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"`session path sessions` did not run ({exc})"
    lines = r.stdout.strip().splitlines()
    if r.returncode != 0 or len(lines) != 1:
        return None, f"`session path sessions` gave no dir (exit {r.returncode})"
    d = Path(lines[0].strip())
    if not d.is_absolute() or not d.is_dir():
        return None, f"the session dir {d} is not there"
    return d, ""


def _private_dir(d: Path) -> None:
    """D as a 0700 directory holding a ``.gitignore`` of ``*``; its parent
    must exist. Left alone (bar the mode) when it is there."""
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    os.chmod(d, 0o700)
    try:
        fd = os.open(d / ".gitignore", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("*\n")


def write(utt: str, env: Mapping[str, str] | None = None) -> Path | None:
    """Leave the mark for the say UTT. Returns its path, or None after one
    line on stderr saying why there is none. Never raises."""
    import sys

    sid = session_id(env)
    if sid is None:
        print(f"{NO_MARK}: no session id in the environment", file=sys.stderr)
        return None
    d, why = session_dir(sid)
    if d is None:
        print(f"{NO_MARK}: {why}", file=sys.stderr)
        return None
    turn = d / TURN_DIR
    tmp = turn / f".{OVER_FILE}.{os.getpid()}.tmp"
    try:
        _private_dir(turn)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"utt": utt, "at_ns": time.time_ns()}, fh)
        os.replace(tmp, turn / OVER_FILE)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        print(f"{NO_MARK}: {exc}", file=sys.stderr)
        return None
    return turn / OVER_FILE
