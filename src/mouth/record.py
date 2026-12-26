"""mouth record: tape what the mouth plays, as a mouth verb.

    mouth record start [--ears DEVICE] [--mic]
    mouth record stop
    mouth record status

mouth-record v2 (packet 1). The user's five calls on it: the
mic only with --mic, the player remaps (no settings file is rewritten),
the sox twin in float.

The route is "EARS + BlackHole 2ch", a multi-output whose clock is the
ears, with BlackHole 2ch drift-corrected; the tapes read BlackHole 2ch.
While record.json names a live recorder, the player opens the route for
every line on the ears (output.resolve). start exits 0 only after the
slate, played on the ears BY NAME, is judged PASS on the tape: so the PASS
proves the remap every named line takes. NEVER tape with ffmpeg
avfoundation: it drops about a fifth (measured Mon 23 Nov and Sun 29 Nov).

A recorder is known by its pid AND when it started (`ps -o lstart=`): a pid
alone can be another process by the time a stale record.json is read, and
stop would signal it. One test, `ours`, is what the remap, the brief line,
start, stop and status all ask.

Exit: 0 ok; 1 refused (a take is live, no take, not ready); 3 the tape
check failed and nothing is left running; 4 a recorder would not stop: it
is named, and is still running.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

from .paths import mouth_dir

MIX_DEVICE = "BlackHole 2ch"
MIX_UID = "BlackHole2ch_UID"
MIX_RATE = 48000
ROUTE_SUFFIX = " + BlackHole 2ch"
SLATE_VOLUME = 60
JUDGE_AFTER_S = 2.5
JUDGE_LAST_S = 10.0
ALIVE_WAIT_S = 5.0
STOP_WAIT_S = 5.0
TERM_WAIT_S = 2.0
KILL_WAIT_S = 1.0
BLACKHOLE_INSTALL = "brew install blackhole-2ch"

RECORD_HELP = (
    "tape what the mouth plays: start | stop | status | alarm-test. The route is EARS + BlackHole 2ch "
    "(a multi-output clocked by the ears); the tapes read BlackHole 2ch. start exits 0 only "
    "when the two-note slate, played on the ears by name, is judged PASS on the tape (the "
    "gate). The mic is taped only with --mic. Never ffmpeg avfoundation: it drops a fifth.")


def record_json() -> Path:
    return mouth_dir() / "record.json"


def lock_path() -> Path:
    return mouth_dir() / "record.lock"


def takes_root() -> Path:
    env = os.environ.get("MOUTH_RECORDINGS")
    if env:
        return Path(env).expanduser()
    from ears.home import state_dir
    return state_dir() / "recordings"  # the design's ~/.voicemode/recordings on a host that keeps it there


def route_name(ears: str) -> str:
    return f"{ears}{ROUTE_SUFFIX}"


def route_uid(ears: str) -> str:
    return "com.failmode.multi-output." + re.sub(r"\s+", "-", route_name(ears).strip().lower())


@dataclass
class Device:
    name: str
    rate: int
    ins: int
    outs: int
    uid: str
    subs: list[str] = field(default_factory=list)


def parse_devices(text: str) -> list[Device]:
    """`audiodev list` as Devices: a device line, then its subdevices' `sub uid=` lines."""
    out: list[Device] = []
    for line in text.splitlines():
        if line.startswith("\t"):
            m = re.search(r"sub uid=(\S+)", line)
            if m and out:
                out[-1].subs.append(m.group(1))
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        kv = dict(p.split("=", 1) for p in parts[2:] if "=" in p)
        try:
            out.append(Device(parts[1], int(kv.get("rate", -1)), int(kv.get("in", 0)),
                              int(kv.get("out", 0)), kv.get("uid", "")))
        except ValueError:
            continue
    return out


def audiodev_path() -> Optional[str]:
    here = Path(__file__).resolve().parent
    for p in (os.environ.get("MOUTH_AUDIODEV"), shutil.which("audiodev"),
              str(Path("~/.cache/ears/bin/audiodev").expanduser()),
              str(here.parent.parent / "swift" / ".build" / "release" / "audiodev")):
        if p and os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None


