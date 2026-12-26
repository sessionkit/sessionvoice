"""leftover - the captures a keeper leaves running, and how uninstall ends them.

A capture (``python -m ears.listen capture``) is no child of the keeper: launchd is its
parent, and it goes on when the keeper's job ends, so that the next keeper adopts it and no
word is lost over a restart. After ``ears services uninstall`` no keeper comes, and until
this module the capture went on with the microphone open.

Ours are the room's capture (its stop file is one only a keeper names, in the keeper's own
run folder), the ears of live calls (``--source call:N``), and the call-ears that a keeper
launchd had to kill left behind: it would open an ear on the next call. Any other capture was
started by hand, and is left alone. So is every one while a keeper that is not ours runs: a
hand-made one beside ours has them.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

#: A python, first in its argv, that runs the capture. A process that only quotes the words is none.
CAPTURE = re.compile(rf"(?:\S*[Pp]ython[0-9.]*|{re.escape(sys.executable)}) -m (?:ears|voice_mode)\.listen capture"
                     r"(?= |$)(?P<args>.*)", re.S)
STOP_FILE = re.compile(r" --stop-file (?P<dir>.+?)/STOP-capture-keeper-\d+(?= --|$)")
CALL = re.compile(r" --source (?P<call>call:\d+)(?= |$)")
KEEPER = re.compile(r"\S*sh (?:\S*/)?ears-keeper\.sh(?= |$)")
CALL_EARS = re.compile(rf"(?:\S*[Pp]ython[0-9.]*|{re.escape(sys.executable)}) \S*/call-ears(?= |$)")
#: the pidfile the keeper writes for its call-ears, in its run folder
CALL_EARS_PIDFILE = "call-ears.pid"
#: A capture finishes the turn it hears on SIGTERM; its own watchdog ends it at 10 s.
TERM_WAIT_S = 12.0
KILL_WAIT_S = 2.0

_kill = os.kill                 # tests replace these three
_clock = time.monotonic
_sleep = time.sleep


def _ps() -> str:
    """This user's processes, one ``PID ARGV`` line each; empty when ps fails."""
    try:
        r = subprocess.run(["ps", "xww", "-o", "pid=,args="], capture_output=True, text=True,
                           errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def _processes() -> list[tuple[int, str]]:
    rows = (line.strip().partition(" ") for line in _ps().splitlines())
    return [(int(pid), args.strip()) for pid, _, args in rows if pid.isdigit()]


class Found(NamedTuple):
    """What runs now: the captures that are a keeper's ({pid: what it hears}), its call-ears'
    pid, and whether a keeper loop runs."""
    captures: dict[int, str]
    call_ears: int | None
    keeper: bool


def look(run: Path) -> Found:
    """RUN is the keeper's run folder."""
    captures: dict[int, str] = {}
    keeper = False
    procs = dict(_processes())
    for pid, args in procs.items():
        keeper = keeper or bool(KEEPER.match(args))
        m = CAPTURE.match(args)
        if not m:
            continue
        call, stop_file = CALL.search(m["args"]), STOP_FILE.search(m["args"])
        if call:
            captures[pid] = call["call"]
        elif stop_file and os.path.realpath(stop_file["dir"]) == os.path.realpath(run):
            captures[pid] = "the room"
    try:
        pid = int((run / CALL_EARS_PIDFILE).read_text().strip())
    except (OSError, ValueError):
        pid = 0
    return Found(captures, pid if CALL_EARS.match(procs.get(pid, "")) else None, keeper)


def _end(pids: Iterable[int], now: Callable[[], Iterable[int]]) -> set[int]:
    """SIGTERM to PIDS, then SIGKILL to what is left; what runs even then. NOW is a new look
    each time, so a pid that came back as another program is never signalled."""
    left = set(pids)
    for sig, wait_s in ((signal.SIGTERM, TERM_WAIT_S), (signal.SIGKILL, KILL_WAIT_S)):
        for pid in left:
            try:
                _kill(pid, sig)
            except OSError:
                pass
        deadline = _clock() + wait_s
        while left := left & set(now()):
            if _clock() >= deadline:
                break
            _sleep(0.2)
        if not left:
            break
    return left


def stop(run: Path, ours_runs: bool = False) -> tuple[list[str], bool]:
    """End what a keeper left; (the lines uninstall prints, whether something of ours still
    listens). OURS_RUNS: launchd still has our own keeper, so one that is seen is no other's."""
    found = look(run)
    if found.keeper and not ours_runs:
        heard = ", ".join(sorted(set(found.captures.values())))
        return ([f"keeper left the capture of {heard} running: a keeper of your own has it"] if heard else []), False
    lines = []
    if found.call_ears:                      # first: it opens an ear on each new call
        if _end([found.call_ears], lambda: {look(run).call_ears}):
            lines.append(f"keeper WARNING: pid {found.call_ears} still waits for calls: end it with `kill -9 {found.call_ears}`")
        else:
            lines.append(f"keeper stopped waiting for calls (pid {found.call_ears})")
    captures = look(run).captures
    left = _end(captures, lambda: look(run).captures)
    lines += [f"keeper WARNING: pid {pid} still listens to {what}: end it with `kill -9 {pid}`" if pid in left
              else f"keeper stopped listening to {what} (pid {pid})" for pid, what in sorted(captures.items())]
    if ours_runs:
        lines.append("keeper WARNING: launchd still has the keeper, and it may listen again: restart this Mac, "
                     "or run this once more")
    return lines, ours_runs or any("WARNING" in ln for ln in lines)


def would_stop(run: Path) -> list[str]:
    """What a dry run says of them."""
    found = look(run)
    calls = [f"keeper would stop waiting for calls (pid {found.call_ears})"] if found.call_ears else []
    return calls + [f"keeper would stop listening to {what} (pid {pid})" for pid, what in sorted(found.captures.items())]
