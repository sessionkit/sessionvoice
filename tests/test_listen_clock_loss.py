"""EARS-530 repro-001: the stream clock loses time uncounted, and past 4 s barge-in is dead.

The capture stamps ``audio_ts`` as ``wall0 + stream_s`` (``_Capture._stamp``), where
stream time is frames consumed x 30 ms. Audio the source never delivers does not advance
stream time, so after a loss every ``audio_ts`` reads early and every ``lag_s`` reads
large, by the seconds lost, for the rest of the capture. Nothing counts it:
``input_overflows`` stayed 0 on every heartbeat in each field report, and a call has no
such counter at all. Past ``hold.BARGE_FRESH_S`` (4 s) of loss the mouth drops every
partial as stale, so nothing the user says can cut a line.

The ruled fix: stamp ears audio by the system clock. Never gate it on a counted overflow;
stamp each chunk by its arrival time, or re-anchor whenever stream time and wall time
drift apart past a bound, and log the drift as a gap event.

Three fake sources, no live capture. Each carries its own simulated wall clock, the one
the capture is handed as ``clock`` and the one ``heard`` stamps ``ts`` with, so a frame
"arrives" at the wall time it would have on a real device:

1. a fake MIC that silently drops frames (``input_overflows`` stays 0);
2. a fake CALL (``source: call``, ``device: call:N``, real time, CallSource-shaped) that
   drops frames;
3. a fake source that delivers audio SLOWER than real time and reports no overflow
   (as measured in the field: heartbeats 16-18 s apart per 15 s of audio).

Each fake says when each frame ARRIVED (``arrived``), as the mic's callback and a call's
socket read now do: the capture re-anchors its audio clock to that
(:class:`ears.lag.AudioClock`), never to when its own loop got to the frame, so a loop that
falls behind still shows as lag (tests/test_listen_audio_stamp.py).

The tests that were ``xfail(strict=True, reason="EARS-530")`` in repro-001 assert what
holds after the fix (fix-001 removed the marks). The gap event is ``audio-gap`` with its
seconds in ``gap_s`` (:data:`ears.lag.GAP_EVENT`, :data:`ears.lag.GAP_S`; docs/logs.md).
"""
from __future__ import annotations

import pytest

from ears import heard, lag
from ears.listen import FRAME_S, capture
from mouth import hold
from tests._anchor import ANCHOR_SUMMER

from listen_helpers import CountingSource, FakeSTT, RecordingSink, energy_detector, read_lines, synth

BASE = ANCHOR_SUMMER.timestamp()  # the simulated wall clock's start; any fixed value would do

GAP_EVENT = lag.GAP_EVENT  # "audio-gap": stream time and arrival came apart; re-anchored
GAP_FIELD = lag.GAP_S      # "gap_s": the seconds that event counts
ON_TIME_S = 1.0          # the bound the slice sets: lag_s under 1 s after the fix

# The scene: 2 s of room, then LOSS_S of audio lost, then the user barges in.
LOSS_S = 5.0             # past BARGE_FRESH_S (4 s): barge-in is dead today
DROP_AT_S = 2.0          # the stream second the loss happens at
SCENE = [("silence", 2.0), ("silence", 1.0), ("speech", 1.5), ("silence", 3.0)]
SPEECH_AT_S = 3.0        # the stream second the user starts speaking


class SimSource(CountingSource):
    """Frames from an array, unpaced, each 'arriving' at a simulated wall time.

    ``wall`` is the source's wall clock: it starts at BASE and moves ``FRAME_S * slow``
    per frame delivered, plus ``drops[i]`` seconds of audio lost just before frame ``i``.
    Nothing is counted for either: ``input_overflows`` (when the source has one) stays 0,
    as on every field heartbeat. ``arrived`` is that clock as each frame is yielded, the
    way the mic's callback and a call's socket read stamp it. ``truth`` maps a stream
    second to the wall time that audio was really spoken at, for the assertions."""

    def __init__(self, samples, *, name="mic", device="sim mic", drops=None, slow=1.0,
                 overflows=True):
        super().__init__(samples, device=device)
        self.name = name
        self.realtime = True  # stream time is wall time, as the mic and a call claim
        self.drops = dict(drops or {})
        self.slow = slow
        self.wall = BASE
        self.arrived = None
        self._lost_before: list[tuple[int, float]] = []  # (frame, seconds lost before it)
        if overflows:
            self.input_overflows = 0

    def frames(self):
        # ArraySource paces when realtime is set: these frames are never paced
        self.realtime = False
        try:
            for i, frame in enumerate(super().frames()):
                lost = self.drops.get(i, 0.0)
                if lost:
                    self.wall += lost
                    self._lost_before.append((i, lost))
                self.wall += FRAME_S * self.slow  # the frame's audio, then its arrival
                self.arrived = self.wall
                yield frame
        finally:
            self.realtime = True

    def clock(self) -> float:
        return self.wall

    @property
    def lost_s(self) -> float:
        return sum(s for _, s in self._lost_before)

    def truth(self, stream_s: float) -> float:
        """The wall time the audio at ``stream_s`` was spoken."""
        lost = sum(s for i, s in self._lost_before if i * FRAME_S <= stream_s + 1e-9)
        return BASE + stream_s * self.slow + lost


