"""mouth record, packet 1 (design v2 and
the user's five calls). A fake Host stands in for the
Mac: no device is opened and nothing plays. The live take with a PASS is the
asker's check, on a real Mac."""
from __future__ import annotations

from tests._anchor import ANCHOR
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from mouth import record, tapecheck
from mouth.tape import FloatWav

EARS = "airpods"
ROUTE = "airpods + BlackHole 2ch"


def float_wav(path: Path, x: np.ndarray, sr: int = 48000) -> Path:
    w = FloatWav(str(path), sr, 2)
    w.write(np.stack([x, x], axis=1).astype("<f4"))
    w.close()
    return path


class FakeHost(record.Host):
    """The Mac, faked. The mix tape writes SLATE (or silence) when it is spawned."""

    def __init__(self, tape: np.ndarray | None, has_record: bool = True, rate: int = 48000):
        self.tape, self.has_record, self.rate = tape, has_record, rate
        self.spawned: list[list[str]] = []
        self.played: list[tuple[str, str]] = []
        self.said: list[tuple[str, str]] = []
        self.signalled: list[int] = []
        self.sigs: list[tuple[int, int]] = []
        self.made: list[tuple] = []
        self.dead: set[int] = set()
        self.t = ANCHOR.timestamp()

    def devices(self):
        return [record.Device(EARS, 24000, 0, 2, "AA:output"),
                record.Device("BlackHole 2ch", self.rate, 2, 2, record.MIX_UID)]

    def mkmulti(self, name, uid, clock_uid, other_uid):
        self.made.append((name, uid, clock_uid, other_uid))
        return True

    def default_output(self):
        return EARS

    def settings_device(self):
        return "default"

    def player_has_record(self):
        return self.has_record

    def spawn(self, log, argv):
        self.spawned.append(argv)
        pid = 40000 + len(self.spawned)
        if "--status" in argv:
            status = Path(argv[argv.index("--status") + 1])
            status.write_text(json.dumps({"alive": True, "seconds": 9.0, "peak": 0.25, "wall_first": self.t}))
            if argv[argv.index("mouth.tape") + 2].endswith("mix.wav") and self.tape is not None:
                float_wav(Path(argv[argv.index("mouth.tape") + 2]), self.tape)
        return pid

    def born(self, pid):
        return f"born {int(pid)}" if pid and int(pid) not in self.dead else None

    def signal(self, pid, sig):
        self.signalled.append(int(pid))
        self.sigs.append((int(pid), int(sig)))
        if self.dies_on(int(sig)):
            self.dead.add(int(pid))

    def dies_on(self, sig):
        return True

    def play(self, path, device):
        self.played.append((str(path), device))

    def say(self, text, device):
        self.said.append((text, device))

    def sleep(self, s):
        pass

    def now(self):
        return self.t


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MOUTH_DIR", str(tmp_path / "mouth"))
    monkeypatch.setenv("MOUTH_RECORDINGS", str(tmp_path / "rec"))
    (tmp_path / "mouth").mkdir()
    return tmp_path


def slate_tape() -> np.ndarray:
    return np.concatenate([np.zeros(48000), tapecheck.slate_samples(), np.zeros(24000)])


# -- R1: the help ---------------------------------------------------------------------

def test_mouth_help_lists_record_and_its_help_names_the_gate():
    out = subprocess.run([sys.executable, "-m", "mouth", "-h"], capture_output=True, text=True, check=False).stdout
    assert "record" in out
    sub = subprocess.run([sys.executable, "-m", "mouth", "record", "-h"], capture_output=True, text=True,
                         check=False).stdout
    assert "BlackHole 2ch" in sub and "slate" in sub and "ffmpeg avfoundation" in sub and "--mic" in sub


# -- R2: start, the gate --------------------------------------------------------------

