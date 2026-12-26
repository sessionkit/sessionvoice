"""EARS-530 fix-001: the audio clock is re-anchored to when the audio ARRIVED.

tests/test_listen_clock_loss.py holds the repro's three fake sources (a mic and a call
that drop frames, a source slower than real time). This file holds the rest of the fix:

- :class:`ears.lag.AudioClock` alone: the first frame anchors silently, jitter under the
  bound is ignored, a gap either way re-anchors and is counted, and each record is stamped
  by the anchor in force at its own stream second;
- the REAL :class:`MicSource` and :class:`CallSource` stamp ``arrived`` where the audio
  comes in (the PortAudio callback, the ear leg's socket read), and a hole in it reaches
  the heard log as an ``audio-gap`` with barge-in still fresh;
- a frame loop that falls behind audio that arrived on time is NOT re-anchored away: it
  still shows as ``lag_s``, and no gap is written.

No live capture: a fake ``sounddevice``, a fake ear leg, and simulated clocks.
"""
from __future__ import annotations

import os
import socket
import struct
import tempfile
import threading
import json
from types import SimpleNamespace

import numpy as np
import pytest

from ears import heard, lag
from ears.listen import FRAME_S, SAMPLE_RATE, capture, sources
from ears.listen.sources import FRAME_SAMPLES, CallSource, MicSource
from mouth import hold
from tests._anchor import ANCHOR_SUMMER

from listen_helpers import CountingSource, FakeSTT, RecordingSink, energy_detector, read_lines, synth

BASE = ANCHOR_SUMMER.timestamp()
LOSS_S = 5.0
SCENE = [("silence", 2.0), ("silence", 1.0), ("speech", 1.5), ("silence", 3.0)]
SPEECH_AT_S = 3.0
DROP_AT_S = 2.0


# -- AudioClock alone ---------------------------------------------------------------------


def test_the_first_frame_anchors_silently():
    """The time from listen-started to the first frame is the device opening, not loss."""
    c = lag.AudioClock(BASE)
    assert c.arrived(FRAME_S, BASE + 1.7 + FRAME_S) is None
    assert c.wall0 == pytest.approx(BASE + 1.7)
    assert c.gaps == 0 and c.total_gap_s == 0.0


def test_jitter_under_the_bound_is_ignored():
    c = lag.AudioClock(BASE)
    c.arrived(FRAME_S, BASE + FRAME_S)
    for n, jitter in enumerate([0.02, -0.03, 0.24, -0.24, 0.1], start=2):
        assert c.arrived(n * FRAME_S, BASE + n * FRAME_S + jitter) is None
    assert c.wall0 == pytest.approx(BASE) and c.gaps == 0


def test_a_late_arrival_past_the_bound_reanchors_and_counts_the_gap():
    c = lag.AudioClock(BASE)
    c.arrived(FRAME_S, BASE + FRAME_S)
    gap = c.arrived(2.04, BASE + 2.04 + 5.0, 2.01)
    assert gap == {lag.GAP_S: 5.0, "at": 2.01, "total_gap_s": 5.0}
    assert c.wall0 == pytest.approx(BASE + 5.0)
    assert c.wall(3.0) == pytest.approx(BASE + 8.0)   # after the gap: the new anchor
    assert c.wall(1.5) == pytest.approx(BASE + 1.5)   # before it: its own, the old one


def test_an_early_arrival_past_the_bound_pulls_the_anchor_back():
    """A block that came in late and re-anchored forward, then a burst that catches up:
    audio cannot arrive before it is spoken, so the anchor comes back, counted negative."""
    c = lag.AudioClock(BASE)
    c.arrived(FRAME_S, BASE + FRAME_S)
    assert c.arrived(1.02, BASE + 1.02 + 1.0, 0.99)[lag.GAP_S] == 1.0
    gap = c.arrived(1.5, BASE + 1.5 + 0.7, 1.47)
    assert gap[lag.GAP_S] == pytest.approx(-0.3) and gap["total_gap_s"] == pytest.approx(0.7)
    assert c.gaps == 2