class Host:
    """What record asks of the Mac. Tests pass a fake with the same methods."""

    def devices(self) -> list[Device]:
        tool = audiodev_path()
        if tool is None:
            raise RuntimeError("no audiodev: build it with `swift build -c release --package-path swift`")
        return parse_devices(subprocess.run([tool, "list"], capture_output=True, text=True, check=False).stdout)

    def mkmulti(self, name: str, uid: str, clock_uid: str, other_uid: str) -> bool:
        tool = audiodev_path()
        r = subprocess.run([tool or "audiodev", "mkmulti", name, uid, clock_uid, other_uid],
                           capture_output=True, text=True, check=False)
        time.sleep(1.0)
        return r.returncode == 0

    def default_output(self) -> Optional[str]:
        from . import coreaudio
        return coreaudio.default_output_name()

    def settings_device(self) -> str:
        from . import resolve_device
        return resolve_device(None)[0]

    def player_has_record(self) -> bool:
        """The running player writes player.features at start; one that predates
        mouth record has none, and its streams would not take the route."""
        d = mouth_dir()
        try:
            pid = int((d / "player.pid").read_text().strip())
            feats = (d / "player.features").read_text().split()
        except (OSError, ValueError):
            return False
        return _pid_alive(pid) and "record" in feats

    def spawn(self, log: Path, argv: list[str]) -> int:
        with open(log, "ab") as fh:
            p = subprocess.Popen(argv, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True)
        return p.pid

    def born(self, pid: Optional[int]) -> Optional[str]:
        """When PID started, as ps prints it; None when no such process runs."""
        return _born(pid)

    def signal(self, pid: Optional[int], sig: int) -> None:
        with contextlib.suppress(OSError, ValueError, TypeError):
            os.kill(int(pid), sig)

    def play(self, path: Path, device: str) -> None:
        subprocess.run([sys.executable, "-m", "mouth", "play", str(path), "--device", device,
                        "--no-instrumental", "--no-duck", "--volume", str(SLATE_VOLUME), "--wait"],
                       capture_output=True, check=False)

    def say(self, text: str, device: str) -> None:
        subprocess.run([sys.executable, "-m", "mouth", "say", "--device", device, text],
                       capture_output=True, check=False)

    def sleep(self, s: float) -> None:
        time.sleep(s)

    def now(self) -> float:
        return time.time()


@contextlib.contextmanager
def _locked() -> Iterator[bool]:
    lock_path().parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path(), "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read_take() -> Optional[dict]:
    try:
        take = json.loads(record_json().read_text())
    except (OSError, ValueError):
        return None
    return take if isinstance(take, dict) else None


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def _born(pid) -> Optional[str]:
    """When PID started, as `ps -o lstart=` prints it (2.5 ms measured); None when
    no such process runs, or ps cannot say. With the pid it names one process:
    a pid alone is reused. Printed in UTC and the C locale, so the seat that
    writes it and the player (launchd, no LANG or TZ) read the same string,
    and a zone change mid-take changes nothing."""
    if not _pid_alive(pid):
        return None
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                           timeout=5, check=False, env=dict(os.environ, TZ="UTC0", LC_ALL="C"))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None


def ours(take: Optional[dict], role: str = "mix", born=_born) -> bool:
    """True while the process the take spawned as ROLE still runs: its pid is
    alive AND started when the take wrote down. THE liveness test: the remap,
    the brief line, start, stop and status all ask it, so a stale record.json
    whose pid now names another process reads dead everywhere, and that
    process is never signalled. A take that wrote no start time for the pid
    reads dead."""
    if not isinstance(take, dict):
        return False
    pids, borns = take.get("pids"), take.get("born")
    if not isinstance(pids, dict) or not isinstance(borns, dict):
        return False
    pid, was = pids.get(role), borns.get(role)
    return bool(pid) and bool(was) and born(pid) == was