def test_start_passes_the_gate_and_says_recording(home, capsys):
    h = FakeHost(slate_tape())
    assert record.start(host=h) == 0
    out = capsys.readouterr().out
    assert "PASS" in out and "RECORDING:" in out
    assert h.made and h.made[0][0] == ROUTE and h.made[0][3] == record.MIX_UID
    assert h.played[0][1] == EARS, "the slate plays on the ears BY NAME, so the PASS proves the remap"
    assert h.said[-1] == ("Recording.", EARS)
    take = json.loads((home / "mouth" / "record.json").read_text())
    assert take["ears"] == EARS and take["route"] == ROUTE


def test_a_silent_tape_fails_the_gate_leaves_nothing_running_and_exits_3(home, capsys):
    h = FakeHost(np.zeros(48000 * 6))
    assert record.start(host=h) == 3
    assert "TAPE CHECK FAILED" in capsys.readouterr().out
    assert set(h.signalled) == {40001, 40002}, "both tapes are stopped"
    assert not (home / "mouth" / "record.json").exists(), "the route is off"
    assert h.said[-1][0].startswith("The tape check failed")


def test_a_player_that_predates_record_is_refused(home, capsys):
    assert record.start(host=FakeHost(slate_tape(), has_record=False)) == 1
    assert "restart the player" in capsys.readouterr().out


def test_blackhole_off_48k_is_refused(home, capsys):
    assert record.start(host=FakeHost(slate_tape(), rate=44100)) == 1
    assert "48000" in capsys.readouterr().out


# -- R5, R7: one take; the mic only with --mic; the twin in float ---------------------

def test_a_second_start_names_the_live_take(home, capsys):
    h = FakeHost(slate_tape())
    assert record.start(host=h) == 0
    capsys.readouterr()
    assert record.start(host=h) == 1
    assert "already recording" in capsys.readouterr().out


def test_the_mic_is_taped_only_with_mic(home):
    h = FakeHost(slate_tape())
    record.start(host=h)
    tapes = [a for a in h.spawned if "mouth.tape" in a]
    assert len(tapes) == 1 and not any(EARS in a for a in tapes)
    record.stop(host=h)
    h2 = FakeHost(slate_tape())
    record.start(mic=True, host=h2)
    assert any(a[a.index("mouth.tape") + 1] == EARS for a in h2.spawned if "mouth.tape" in a)


def test_the_sox_twin_is_float(home):
    h = FakeHost(slate_tape())
    record.start(host=h)
    sox = next(a for a in h.spawned if a[0] == "sox")
    assert sox[sox.index("-e") + 1] == "floating-point" and sox[sox.index("-b") + 1] == "32"


# -- R3, R4: stop and status ----------------------------------------------------------

def test_stop_with_no_take_exits_1(home, capsys):
    assert record.stop(host=FakeHost(None)) == 1
    assert "no take" in capsys.readouterr().out


def test_stop_closes_the_tapes_and_prints_each_file(home, capsys):
    h = FakeHost(slate_tape())
    record.start(host=h)
    capsys.readouterr()
    assert record.stop(host=h) == 0
    out = capsys.readouterr().out
    assert "TAKE:" in out and "mix.wav" in out
    assert not (home / "mouth" / "record.json").exists()


def test_status_is_0_while_recording_and_1_after(home):
    h = FakeHost(slate_tape())
    assert record.status(host=h) == 1
    record.start(host=h)
    assert record.status(host=h) == 0
    record.stop(host=h)
    assert record.status(host=h) == 1


# -- R6, R6c: the player's remap ------------------------------------------------------