def test_a_second_on_a_reanchor_is_the_end_before_it_or_the_start_after_it():
    """A record ending exactly on the gap ended before it (the earlier, staler reading); a
    voice onset there began after it."""
    c = lag.AudioClock(BASE)
    c.arrived(FRAME_S, BASE + FRAME_S)
    c.arrived(2.04, BASE + 7.04, 2.01)
    assert c.wall(2.01) == pytest.approx(BASE + 2.01)
    assert c.wall(2.01, start=True) == pytest.approx(BASE + 7.01)


def test_old_anchors_are_pruned_but_the_one_a_record_still_needs_is_kept():
    c = lag.AudioClock(BASE, keep_s=10.0)
    c.arrived(FRAME_S, BASE + FRAME_S)
    for k in range(1, 6):  # a 1 s gap every 5 s
        c.arrived(5.0 * k, BASE + 5.0 * k + k, 5.0 * k - FRAME_S)
    # at 25 s, anchors from before 15 s are gone, except the one in force at 15 s
    assert len(c._anchors) <= 4
    assert c.wall(16.0) == pytest.approx(BASE + 16.0 + 3)
    assert c.wall(24.0) == pytest.approx(BASE + 24.0 + 4)
    assert c.total_gap_s == pytest.approx(5.0) and c.gaps == 5


# -- the real sources stamp arrival where the audio comes in ----------------------------


class Ticks:
    """A wall clock that hands out the next scripted time per call."""

    def __init__(self, times):
        self.times, self.calls = list(times), 0

    def __call__(self):
        self.calls += 1
        return self.times.pop(0)


def _mic_with_blocks(monkeypatch, blocks, arrivals):
    """A real MicSource on a fake sounddevice, its callback already run once per block at
    the given wall times (the queue holds them, as it would behind a busy loop)."""
    seen = {}

    class Stream:
        def __init__(self, **kw):
            seen["callback"] = kw["callback"]

        def start(self):
            pass

    fake = SimpleNamespace(query_devices=lambda *a, **k: {"default_samplerate": 16000}, InputStream=Stream)
    monkeypatch.setattr(sources, "_sd", lambda: fake)
    monkeypatch.setattr(sources, "resolve_input_device", lambda device=None: (None, "fake mic"))
    mic = MicSource(stall_s=0.05, clock=Ticks(arrivals))
    mic._open()
    for b in blocks:
        seen["callback"](b.reshape(-1, 1), len(b), None, None)
    mic._open = lambda: None  # frames() opens again: the stream is already "running"
    return mic


def test_the_mic_stamps_each_frame_with_its_blocks_arrival(monkeypatch):
    audio = np.zeros(FRAME_SAMPLES * 4, dtype=np.int16)
    blocks = [audio[i:i + FRAME_SAMPLES] for i in range(0, len(audio), FRAME_SAMPLES)]
    mic = _mic_with_blocks(monkeypatch, blocks, [BASE + 0.03, BASE + 0.06, BASE + 5.09, BASE + 5.12])
    assert mic.arrived is None  # nothing yielded yet
    got = []
    for _ in mic.frames():
        got.append(mic.arrived)
        if len(got) == 4:
            break
    assert got == pytest.approx([BASE + 0.03, BASE + 0.06, BASE + 5.09, BASE + 5.12])
    assert mic.input_overflows == 0  # the hole was never counted


def test_a_frame_split_across_blocks_ends_where_its_last_sample_came_in():
    """Blocks that do not line up with frames (a resampled device): a frame's end came in
    with the block that completed it, less what of that block is still buffered."""
    assert sources._frame_arrived(BASE + 1.0, 160) == pytest.approx(BASE + 1.0 - 0.01)
    assert sources._frame_arrived(BASE + 1.0, 0) == BASE + 1.0