def live(take: Optional[dict], host: Host) -> bool:
    """True while the take's mix recorder is ours and alive: what the player's remap asks too."""
    return ours(take, "mix", host.born)


def route_for(name: str, d: Optional[Path] = None, default_name=None) -> str:
    """The device a stream should open for NAME: the take's route while a take
    is live (record.json names a living mix recorder) and NAME is the ears (by
    name, case-insensitive; "default" while the system default is the ears);
    else NAME as given. A line on any other device is written to the take's
    untaped.jsonl (R6c). The line's mail keeps its device byte for byte: this
    is the player's open, never the line. DEFAULT_NAME is the tests' seam."""
    p = (d or mouth_dir()) / "record.json"
    try:
        take = json.loads(p.read_text())
    except (OSError, ValueError):
        return name   # no take: one failed open, and the name as given
    try:
        if not ours(take):
            return name   # a dead recorder, or a pid that is another process now: no remap
        ears, route = str(take.get("ears") or ""), str(take.get("route") or "")
        if not ears or not route:
            return name
        low = _low(name, default_name)
        if low == ears.lower():
            return route
        if low not in (route.lower(), "null") and not low.startswith("call"):
            with open(Path(take["dir"]) / "untaped.jsonl", "a") as fh:
                fh.write(json.dumps({"t": time.time(), "device": name}) + "\n")
    except Exception:  # noqa: BLE001 - every line the player opens passes here: a bad take never fails one
        pass
    return name


def _low(device: str, default_name=None) -> str:
    """DEVICE lowered; "default" as the system's current output."""
    low = (device or "").strip().lower()
    if low == "default":
        if default_name is None:
            from . import coreaudio
            default_name = coreaudio.default_output_name
        low = (default_name() or "").strip().lower()
    return low


def _brief_of(take: Optional[dict]) -> Optional[str]:
    if not ours(take):
        return None
    try:
        since = time.strftime("%H:%M", time.localtime(float(take.get("started") or 0)))
    except (TypeError, ValueError, OverflowError, OSError):
        since = "?"
    return f"taped: take {Path(str(take.get('dir') or '')).name} (since {since})"


def brief(d: Optional[Path] = None) -> Optional[str]:
    """One line while a take is live, else None: `taped: take NAME (since HH:MM)` (R12).
    The seam a hook reads (R13), so nobody else parses record.json."""
    return _brief_of(_read_json((d or mouth_dir()) / "record.json") or None)


def tape_note(device: str, d: Optional[Path] = None, default_name=None) -> Optional[str]:
    """What `mouth say` and `mouth play` print to stderr for a line on DEVICE while a
    take is live (R12): the brief line when it lands on the tape, `not taped: DEVICE`
    when it does not; None with no take."""
    try:
        take = _read_json((d or mouth_dir()) / "record.json") or None   # read ONCE: a stop may land between two reads
        line = _brief_of(take)
        if line is None:
            return None
        on_tape = _low(device, default_name) in (str(take.get("ears") or "").lower(), str(take.get("route") or "").lower())
        return line if on_tape else f"not taped: {device}"
    except Exception:  # noqa: BLE001 - the note never breaks a say
        return None


def shown(d: Optional[Path] = None) -> Optional[dict]:
    """`mouth status`'s record key: the live take, or None."""
    p = (d or mouth_dir()) / "record.json"
    try:
        take = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(take, dict):
        return None
    try:
        untaped = sum(1 for _ in open(Path(take["dir"]) / "untaped.jsonl"))
    except (OSError, KeyError, TypeError):
        untaped = 0
    return {"live": ours(take), "dir": take.get("dir"),
            "ears": take.get("ears"), "route": take.get("route"), "untaped": untaped}


def _field(path: Path, key: str):
    try:
        return json.loads(path.read_text()).get(key)
    except (OSError, ValueError):
        return None


def _out(msg: str) -> None:
    print(msg, flush=True)