def _live_take(home: Path) -> Path:
    take = home / "take"
    take.mkdir()
    (home / "mouth" / "record.json").write_text(json.dumps(
        {"dir": str(take), "ears": "AirPods", "route": ROUTE, "pids": {"mix": os.getpid()},
         "born": {"mix": record._born(os.getpid())}}))
    return take


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_a_line_on_the_ears_opens_the_route(home):
    _live_take(home)
    d = home / "mouth"
    assert record.route_for("airpods", d) == ROUTE
    assert record.route_for("AIRPODS", d) == ROUTE
    assert record.route_for("default", d, default_name=lambda: "AirPods") == ROUTE


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_another_device_is_not_remapped_and_is_counted(home):
    take = _live_take(home)
    d = home / "mouth"
    assert record.route_for("MacBook Air Speakers", d) == "MacBook Air Speakers"
    assert record.route_for("default", d, default_name=lambda: "MacBook Air Speakers") == "default"
    assert len((take / "untaped.jsonl").read_text().splitlines()) == 2
    assert record.shown(d)["untaped"] == 2


def test_a_dead_recorder_turns_the_remap_off(home):
    (home / "mouth" / "record.json").write_text(json.dumps(
        {"dir": str(home), "ears": EARS, "route": ROUTE, "pids": {"mix": 2 ** 22 + 12345}}))
    assert record.route_for(EARS, home / "mouth") == EARS


def test_no_take_no_remap(home):
    assert record.route_for(EARS, home / "mouth") == EARS
    assert record.shown(home / "mouth") is None


# -- F1: a recorder is its pid AND when it started -----------

def _stale_take(home: Path, born) -> Path:
    """record.json left by a killed take: its mix pid is another live process of this user now."""
    take = home / "old"
    take.mkdir()
    doc = {"dir": str(take), "ears": EARS, "route": ROUTE, "pids": {"mix": os.getppid()}, "started": 0}
    if born is not None:
        doc["born"] = {"mix": born}
    (home / "mouth" / "record.json").write_text(json.dumps(doc))
    return take


@pytest.mark.parametrize("born", ["not when it started", None], ids=["another-start-time", "no-start-time"])
@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_a_reused_pid_is_a_dead_take_everywhere(home, born):
    _stale_take(home, born)
    d = home / "mouth"
    assert record._born(os.getppid()), "the pid is alive: only its start time tells it from the recorder"
    assert record.route_for(EARS, d) == EARS, "no remap"
    assert record.brief(d) is None and record.tape_note(EARS, d) is None
    assert record.shown(d)["live"] is False
    assert record.live(record.read_take(), record.Host()) is False, "so the next start is not refused"


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_the_real_recorder_is_told_by_its_start_time(home):
    _live_take(home)
    assert record.live(record.read_take(), record.Host()) is True


def test_stop_on_a_stale_take_signals_nothing_and_clears_it(home, capsys):
    h = FakeHost(None)
    take = home / "old"
    take.mkdir()
    (home / "mouth" / "record.json").write_text(json.dumps(
        {"dir": str(take), "ears": EARS, "route": ROUTE, "pids": {"mix": 50001, "twin": 50002},
         "born": {"mix": "another process", "twin": "another process"}}))
    assert record.stop(host=h) == 0
    assert h.sigs == [], "a pid that is another process now is never signalled"
    assert "stale take: cleared" in capsys.readouterr().out
    assert not (home / "mouth" / "record.json").exists()
    assert h.said == [], "no tape stopped just now: nothing is said"


# -- F2: a recorder deaf to SIGINT ----------------------------------------------------

class DeafHost(FakeHost):
    """Its recorders ignore SIGINT; they die on DIES (SIGKILL), or never."""

    def __init__(self, tape, dies=signal.SIGKILL):
        super().__init__(tape)
        self.dies = dies

    def dies_on(self, sig):
        return self.dies is not None and sig == self.dies


def test_a_recorder_deaf_to_sigint_gets_term_then_kill_and_is_named(home, capsys):
    h = DeafHost(slate_tape())
    assert record.start(host=h) == 0
    capsys.readouterr()
    assert record.stop(host=h) == 0, "all three died on SIGKILL"
    out = capsys.readouterr().out
    assert [s for p, s in h.sigs if p == 40001] == [signal.SIGINT, signal.SIGTERM, signal.SIGKILL]
    assert "the mix recorder (pid 40001) is still running; sending SIGTERM" in out
    assert "the twin recorder (pid 40002) is still running; sending SIGKILL" in out
    assert not (home / "mouth" / "record.json").exists()
    assert h.said[-1] == ("Tape stopped.", EARS)