def _serve(path, frames, end=b"call-ended", call=7):
    """A fake Delta ear leg: the probe, then one call's A frames and an E."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            f = c.makefile("rb")
            hdr = json.loads(f.readline())
            if hdr.get("probe"):
                c.sendall((json.dumps({"ok": True, "calls": [call], "rate": SAMPLE_RATE}) + "\n").encode())
            else:
                c.sendall((json.dumps({"ok": True, "call": call, "rate": SAMPLE_RATE}) + "\n").encode())
                for pcm in frames:
                    c.sendall(b"A" + struct.pack(">I", len(pcm)) + pcm)
                c.sendall(b"E" + struct.pack(">I", len(end)) + end)
            c.close()

    threading.Thread(target=loop, daemon=True).start()
    return srv


@pytest.fixture
def sock():
    d = tempfile.mkdtemp(prefix="ac-")
    p = os.path.join(d, "call-ears.sock")
    yield p
    if os.path.exists(p):
        os.unlink(p)


def test_the_call_stamps_each_frame_when_its_bytes_were_read(sock):
    """The bot sends 20 ms messages; frames are 30 ms. Each frame's arrival is the read of
    the message that completed it, less the part of that message buffered behind it."""
    msgs = [(np.ones(320, dtype="<i2") * i).tobytes() for i in range(1, 7)]  # 6 x 20 ms = 4 frames
    reads = [BASE + 0.02 * k for k in range(1, 7)]
    srv = _serve(sock, msgs)
    try:
        src = CallSource(None, socks=[sock], clock=Ticks(reads))
        got = []
        for _ in src.frames():
            got.append(src.arrived)
        assert src.ended == "call-ended"
    finally:
        srv.close()
    # frame 1 is completed by message 2 (640 buffered, 160 behind it), frame 2 by message 3
    # (exactly 480), frame 3 by message 5, frame 4 by message 6
    assert got == pytest.approx([reads[1] - 0.01, reads[2], reads[4] - 0.01, reads[5]])


# -- end to end: the real sources, a hole in arrival, the heard log ------------------------


def _blocks(samples, n=FRAME_SAMPLES):
    return [samples[i:i + n] for i in range(0, len(samples), n)]


def _gaps(lines):
    return [r for r in lines if r.get("event") == lag.GAP_EVENT]


def _barge_fresh(lines, directory, device, line_began):
    worded = [r for r in lines if r["kind"] == "partial" and r["t0"] >= SPEECH_AT_S - 0.5]
    assert worded
    fresh = hold._mic_partials_since(line_began, directory, hold.barge_sources_for(device))
    return [r["seq"] for r in fresh] == [r["seq"] for r in worded]


def test_a_real_mic_with_a_hole_in_its_callbacks_logs_the_gap_and_barge_in_stays_fresh(monkeypatch, tmp_path):
    """CoreAudio skips 5 s of input and flags nothing: the next callback simply comes 5 s
    late. The capture's own clock is on time with each frame (the loop is not behind)."""
    blocks = _blocks(synth(SCENE))
    drop = int(round(DROP_AT_S / FRAME_S))
    arrivals = [BASE + (i + 1) * FRAME_S + (LOSS_S if i >= drop else 0.0) for i in range(len(blocks))]
    mic = _mic_with_blocks(monkeypatch, blocks, arrivals)
    now = lambda: mic.arrived if mic.arrived is not None else BASE  # noqa: E731
    monkeypatch.setattr(heard, "_now_iso", lambda: lag.iso(now()))
    res = capture(mic, FakeSTT(), RecordingSink(tmp_path), heartbeat=1.0, detector=energy_detector(),
                  stt_workers=0, clock=now, ceiling=len(blocks) * FRAME_S)
    assert res.reason == "ceiling"
    lines = read_lines(tmp_path)
    said = _gaps(lines)
    assert len(said) == 1
    g = said[0]
    assert g[lag.GAP_S] == pytest.approx(LOSS_S, abs=0.01) and g["frames"] == round(LOSS_S / FRAME_S)
    assert g["at"] == pytest.approx(drop * FRAME_S) and g["input_overflows"] == 0
    assert g["source"] == "mic" and g["device"] == "fake mic" and "behind" in g["text"]
    after = [r for r in lines if lag.LAG_S in r and r["kind"] != "turn" and r["seq"] > g["seq"]]
    assert after and all(r["lag_s"] < 1.0 for r in after)
    assert _barge_fresh(lines, tmp_path, "fake mic", BASE + LOSS_S + SPEECH_AT_S - 0.5)