class FakeCall(SimSource):
    """CallSource-shaped: ``source: call``, ``device: call:N``, real time, an ``ended``
    reason, and no overflow counter at all (a call has none)."""

    def __init__(self, samples, *, call=7, **kw):
        super().__init__(samples, name="call", device=f"call:{call}", overflows=False, **kw)
        self.call = call
        self.ended = None


def drop_at(stream_s: float, seconds: float) -> dict:
    return {int(round(stream_s / FRAME_S)): seconds}


def run(tmp_path, src: SimSource, monkeypatch, *, heartbeat=1.0):
    """One capture over ``src``; ``heard`` stamps ``ts`` by the source's wall clock too, so
    the mouth reads the log exactly as it would have on the device."""
    monkeypatch.setattr(heard, "_now_iso", lambda: lag.iso(src.clock()))
    sink = RecordingSink(tmp_path, src)
    capture(src, FakeSTT(), sink, heartbeat=heartbeat, detector=energy_detector(), stt_workers=0,
            clock=src.clock)
    return read_lines(tmp_path)


def stamped(lines, after_s=None):
    """vad, partial and heartbeat rows (the ones the alarm and the mouth read), with the
    stream second their audio ended at; only those after ``after_s`` when given."""
    out = []
    for r in lines:
        if lag.LAG_S not in r:
            continue
        if r["kind"] == "partial":
            at = r["t1"]
        elif r.get("event") == heard.EV_VAD:
            at = r["at"]
        elif r.get("event") == heard.EV_HEARTBEAT:
            at = r["stream_s"]
        else:
            continue
        if after_s is None or at > after_s + 1e-9:
            out.append((at, r))
    return out


def gaps(lines):
    return [r for r in lines if r.get("event") == GAP_EVENT]


def mic(**kw) -> SimSource:
    return SimSource(synth(SCENE), drops=drop_at(DROP_AT_S, LOSS_S), **kw)


def call(**kw) -> FakeCall:
    return FakeCall(synth(SCENE), drops=drop_at(DROP_AT_S, LOSS_S), **kw)


# Slower than real time: 16.5 s of wall per 15 s of audio, as measured in the field.
# 60 s of audio arrive over 66 s: 6 s of drift by the end, past BARGE_FRESH_S.
SLOW = 16.5 / 15.0
SLOW_SCENE = [("silence", 55.0), ("speech", 1.5), ("silence", 3.5)]
SLOW_SPEECH_AT_S = 55.0


def slow() -> SimSource:
    return SimSource(synth(SLOW_SCENE), device="sim slow mic", slow=SLOW)


DROPPERS = [pytest.param(mic, id="mic"), pytest.param(call, id="call")]


# -- the fakes do what they say (these pass today and after the fix) -------------------


@pytest.mark.parametrize("make", DROPPERS)
def test_a_dropping_source_loses_wall_time_and_counts_nothing(make, tmp_path, monkeypatch):
    src = make()
    lines = run(tmp_path, src, monkeypatch)
    assert src.lost_s == LOSS_S
    stream_s = src.yielded * FRAME_S
    assert src.clock() == pytest.approx(BASE + stream_s + LOSS_S, abs=1e-3)
    assert getattr(src, "input_overflows", 0) == 0  # nothing counted the loss
    beats = [r for r in lines if r.get("event") == heard.EV_HEARTBEAT]
    assert beats and all(r.get("input_overflows", 0) == 0 for r in beats)
    assert any(r["kind"] == "partial" for r in lines)  # the user's words were heard


def test_the_fake_call_is_shaped_like_a_call(tmp_path, monkeypatch):
    lines = run(tmp_path, call(), monkeypatch)
    rows = [r for r in lines if r["kind"] in ("partial", "turn") or r.get("event") == heard.EV_HEARTBEAT]
    assert rows and all(r["source"] == "call" and r["device"] == "call:7" for r in rows)
    beats = [r for r in lines if r.get("event") == heard.EV_HEARTBEAT]
    assert beats and all("input_overflows" not in r for r in beats)  # a call has no counter


def test_a_slow_source_drifts_and_counts_nothing(tmp_path, monkeypatch):
    src = slow()
    lines = run(tmp_path, src, monkeypatch, heartbeat=15.0)
    stream_s = src.yielded * FRAME_S
    assert src.clock() - (BASE + stream_s) == pytest.approx(stream_s * (SLOW - 1.0), abs=1e-3)
    assert src.clock() - (BASE + stream_s) > hold.BARGE_FRESH_S
    beats = [r for r in lines if r.get("event") == heard.EV_HEARTBEAT]
    assert len(beats) == 4 and all(r["input_overflows"] == 0 for r in beats)