def test_a_recorder_that_survives_kill_is_named_and_stop_exits_4(home, capsys):
    h = DeafHost(slate_tape(), dies=None)
    assert record.start(host=h) == 0
    capsys.readouterr()
    assert record.stop(host=h) == 4
    out = capsys.readouterr().out
    assert "STILL RUNNING: the mix recorder (pid 40001) survived SIGKILL" in out
    assert (home / "mouth" / "record.json").exists(), "the mix recorder runs: the take is not called stopped"
    assert h.said[-1] == ("Recording.", EARS), "and Tape stopped. is not said"


def test_a_failed_gate_with_a_deaf_recorder_exits_4_not_3(home, capsys):
    h = DeafHost(np.zeros(48000 * 6), dies=None)
    assert record.start(host=h) == 4, "3 promises nothing is left running"
    out = capsys.readouterr().out
    assert "STILL RUNNING" in out and "nothing kept running" not in out


# -- F3: an error after the first spawn -----------------------------------------------

def test_an_error_after_the_spawn_halts_the_tapes_and_ends_the_remap(home, monkeypatch):
    def boom(*a, **k):
        raise ValueError("a tape that cannot be read")

    monkeypatch.setattr(tapecheck, "judge_file", boom)
    h = FakeHost(slate_tape())
    with pytest.raises(ValueError):
        record.start(host=h)
    assert set(h.signalled) == {40001, 40002}, "both tapes are stopped"
    assert not (home / "mouth" / "record.json").exists(), "and no line is remapped or called taped"


def test_ctrl_c_at_the_slate_halts_the_tapes(home):
    class Interrupted(FakeHost):
        def play(self, path, device):
            raise KeyboardInterrupt

    h = Interrupted(slate_tape())
    with pytest.raises(KeyboardInterrupt):
        record.start(host=h)
    assert set(h.signalled) == {40001, 40002}
    assert not (home / "mouth" / "record.json").exists()


# -- the notes: nothing a take holds can fail a line ----------------------------------

@pytest.mark.parametrize("doc", ['[1, 2]', '{"pids": 7}', '{"pids": {"mix": "x"}, "born": []}', 'not json'])
def test_a_bad_record_json_never_fails_a_line(home, doc):
    d = home / "mouth"
    (d / "record.json").write_text(doc)
    assert record.route_for(EARS, d) == EARS
    assert record.tape_note(EARS, d) is None and record.brief(d) is None


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_the_tape_note_reads_record_json_once(home, monkeypatch):
    _live_take(home)
    d = home / "mouth"
    reads = []
    real = record._read_json
    monkeypatch.setattr(record, "_read_json", lambda p: (reads.append(p), real(p))[1])
    assert record.tape_note("airpods", d).startswith("taped: take ")
    assert len(reads) == 1, "a stop between two reads raised out of mouth say"


# -- R11 and the tape check -----------------------------------------------------------

def test_the_float_tape_keeps_a_peak_over_1(tmp_path):
    x = np.full(4800, 1.07)
    x, _ = tapecheck.read_tail(float_wav(tmp_path / "hot.wav", x), 1.0)
    assert float(x.max()) == pytest.approx(1.07, abs=1e-6), "float is never clipped"


def test_the_judge_passes_the_slate_and_fails_a_hole(tmp_path):
    good = float_wav(tmp_path / "good.wav", slate_tape())
    assert tapecheck.judge_file(good)[0] == 0
    holed = slate_tape()
    holed[48000 + 60000:48000 + 61000] = 0.0
    assert tapecheck.judge_file(float_wav(tmp_path / "holed.wav", holed))[0] == 1
    fast = tapecheck.slate_samples(sr=44100)  # played at the wrong speed: wrong pitch, wrong length
    assert tapecheck.judge_file(float_wav(tmp_path / "fast.wav", np.concatenate([np.zeros(4800), fast])))[0] == 1