def _ears_for(asked: Optional[str], host: Host) -> Optional[str]:
    """The ears: --ears, else what a plain line resolves to; "default" is CoreAudio's current output."""
    ears = asked or host.settings_device()
    if ears == "default":
        ears = host.default_output() or ""
    return ears or None


def start(ears: Optional[str] = None, mic: bool = False, host: Optional[Host] = None,
          starter: Optional[str] = None) -> int:
    host = host or Host()
    with _locked() as got:
        if not got:
            _out("mouth record: another start or stop holds the lock; try again")
            return 1
        take = read_take()
        if live(take, host):
            _out(f"already recording: {take.get('dir')}")
            return 1
        if not host.player_has_record():
            _out("mouth record: the player predates mouth record; restart the player first (mouth stop, then any say)")
            return 1
        ears = _ears_for(ears, host)
        devs = host.devices()
        out = next((d for d in devs if ears and d.name.lower() == ears.lower() and d.outs > 0), None)
        if out is None:
            _out(f"mouth record: no output named {ears!r} is connected")
            return 1
        ears = out.name
        mix = next((d for d in devs if d.uid == MIX_UID), None)
        if mix is None:
            _out(f"mouth record: {MIX_DEVICE} is not installed: {BLACKHOLE_INSTALL}")
            return 1
        if mix.rate != MIX_RATE:
            _out(f"mouth record: {MIX_DEVICE} is at {mix.rate} Hz, not {MIX_RATE}; set it in Audio MIDI Setup")
            return 1
        route = route_name(ears)
        have = next((d for d in devs if d.uid == route_uid(ears)), None)
        if have and MIX_UID in have.subs:
            _out(f"route: {route!r} is there (clock {ears}, tape copy {MIX_DEVICE})")
        elif not host.mkmulti(route, route_uid(ears), out.uid, MIX_UID):
            _out(f"mouth record: could not make the route {route!r}")
            return 1
        stamp = time.localtime(host.now())
        d = takes_root() / time.strftime("%Y-%m-%d", stamp) / time.strftime("take-%H%M%S", stamp)
        d.mkdir(parents=True, exist_ok=True)
        pids: dict = {}
        born: dict = {}
        try:
            return _roll(d, ears, route, mic, starter, host, pids, born)
        except BaseException:   # an error, or Ctrl-C at the slate: nothing is left taping, and the remap is off
            _halt(d, pids, born, host)
            raise


def _roll(d: Path, ears: str, route: str, mic: bool, starter: Optional[str], host: Host,
          pids: dict, born: dict) -> int:
    """From the first spawn to the PASS. PIDS and BORN fill as each recorder is
    spawned, so the caller can halt whatever exists if this raises."""
    py = sys.executable

    def spawn(role: str, log: str, argv: list[str]) -> None:
        pids[role] = host.spawn(d / log, argv)
        born[role] = host.born(pids[role])

    spawn("mix", "mix.log", [py, "-m", "mouth.tape", MIX_DEVICE, str(d / "mix.wav"),
                             "--channels", "2", "--status", str(d / "mix.json")])
    spawn("twin", "twin.log", ["sox", "-q", "-t", "coreaudio", MIX_DEVICE,
                               "-e", "floating-point", "-b", "32", str(d / "mix-sox.wav")])
    if mic:
        spawn("mic", "mic.log", [py, "-m", "mouth.tape", ears, str(d / "mic.wav"),
                                 "--channels", "1", "--status", str(d / "mic.json")])
    waited = 0.0
    while waited < ALIVE_WAIT_S and not all(_field(d / f"{k}.json", "alive") for k in pids if k != "twin"):
        host.sleep(0.5)
        waited += 0.5
    if not _field(d / "mix.json", "alive"):
        _out(f"mouth record: the mix tape did not start: {_tail(d / 'mix.log')}")
        return 4 if _halt(d, pids, born, host) else 1
    if mic and not _field(d / "mic.json", "alive"):
        _out(f"WARNING: the mic tape did not start: {_tail(d / 'mic.log')}")
    doc = {"dir": str(d), "ears": ears, "route": route, "pids": pids, "born": born, "mic": mic,
           "starter": starter or os.environ.get("CLAUDE_CODE_SESSION_ID") or "", "started": host.now()}
    _write_json(record_json(), doc)   # the route is on: the player remaps lines on the ears
    from . import tapecheck
    slate = tapecheck.write_slate(d / "slate.wav")
    host.play(slate, ears)            # by NAME, not the route: the PASS proves the remap
    host.sleep(JUDGE_AFTER_S)
    code, lines = tapecheck.judge_file(d / "mix.wav", JUDGE_LAST_S)
    (d / "slate-check.txt").write_text("\n".join(lines) + "\n")
    for ln in lines:
        _out(ln)
    if code != 0:
        host.say("The tape check failed. I am not recording.", ears)
        if _halt(d, pids, born, host):
            _out("TAPE CHECK FAILED: and a recorder is STILL RUNNING, named above")
            return 4
        _out("TAPE CHECK FAILED: nothing kept running")
        return 3
    _write_json(d / "pids.json", pids)
    spawn("watch", "watch.log", [py, "-m", "mouth.recwatch", str(d), "--ears", ears,
                                 "--route", route, "--starter", doc["starter"]])
    _write_json(record_json(), doc)
    host.say("Recording.", ears)
    _out(f"RECORDING: {d}")
    return 0