def test_a_real_call_with_a_hole_in_its_reads_logs_the_gap_and_barge_in_stays_fresh(sock, monkeypatch, tmp_path):
    msgs = [b.astype("<i2").tobytes() for b in _blocks(synth(SCENE), 320)]
    drop = int(round(DROP_AT_S / 0.02))
    reads = [BASE + (k + 1) * 0.02 + (LOSS_S if k >= drop else 0.0) for k in range(len(msgs))]
    srv = _serve(sock, msgs)
    try:
        src = CallSource(None, socks=[sock], clock=Ticks(reads))
        now = lambda: src.arrived if src.arrived is not None else BASE  # noqa: E731
        monkeypatch.setattr(heard, "_now_iso", lambda: lag.iso(now()))
        res = capture(src, FakeSTT(), RecordingSink(tmp_path), heartbeat=1.0, detector=energy_detector(),
                      stt_workers=0, clock=now)
    finally:
        srv.close()
    assert res.reason == "eof"
    lines = read_lines(tmp_path)
    said = _gaps(lines)
    assert len(said) == 1
    g = said[0]
    assert g[lag.GAP_S] == pytest.approx(LOSS_S, abs=0.02)
    assert g["source"] == "call" and g["device"] == "call:7" and "input_overflows" not in g
    assert _barge_fresh(lines, tmp_path, "call:7", BASE + LOSS_S + SPEECH_AT_S - 0.5)


# -- a loop behind its audio is not re-anchored away ---------------------------------------


class OnTime(CountingSource):
    """Frames that ARRIVE on time (``arrived`` = BASE + stream time), unpaced, claiming real
    time like the mic. The capture's clock is what falls behind: the frame loop stalled."""

    def __init__(self, samples):
        super().__init__(samples)
        self.arrived = None

    def frames(self):
        try:
            for frame in super().frames():
                self.arrived = BASE + self.yielded * FRAME_S
                yield frame
        finally:
            self.realtime = True


def test_a_loop_behind_on_time_audio_still_shows_its_lag_and_writes_no_gap(tmp_path, monkeypatch):
    """The 10-07 shape (a stalled recogniser), with a source that stamps arrival: the
    audio came in on time, so nothing re-anchors, and every record shows the loop's 90 s."""
    src = OnTime(synth([("silence", 1.0), ("speech", 1.5), ("silence", 3.0)]))
    src.realtime = True
    clock = lambda: BASE + src.yielded * FRAME_S + (90.0 if src.yielded * FRAME_S > 1.2 else 0.0)  # noqa: E731
    monkeypatch.setattr(heard, "_now_iso", lambda: lag.iso(clock()))
    capture(src, FakeSTT(), RecordingSink(tmp_path, src), heartbeat=1.0, detector=energy_detector(),
            stt_workers=0, clock=clock)
    lines = read_lines(tmp_path)
    assert _gaps(lines) == []
    partials = [r for r in lines if r["kind"] == "partial"]
    assert partials and all(90.0 <= r["lag_s"] < 90.5 for r in partials)
    for r in partials:
        assert lag.audio_t(r) == pytest.approx(BASE + r["t1"], abs=0.001)