def test_read_tail_reads_pcm16_too(tmp_path):
    p = tapecheck.write_slate(tmp_path / "slate.wav")
    x, sr = tapecheck.read_tail(p, 10)
    assert sr == 48000 and x.shape[1] == 2 and tapecheck.judge(x, sr)[0] == 0


# -- R8, R11: the watchdog ------------------------------------------------------------

from mouth import recwatch  # noqa: E402


def _watch(tmp_path, pids):
    (tmp_path / "pids.json").write_text(json.dumps(pids))
    said = []
    return recwatch.Watch(tmp_path, ROUTE, lambda k, w, sp: said.append((k, sp))), said


def _tape(tmp_path, name, **kv):
    doc = {"alive": True, "updated": 1000.0, "lag_ms": 10, "overflows": 0, "peak_1s": 0.2, **kv}
    (tmp_path / f"{name}.json").write_text(json.dumps(doc))


def test_each_kind_of_trouble_is_told_once(tmp_path):
    w, said = _watch(tmp_path, {"mix": 1})
    _tape(tmp_path, "mix", lag_ms=10)
    w.round(1001.0, None)
    _tape(tmp_path, "mix", lag_ms=400, overflows=30)
    w.round(1001.0, None)
    w.round(1001.0, None)
    assert [k for k, _ in said] == ["mix-lag", "mix-overflow"]


def test_a_stale_tape_is_stopped_and_the_mic_is_watched_only_when_taped(tmp_path):
    w, said = _watch(tmp_path, {"mix": 1})
    _tape(tmp_path, "mix")
    w.round(1010.0, None)
    assert said == [("mix-stopped", True)], "no mic.json and no mic pid: no mic alarm"


def test_a_dead_twin_is_mailed_not_spoken(tmp_path):
    w, said = _watch(tmp_path, {"mix": 1, "twin": 2 ** 22 + 99})
    _tape(tmp_path, "mix")
    w.round(1001.0, None)
    assert ("twin", False) in said


def test_alarm_test_makes_it_bark(tmp_path):
    w, said = _watch(tmp_path, {"mix": 1})
    _tape(tmp_path, "mix")
    (tmp_path / "alarm-test").touch()
    w.round(1001.0, None)
    assert ("test", True) in said