def _halt(d: Path, pids: dict, born: dict, host: Host) -> list[str]:
    """Stop every recorder that is still OURS (pid and start time, `ours`): a
    pid that names another process now is never signalled. SIGINT first, so a
    tape closes its file; whatever is left after STOP_WAIT_S gets SIGTERM,
    then SIGKILL, each said by role and pid. Returns the roles still running
    after all three: none, unless a process cannot be killed. record.json goes
    unless the mix recorder is among them (then the remap is still true)."""
    with contextlib.suppress(OSError):
        (d / "stopping").touch()
    take = {"pids": pids, "born": born}

    def running() -> list[str]:
        return [role for role in pids if ours(take, role, host.born)]

    def wait(limit: float) -> list[str]:
        waited, left = 0.0, running()
        while left and waited < limit:
            host.sleep(0.5)
            waited += 0.5
            left = running()
        return left

    for role in running():
        host.signal(pids[role], signal.SIGINT)
    left = wait(STOP_WAIT_S)
    for sig, name, limit in ((signal.SIGTERM, "SIGTERM", TERM_WAIT_S), (signal.SIGKILL, "SIGKILL", KILL_WAIT_S)):
        for role in left:
            _out(f"mouth record: the {_what(role)} (pid {pids[role]}) is still running; sending {name}")
            host.signal(pids[role], sig)
        left = wait(limit) if left else left
    for role in left:
        _out(f"STILL RUNNING: the {_what(role)} (pid {pids[role]}) survived SIGKILL")
    if "mix" not in left:
        with contextlib.suppress(FileNotFoundError):
            cur = read_take()
            if cur and cur.get("dir") == str(d):
                record_json().unlink()
    return left


def _what(role: str) -> str:
    return "watchdog" if role == "watch" else f"{role} recorder"


def stop(host: Optional[Host] = None) -> int:
    host = host or Host()
    with _locked() as got:
        if not got:
            _out("mouth record: another start or stop holds the lock; try again")
            return 1
        take = read_take()
        if not take:
            _out("no take")
            return 1
        d = Path(take["dir"])
        stale = not live(take, host)   # its mix recorder is gone, or its pid is another process now
        left = _halt(d, take.get("pids") or {}, take.get("born") or {}, host)
        if stale:
            _out("stale take: cleared (its recorder was gone before this stop)")
        elif take.get("ears") and not left:
            host.say("Tape stopped.", str(take["ears"]))   # after the halt: not on the tape
        _out(f"TAKE: {d}")
        for name in ("mix.wav", "mix-sox.wav", "mic.wav"):
            p = d / name
            if p.exists():
                secs = _seconds(p)
                _out(f"  {name:<12} {secs:.1f} s  {p.stat().st_size / 1e6:.1f} MB")
        peak = _field(d / "mix.json", "peak")
        if isinstance(peak, (int, float)):
            _out(f"  mix peak {peak:.3f}" + ("  WARNING: over 1.0 (the float tapes keep it)" if peak > 1.0 else ""))
        _take_json(d)
        alarms = _read_json(d / "watch.json").get("alarms") or []
        _out(f"  watchdog: {len(alarms)} alarms" + "".join(f"\n    {x}" for x in alarms))
        return 4 if left else 0