# -- what holds after the fix (repro-001's xfails; fix-001 flipped them) ---------------


@pytest.mark.parametrize("make", DROPPERS)
def test_dropped_seconds_do_not_show_as_lag(make, tmp_path, monkeypatch):
    """Before the fix every vad, partial and heartbeat after the drop read ``lag_s`` ~=
    LOSS_S: the loop was on time, the stamp was not."""
    src = make()
    lines = run(tmp_path, src, monkeypatch)
    after = stamped(lines, after_s=DROP_AT_S + 1.0)
    assert {r.get("event") or r["kind"] for _, r in after} >= {"partial", heard.EV_VAD, heard.EV_HEARTBEAT}
    for at, r in after:
        assert r["lag_s"] < ON_TIME_S, r
        assert lag.audio_t(r) == pytest.approx(src.truth(at), abs=ON_TIME_S), r


@pytest.mark.parametrize("make", DROPPERS)
def test_a_drop_is_logged_as_a_gap_event_counting_it(make, tmp_path, monkeypatch):
    src = make()
    lines = run(tmp_path, src, monkeypatch)
    said = gaps(lines)
    assert said, f"no {GAP_EVENT!r} event for {LOSS_S} s lost"
    assert sum(r[GAP_FIELD] for r in said) == pytest.approx(LOSS_S, abs=ON_TIME_S)
    first_after_drop = min(r["seq"] for _, r in stamped(lines, after_s=DROP_AT_S + FRAME_S))
    assert said[0]["seq"] <= first_after_drop + 1  # logged when it is seen, not at the end
    assert all(r["source"] == src.name and r["device"] == src.device for r in said)


@pytest.mark.parametrize("make", DROPPERS)
def test_barge_in_stays_fresh_after_more_than_4s_of_loss(make, tmp_path, monkeypatch):
    """The mouth's own reader (``hold._mic_partials_since``) over the capture's log: the
    user speaks after LOSS_S (> BARGE_FRESH_S) of lost audio, during a line begun just
    before. Before the fix every partial was dropped as stale."""
    src = make()
    lines = run(tmp_path, src, monkeypatch)
    line_began = src.truth(SPEECH_AT_S) - 0.5  # a mouth line's first frame, before he speaks
    sources = hold.barge_sources_for(src.device)
    worded = [r for r in lines if r["kind"] == "partial" and r["t0"] >= SPEECH_AT_S - 0.5]
    assert worded
    fresh = hold._mic_partials_since(line_began, tmp_path, sources)
    assert [r["seq"] for r in fresh] == [r["seq"] for r in worded]
    assert all(stale is None for _, stale in hold._partials_since(line_began, tmp_path, sources))


def test_a_slow_source_stays_on_time(tmp_path, monkeypatch):
    """Audio that arrives slower than real time, no overflow: ``lag_s`` must stay under
    1 s on every vad, partial and heartbeat (before the fix it climbed to the drift, ~6 s)."""
    src = slow()
    lines = run(tmp_path, src, monkeypatch, heartbeat=15.0)
    rows = stamped(lines)
    assert {r.get("event") or r["kind"] for _, r in rows} >= {"partial", heard.EV_VAD, heard.EV_HEARTBEAT}
    for at, r in rows:
        assert r["lag_s"] < ON_TIME_S, r
        assert lag.audio_t(r) == pytest.approx(src.truth(at), abs=ON_TIME_S), r


def test_a_slow_source_logs_its_drift_as_gap_events(tmp_path, monkeypatch):
    src = slow()
    lines = run(tmp_path, src, monkeypatch, heartbeat=15.0)
    drift = src.clock() - (BASE + src.yielded * FRAME_S)
    said = gaps(lines)
    assert said, f"no {GAP_EVENT!r} event for {drift:.1f} s of drift"
    assert sum(r[GAP_FIELD] for r in said) == pytest.approx(drift, abs=ON_TIME_S)


def test_barge_in_stays_fresh_on_a_slow_source(tmp_path, monkeypatch):
    src = slow()
    lines = run(tmp_path, src, monkeypatch, heartbeat=15.0)
    line_began = src.truth(SLOW_SPEECH_AT_S) - 0.5
    worded = [r for r in lines if r["kind"] == "partial" and r["t0"] >= SLOW_SPEECH_AT_S - 0.5]
    assert worded
    fresh = hold._mic_partials_since(line_began, tmp_path, hold.barge_sources_for(src.device))
    assert [r["seq"] for r in fresh] == [r["seq"] for r in worded]