def test_a_call_whose_frame_loop_falls_behind_shows_lag_not_a_gap(sock, monkeypatch, tmp_path):
    """The REAL CallSource, its audio all on time, and a frame loop that stalls 2 s (as it
    does each turn end, waiting on the re-decode). The bot queues a slow listener's audio
    (up to 5 s), so the loop finds it waiting. The ear leg must be read off the frame
    loop's thread: stamped when the loop got to it, the backlog read as a 2 s audio-gap
    and the late words as fresh. It is lag, and must show as lag."""
    msgs = [b.astype("<i2").tobytes() for b in _blocks(synth(SCENE), 320)]
    loop_thread = threading.current_thread()
    reads = iter([BASE + (k + 1) * 0.02 for k in range(len(msgs))])  # the bot's pace: on time
    state = {"yielded": 0}
    stall_s, stall_at_s = 2.0, 1.2

    def loop_now():
        t = state["yielded"] * FRAME_S
        return BASE + t + (stall_s if t > stall_at_s else 0.0)

    def clock():  # one wall clock: the loop's thread is behind, the reader keeps up
        return loop_now() if threading.current_thread() is loop_thread else next(reads)

    class Counted(CallSource):
        def frames(self):
            for f in super().frames():
                state["yielded"] += 1
                yield f

    srv = _serve(sock, msgs)
    try:
        src = Counted(None, socks=[sock], clock=clock)
        monkeypatch.setattr(heard, "_now_iso", lambda: lag.iso(loop_now()))
        res = capture(src, FakeSTT(), RecordingSink(tmp_path), heartbeat=1.0, detector=energy_detector(),
                      stt_workers=0, clock=loop_now)
    finally:
        srv.close()
    assert res.reason == "eof"
    lines = read_lines(tmp_path)
    assert _gaps(lines) == []
    late = [r for r in lines if lag.LAG_S in r and r["kind"] == "partial"]
    assert late and all(stall_s <= r["lag_s"] < stall_s + 0.5 for r in late), late
    for r in late:
        assert lag.audio_t(r) == pytest.approx(BASE + r["t1"], abs=0.001)


def test_a_record_of_audio_before_a_gap_written_after_it_keeps_its_own_time(tmp_path, monkeypatch):
    """Speech ends just before 3 s of audio is lost. Its voice offset (210 ms of quiet
    later) and its turn (2 s later) are written after the re-anchor, about audio from
    before it. Each is stamped by the anchor its own audio was under: its true time, and a
    lag that says how long ago that really was (never a fresh-looking one)."""
    samples = synth([("silence", 1.0), ("speech", 0.9), ("silence", 4.0)])
    blocks = _blocks(samples)
    drop = int(round(1.95 / FRAME_S))
    arrivals = [BASE + (i + 1) * FRAME_S + (3.0 if i >= drop else 0.0) for i in range(len(blocks))]
    mic = _mic_with_blocks(monkeypatch, blocks, arrivals)
    now = lambda: mic.arrived if mic.arrived is not None else BASE  # noqa: E731
    monkeypatch.setattr(heard, "_now_iso", lambda: lag.iso(now()))
    capture(mic, FakeSTT(), RecordingSink(tmp_path), heartbeat=0.0, detector=energy_detector(),
            stt_workers=0, clock=now, ceiling=len(blocks) * FRAME_S)
    lines = read_lines(tmp_path)
    gap = _gaps(lines)[0]
    assert gap[lag.GAP_S] == pytest.approx(3.0)
    late = {(r.get("event") or r["kind"]): r for r in lines if lag.LAG_S in r and r["seq"] > gap["seq"]
            and (r.get("at") if r.get("event") == heard.EV_VAD else r.get("t1", 99)) <= gap["at"]}
    assert set(late) == {heard.EV_VAD, "turn"}  # the offset, then the turn
    assert late[heard.EV_VAD]["speech"] is False
    for r in late.values():
        at = r["at"] if r["kind"] == "event" else r["t1"]
        assert lag.audio_t(r) == pytest.approx(BASE + at, abs=0.001), r
        assert r["lag_s"] > 3.0, r  # said more than 3 s before it was written


def test_the_source_protocol_still_declares_frames_and_close():
    """The arrival helper sits beside the protocol, not inside it: the protocol keeps its
    two methods, and the helper is a plain function with no nested dead code."""
    assert callable(getattr(sources.Source, "frames", None))
    assert callable(getattr(sources.Source, "close", None))
    assert not any(isinstance(c, type(sources._frame_arrived.__code__))
                   for c in sources._frame_arrived.__code__.co_consts)
