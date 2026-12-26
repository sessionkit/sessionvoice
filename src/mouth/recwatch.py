"""mouth.recwatch: watch one take's tapes; mail the seat that started it and
speak in the ears when one goes wrong.

    python -m mouth.recwatch DIR --ears DEVICE --route DEVICE [--starter SEAT] [--every S]

mouth record, design mouth-record v2, R8 and R11. Each kind of trouble
is told ONCE, the mail first (it wakes the starter and must not wait on the
mouth), then a spoken line:

  stopped   a tape's recorder is gone, or its status is over 5 s old
  lag       a tape holds 300 ms less audio than the clock says it should
  overflow  PortAudio flagged more than 20 dropped buffers
  silent    music plays on the route, yet the mix tape is digital silence
  flat      the microphone tape (with --mic) is digital silence
  twin      the sox twin has stopped (mailed, not spoken)
  test      DIR/alarm-test exists: `mouth record alarm-test` asked for a bark

It writes DIR/watch.json each round. SIGINT or SIGTERM ends it quietly:
walkwatch's stop left a traceback (take two, 29 Nov), this one returns 0.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

STALE_S = 5.0
LAG_MS = 300.0
OVERFLOWS = 20
QUIET_ROUNDS = 3


def _read(p: Path) -> Optional[dict]:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


class Watch:
    """One take's watch: `round` judges the tapes once and calls ALARM(key, words, speak)
    for each new kind of trouble."""

    def __init__(self, d: Path, route: str, alarm: Callable[[str, str, bool], None]):
        self.d, self.route, self.alarm = d, route, alarm
        self.told: set[str] = set()
        self.base: dict[str, float] = {}
        self.quiet = {"mix": 0, "mic": 0}
        self.rounds = 0

    def _tell(self, key: str, words: str, speak: bool = True) -> None:
        if key not in self.told:
            self.told.add(key)
            self.alarm(key, words, speak)

    def round(self, now: float, mouth: Optional[dict]) -> None:
        self.rounds += 1
        pids = _read(self.d / "pids.json") or {}
        tapes = [("mix", "mix")] + ([("mic", "microphone")] if "mic" in pids else [])
        for t, name in tapes:
            s = _read(self.d / f"{t}.json")
            if s is None or not s.get("alive") or now - float(s.get("updated") or 0) > STALE_S:
                self._tell(f"{t}-stopped", f"The {name} tape has stopped: {(s or {}).get('why') or 'its recorder is gone'}.")
                continue
            self.base.setdefault(t, float(s.get("lag_ms") or 0))
            if float(s.get("lag_ms") or 0) - self.base[t] > LAG_MS:
                self._tell(f"{t}-lag", f"The {name} tape is losing time.")
            if int(s.get("overflows") or 0) > OVERFLOWS:
                self._tell(f"{t}-overflow", f"The {name} tape is dropping buffers.")
            self.quiet[t] = self.quiet[t] + 1 if float(s.get("peak_1s") or 0) == 0.0 else 0
        if "mic" in pids and self.quiet["mic"] >= QUIET_ROUNDS:
            self._tell("mic-flat", "The microphone tape is digital silence.")
        on_route = bool(mouth) and any(m.get("device") == self.route for m in (mouth.get("music") or []))
        if on_route and self.quiet["mix"] >= QUIET_ROUNDS:
            self._tell("mix-silent", "Music is playing but the mix tape is silent.")
        if "twin" in pids and not _alive(pids["twin"]):
            self._tell("twin", "The spare mix tape has stopped.", speak=False)
        if (self.d / "alarm-test").exists():
            self._tell("test", "This is the alarm test. The watchdog can bark.")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--ears", required=True)
    ap.add_argument("--route", required=True)
    ap.add_argument("--starter", default="")
    ap.add_argument("--every", type=float, default=10.0)
    a = ap.parse_args(argv)
    d = Path(a.dir)
    stop = {"now": False}

    def on_signal(signum, frame):  # noqa: ARG001
        stop["now"] = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    alarms: list[str] = []

    def alarm(key: str, words: str, speak: bool) -> None:
        stamp = time.strftime("%H:%M:%S")
        alarms.append(f"{stamp} {words}")
        print(f"{stamp} ALARM: {words}", flush=True)
        cmds = []
        if a.starter:
            cmds.append(("mail", ["message", "send", a.starter, "-s", f"MOUTH RECORD: {words}"[:69], "--no-body"]))
        if speak:
            cmds.append(("spoken", [sys.executable, "-m", "mouth", "say", "--device", a.ears, f"Tape problem. {words}"]))
        for what, cmd in cmds:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
                print(f"{stamp}   {what}: exit {r.returncode}", flush=True)
            except (OSError, subprocess.SubprocessError) as e:
                print(f"{stamp}   {what}: FAILED {e}", flush=True)

    w = Watch(d, a.route, alarm)

    def nap(s: float) -> None:
        end = time.monotonic() + s
        while not stop["now"] and time.monotonic() < end and not (d / "stopping").exists():
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))

    nap(min(a.every, 8.0))
    while not stop["now"] and not (d / "stopping").exists():
        mouth = None
        if not stop["now"]:
            try:
                r = subprocess.run([sys.executable, "-m", "mouth", "status"], capture_output=True,
                                   text=True, timeout=5, check=False)
                mouth = json.loads(r.stdout)
            except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
                mouth = None
        w.round(time.time(), mouth)
        tmp = d / "watch.json.tmp"
        tmp.write_text(json.dumps({"updated": time.time(), "rounds": w.rounds, "alarms": alarms,
                                   "pid": os.getpid()}))
        os.replace(tmp, d / "watch.json")
        nap(a.every)
    print(f"{time.strftime('%H:%M:%S')} watch ended after {w.rounds} rounds", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