def test_sigint_ends_the_watch_quietly(tmp_path):
    """R11: walkwatch's stop left a traceback in watch.log; this one exits 0 with none."""
    import signal as _signal
    import time as _time

    (tmp_path / "pids.json").write_text(json.dumps({"mix": 1}))
    _tape(tmp_path, "mix", updated=_time.time() + 60)
    env = {**os.environ, "MOUTH_DIR": str(tmp_path / "mouth")}
    p = subprocess.Popen([sys.executable, "-m", "mouth.recwatch", str(tmp_path), "--ears", "nowhere",
                          "--route", ROUTE, "--every", "0.3"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, env=env)
    _time.sleep(2.0)
    p.send_signal(_signal.SIGINT)
    out, _ = p.communicate(timeout=20)
    assert p.returncode == 0 and "Traceback" not in out, out
    assert "watch ended" in out


# -- R12: a seat knows it is taped ----------------------------------------------------

@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_brief_and_the_tape_note(home):
    d = home / "mouth"
    assert record.brief(d) is None and record.tape_note("airpods", d) is None
    take = _live_take(home)
    line = record.brief(d)
    assert line.startswith(f"taped: take {take.name} (since ")
    assert record.tape_note("AirPods", d) == line
    assert record.tape_note("default", d, default_name=lambda: "airpods") == line
    assert record.tape_note("MacBook Air Speakers", d) == "not taped: MacBook Air Speakers"


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_status_brief_prints_one_line_or_nothing(home, capsys):
    assert record.status(short=True) == 1 and capsys.readouterr().out == ""
    _live_take(home)
    assert record.status(short=True) == 0
    assert capsys.readouterr().out.startswith("taped: take ")


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_mouth_say_prints_the_taped_line_on_stderr(home, monkeypatch, capsys):
    from mouth import __main__ as cli
    _live_take(home)
    monkeypatch.setattr(cli, "_can_play", lambda dev: True)
    monkeypatch.setattr(cli, "say", lambda *a, **k: {"utt": "u1"})
    assert cli.main(["say", "--device", "airpods", "hello"]) == 0
    err = capsys.readouterr().err
    assert err.startswith("taped: take ")


def test_stop_says_tape_stopped_after_the_tapes_close(home):
    h = FakeHost(slate_tape())
    record.start(host=h)
    record.stop(host=h)
    assert h.said[-1] == ("Tape stopped.", EARS)


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_born_reads_the_same_in_any_zone_and_locale(monkeypatch):
    """F4: the seat writes born, the player (launchd, no LANG, no TZ) reads it."""
    proc = subprocess.Popen(["sleep", "30"])
    try:
        monkeypatch.setenv("LANG", "en_AU.UTF-8")
        monkeypatch.setenv("TZ", "Australia/Sydney")
        seat = record._born(proc.pid)
        monkeypatch.delenv("LANG")
        monkeypatch.delenv("LC_ALL", raising=False)
        monkeypatch.setenv("TZ", "Australia/Brisbane")
        player = record._born(proc.pid)
        assert seat and seat == player
    finally:
        proc.kill()
        proc.wait()


def _clear_locale(monkeypatch):
    for k in ("LANG", "LC_ALL", "LC_TIME"):
        monkeypatch.delenv(k, raising=False)


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_born_ignores_the_zone(monkeypatch):
    """F5, the TZ half: two zones whose offsets differ all year, locale fixed."""
    proc = subprocess.Popen(["sleep", "30"])
    try:
        _clear_locale(monkeypatch)
        monkeypatch.setenv("TZ", "UTC0")
        seat = record._born(proc.pid)
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        assert seat and seat == record._born(proc.pid)
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.needs_host     # the process table: the worker fence runs no ps
def test_born_ignores_the_locale(monkeypatch):
    """F5, the locale half: one zone, the seat's locale set outright, the player's none."""
    proc = subprocess.Popen(["sleep", "30"])
    try:
        monkeypatch.setenv("TZ", "UTC0")
        _clear_locale(monkeypatch)
        monkeypatch.setenv("LC_ALL", "en_AU.UTF-8")
        seat = record._born(proc.pid)
        _clear_locale(monkeypatch)
        assert seat and seat == record._born(proc.pid)
    finally:
        proc.kill()
        proc.wait()


class DeadMixHost(FakeHost):
    """The mix tape never says alive; the twin runs."""

    def spawn(self, log, argv):
        pid = super().spawn(log, argv)
        if "--status" in argv and argv[argv.index("mouth.tape") + 2].endswith("mix.wav"):
            Path(argv[argv.index("--status") + 1]).write_text(json.dumps({"alive": False}))
        return pid


def test_a_mix_that_never_starts_halts_the_twin_and_exits_1(home, capsys):
    h = DeadMixHost(slate_tape())
    assert record.start(host=h) == 1
    assert "the mix tape did not start" in capsys.readouterr().out
    assert 40002 in h.signalled, "the twin is stopped: nothing is left taping"
    assert not (home / "mouth" / "record.json").exists()


def test_a_mix_that_never_starts_with_a_survivor_exits_4(home, capsys):
    h = DeadMixHost(slate_tape())
    h.dies_on = lambda sig: False
    assert record.start(host=h) == 4