def status(host: Optional[Host] = None, short: bool = False) -> int:
    host = host or Host()
    if short:   # the one line, or nothing: what a hook reads (R13)
        line = brief()
        if line:
            _out(line)
        return 0 if line else 1
    take = read_take()
    if not take:
        _out("not recording")
        return 1
    d = Path(take["dir"])
    on = live(take, host)
    _out(f"{'RECORDING' if on else 'NOT RECORDING (its recorder is gone)'}: {d}")
    for name in ("mix", "mic"):
        p = d / f"{name}.json"
        if not p.exists():
            continue
        try:
            s = json.loads(p.read_text())
        except ValueError:
            continue
        age = host.now() - float(s.get("updated") or 0)
        _out(f"  {name}: {s.get('seconds', 0):.0f} s on tape · lag {s.get('lag_ms', 0):.0f} ms"
             f" · overflows {s.get('overflows', 0)} · {'alive' if s.get('alive') and age < 5 else 'NOT RUNNING'}")
    _out(f"  lines on {take.get('ears')} play on {take.get('route')}")
    wj = _read_json(d / "watch.json")
    if ours(take, "watch", host.born):
        _out(f"  watchdog: alive, {wj.get('rounds', 0)} rounds, alarms: {len(wj.get('alarms') or [])}")
    elif on:
        _out("  watchdog: NOT RUNNING")
    n = (shown() or {}).get("untaped", 0)
    if n:
        _out(f"  {n} lines went to other devices (not taped)")
    return 0 if on else 1


def _seconds(p: Path) -> float:
    from . import tapecheck
    try:
        x, sr = tapecheck.read_tail(p, 10 ** 7)
        return len(x) / sr
    except (OSError, ValueError):
        return 0.0


def _take_json(d: Path) -> None:
    try:
        mix = json.loads((d / "mix.json").read_text())
        mic = json.loads((d / "mic.json").read_text())
    except (OSError, ValueError):
        return
    off = (mic.get("wall_first") or 0) - (mix.get("wall_first") or 0)
    _write_json(d / "take.json", {"mic_starts_after_mix_s": round(off, 4), "mix": mix, "mic": mic})
    _out(f"  the mic tape starts {off * 1000:+.0f} ms after the mix tape (take.json)")


def _tail(p: Path) -> str:
    try:
        return p.read_text(errors="replace").strip().splitlines()[-1]
    except (OSError, IndexError):
        return "(no log)"


def _read_json(p: Path) -> dict:
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_json(p: Path, doc: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n")
    os.replace(tmp, p)


def alarm_test(host: Optional[Host] = None) -> int:
    """Ask the live take's watchdog to bark once (mail and voice), breaking no tape (R8)."""
    host = host or Host()
    take = read_take()
    if not live(take, host):
        _out("no take")
        return 1
    if not ours(take, "watch", host.born):
        _out("the watchdog is not running")
        return 1
    (Path(take["dir"]) / "alarm-test").touch()
    _out("asked the watchdog to bark: it mails the starter and speaks within one round (10 s)")
    return 0


def run(a) -> int:
    """The `mouth record` verb, from the parsed args."""
    if a.action == "alarm-test":
        return alarm_test()
    if a.action == "start":
        return start(ears=a.ears, mic=a.mic)
    if a.action == "stop":
        return stop()
    return status(short=getattr(a, "brief", False))
