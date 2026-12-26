"""The mixer takes a second held line while one sounds (flow bars, step 4: the mixer).

A held lane may be handed its whole line at once and sealed (``MixLane.write_whole``):
its last frame is then known. While it sounds, a second held lane may be placed after
it (``speech_lane(start_frame=, after=)``), on or after its last frame plus one. The
pacing thread pulls both, so the second begins on its frame, also in the block where
the first ends; when the first leaves, the second is the line.

The rig is test_mouth_mixer_hold's: a click track as the bed, on a recording null
output. A line is a ramp of small, distinct values, so the mix minus the bed reads
back each line's samples, and where they landed, exactly.
"""
from __future__ import annotations

import time

import numpy as np
import pytest

from mouth import output

from test_mouth_mixer import BLOCK, RATE, Rig  # noqa: F401 - the hand-built mixer
from test_mouth_mixer_hold import BEAT, CLICK, Bed


def line(n: int, base: float) -> np.ndarray:
    """``n`` distinct small samples: base, base + 1e-5, ... (never 0, never near a click)."""
    return (base + 1e-5 * np.arange(1, n + 1)).astype(np.float32)


def shut(rig: Rig, bed: Bed) -> None:
    """End the bed and cut any line still on the mixer, so a failed test leaves no
    mixer thread behind (no thread outlives its test)."""
    bed.stop.set()
    bed.t.join(2)
    for lane in (rig.mix.speech, getattr(rig.mix, "next_speech", None), rig.mix.bed):
        if lane is not None:
            lane.abort()
    rig.mix.wait_closed(2.0)


def bed_signal(n: int) -> np.ndarray:
    x = np.zeros(n, dtype=np.float32)
    x[np.arange(n) % BEAT == 0] = CLICK
    return x


def blocks(x: np.ndarray) -> list:
    return [x[i:i + BLOCK] for i in range(0, len(x), BLOCK)]


def placed(rig: Rig, bed: Bed, gap: int, a_len: int = 3 * BLOCK + 50, b_len: int = 2 * BLOCK + 13):
    """A held and sealed, then B held after it with ``gap`` frames between. Returns the
    two lanes, their samples and their first frames."""
    fa = bed.lane.frames_played + 3 * BLOCK
    a = rig.mix.speech_lane(RATE, start_frame=fa, meta={"text": "A", "who": "ivy"})
    xa = line(a_len, 0.01)
    a.write_whole(blocks(xa))
    assert a.sealed and a.last_frame == fa + a_len - 1
    fb = a.last_frame + 1 + gap
    b = rig.mix.speech_lane(RATE, start_frame=fb, after=a, meta={"text": "B", "who": "ivy"})
    xb = line(b_len, 0.02)
    b.write_whole(blocks(xb))
    return a, b, xa, xb, fa, fb


def voice(rig: Rig) -> np.ndarray:
    """Where the mix is not the click track alone: nonzero at every frame a line sounded
    (sample k is bed frame k). Its values are the mix minus the bed, close to the line's."""
    w = rig.written
    return w - bed_signal(len(w))


def heard(rig: Rig, at: int, x: np.ndarray) -> bool:
    """The mix from bed frame ``at`` is the bed plus ``x``, sample for sample (the same
    float32 sum the mixer makes)."""
    w = rig.written
    return np.array_equal(w[at:at + len(x)], bed_signal(len(w))[at:at + len(x)] + x)


@pytest.mark.parametrize("gap", [0, 1, BLOCK + 7])
def test_two_lines_back_to_back_are_exact_to_the_sample(monkeypatch, gap):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, xa, xb, fa, fb = placed(rig, bed, gap)
        a.drain()
        b.drain()
        time.sleep(0.1)
        assert bed.lane.underrun_frames == 0, "the click track ran dry: the rig, not the mixer"
    finally:
        shut(rig, bed)
    v = voice(rig)
    assert heard(rig, fa, xa)
    assert heard(rig, fb, xb)
    assert fb == fa + len(xa) + gap
    assert not v[fa + len(xa):fb].any(), "something sounded in the gap"
    assert not v[:fa].any() and not v[fb + len(xb):].any()
    assert a.underruns == b.underruns == 0 and a.underrun_frames == b.underrun_frames == 0


def test_a_line_placed_inside_the_one_before_is_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        fa = bed.lane.frames_played + 3 * BLOCK
        a = rig.mix.speech_lane(RATE, start_frame=fa)
        a.write_whole(blocks(line(2 * BLOCK, 0.01)))
        with pytest.raises(output.NotAfter, match="falls inside"):
            rig.mix.speech_lane(RATE, start_frame=a.last_frame, after=a)
        assert rig.mix.next_speech is None
        a.abort()
    finally:
        shut(rig, bed)


def test_a_line_after_a_lane_that_is_not_the_line_now_is_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        with pytest.raises(output.NotAfter, match="not the line now"):
            rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + 8 * BLOCK,
                                after=bed.lane)
    finally:
        shut(rig, bed)


def test_a_line_after_a_lane_that_is_not_sealed_is_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        fa = bed.lane.frames_played + 3 * BLOCK
        a = rig.mix.speech_lane(RATE, start_frame=fa)
        a.write(line(BLOCK, 0.01))                        # written, not handed whole
        with pytest.raises(output.NotAfter, match="not sealed"):
            rig.mix.speech_lane(RATE, start_frame=fa + 4 * BLOCK, after=a)
        a.abort()
    finally:
        shut(rig, bed)


def test_a_frame_that_has_passed_is_late(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        fa = bed.lane.frames_played + 2 * BLOCK
        a = rig.mix.speech_lane(RATE, start_frame=fa)
        a.write_whole(blocks(line(BLOCK, 0.01)))
        time.sleep(0.4)                                   # A has sounded; its writer has not drained
        assert a.frames_played == a.frames_queued
        with pytest.raises(output.LateStart):
            rig.mix.speech_lane(RATE, start_frame=a.last_frame + 1, after=a)
        a.drain()
    finally:
        shut(rig, bed)


def test_the_first_cut_before_its_end_leaves_the_second_on_its_frame(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, xa, xb, fa, fb = placed(rig, bed, gap=BLOCK, a_len=12 * BLOCK)
        while a.frames_played < 2 * BLOCK:                # A is sounding
            time.sleep(0.005)
        a.abort()
        assert rig.mix.speech is b and rig.mix.next_speech is None and b.held
        b.drain()
        time.sleep(0.1)
    finally:
        shut(rig, bed)
    v = voice(rig)
    assert heard(rig, fb, xb)
    assert not v[fb + len(xb):].any()


def test_the_second_cut_while_held_leaves_the_first_to_play_out(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, xa, xb, fa, fb = placed(rig, bed, gap=BLOCK)
        b.abort()
        assert rig.mix.next_speech is None and rig.mix.speech is a
        a.drain()
        time.sleep(0.1)
    finally:
        shut(rig, bed)
    v = voice(rig)
    assert heard(rig, fa, xa)
    assert not v[fa + len(xa):].any(), "the cut second line sounded"


def test_the_second_cut_after_it_became_the_line(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, xa, xb, fa, fb = placed(rig, bed, gap=0, b_len=12 * BLOCK)
        a.drain()
        assert rig.mix.speech is b
        while b.frames_played < 2 * BLOCK:
            time.sleep(0.005)
        b.abort()
        assert rig.mix.speech is None and rig.mix.takes_speech()
        time.sleep(0.1)
    finally:
        shut(rig, bed)
    v = voice(rig)
    played = int(np.count_nonzero(v[fb:fb + len(xb)]))
    assert 2 * BLOCK <= played < len(xb)
    assert heard(rig, fb, xb[:played])


def test_after_the_first_drains_the_second_is_the_line_until_it_drains(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, *_ = placed(rig, bed, gap=0)
        assert not rig.mix.takes_speech() and rig.mix.speech is a and rig.mix.next_speech is b
        a.drain()
        assert rig.mix.speech is b and rig.mix.next_speech is None
        assert not rig.mix.takes_speech()
        b.drain()
        assert rig.mix.speech is None and rig.mix.takes_speech()
    finally:
        shut(rig, bed)


def test_the_segment_note_names_the_second_when_it_becomes_the_line(monkeypatch):
    rig = Rig(monkeypatch)
    notes: list = []
    monkeypatch.setattr(rig.mix, "_segment", lambda how, text, who: notes.append((how, text)))
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, *_ = placed(rig, bed, gap=0)
        a.drain()
        b.drain()
        time.sleep(0.1)
    finally:
        shut(rig, bed)
    assert [n for n in notes if n[1] in ("A", "B")] == [("to", "A"), ("to", "B")]


def test_the_music_ending_under_a_held_second_makes_it_late(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        fa = bed.lane.frames_played + 2 * BLOCK
        a = rig.mix.speech_lane(RATE, start_frame=fa)
        a.write_whole(blocks(line(BLOCK, 0.01)))
        b = rig.mix.speech_lane(RATE, start_frame=a.last_frame + RATE, after=a)   # 1 s on
        b.write_whole(blocks(line(BLOCK, 0.02)))
        a.drain()
        bed.end()                                         # the song stops before B's frame
        with pytest.raises(output.LateStart, match="music it was held for ended"):
            b.drain()
        assert rig.mix.wait_closed(2.0)
    finally:
        shut(rig, bed)


def test_the_mixer_failing_with_the_second_held_tells_its_writer(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, *_ = placed(rig, bed, gap=RATE)             # B a second after A
        out = rig.outs[0]

        def broken(block):
            raise RuntimeError("the device went away")
        out.write = broken
        with pytest.raises(output.DeviceLost):
            b.drain()
        with pytest.raises(output.DeviceLost):
            a.drain()
    finally:
        shut(rig, bed)


def test_a_sealed_lane_holds_its_whole_line_at_once_and_takes_no_more(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + 3 * BLOCK)
        x = line(10 * BLOCK + 3, 0.01)                    # far past the FIFO's four blocks
        t0 = time.monotonic()
        lane.write_whole(blocks(x))
        assert time.monotonic() - t0 < 0.05, "write_whole waited for room"
        assert lane.frames_queued == len(x) and lane.q.qsize() == len(blocks(x))
        with pytest.raises(RuntimeError, match="sealed"):
            lane.write(line(BLOCK, 0.01))
        with pytest.raises(RuntimeError, match="sealed"):
            lane.write_whole(blocks(line(BLOCK, 0.01)))
        time.sleep(1.0)                                   # it plays out; its writer drains late
        assert lane.frames_played == len(x)
        assert lane.underruns == 0 and lane.underrun_frames == 0
        lane.drain()
    finally:
        shut(rig, bed)


def test_only_a_held_lane_is_handed_whole(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE)
        with pytest.raises(ValueError, match="only a held line"):
            lane.write_whole(blocks(line(BLOCK, 0.01)))
        lane.abort()
    finally:
        shut(rig, bed)


def test_the_second_is_charged_no_device_gap_from_before_its_first_frame(monkeypatch):
    rig = Rig(monkeypatch)
    out_holder: dict = {}
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a, b, *_ = placed(rig, bed, gap=RATE // 2)        # B half a second after A
        out = rig.outs[0]
        out_holder["out"] = out
        with rig.mix._lock:                               # a gap while B is still held
            out.device_gap_s = getattr(out, "device_gap_s", 0.0) + 0.3
            rig.mix._charge_gaps()
            out.device_gaps = getattr(out, "device_gaps", 0) + 1
            rig.mix._charge_gaps()
        assert b.held
        a.drain()
        b.drain()
    finally:
        shut(rig, bed)
    assert a.device_gap_s == pytest.approx(0.3) and a.device_gaps == 1
    assert b.device_gap_s == 0.0 and b.device_gaps == 0


def test_a_line_placed_after_one_on_another_device_is_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        fa = bed.lane.frames_played + 3 * BLOCK
        a = rig.mix.speech_lane(RATE, start_frame=fa)
        a.write_whole(blocks(line(BLOCK, 0.01)))
        with pytest.raises(output.NotAfter, match="another device"):
            output.open_output("AirPods Pro", RATE, start_frame=a.last_frame + 1, after=a)
        assert rig.mix.next_speech is None
        b = output.open_output("DEV-X", RATE, start_frame=a.last_frame + 1, after=a)  # its own, any case
        assert rig.mix.next_speech is b
        b.abort()
        a.abort()
    finally:
        shut(rig, bed)


def test_a_lane_that_has_begun_is_not_handed_whole(monkeypatch):
    """Begun, it may have run dry already, so its last frame would fall before its real
    end and a line placed after it would overlap its tail."""
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + 2 * BLOCK)
        lane.write(line(BLOCK, 0.01))
        while lane.frames_played == 0:                    # its frame came: it has begun
            time.sleep(0.005)
        with pytest.raises(RuntimeError, match="has begun"):
            lane.write_whole(blocks(line(BLOCK, 0.02)))
        assert not lane.sealed and lane.last_frame is None
        lane.abort()
    finally:
        shut(rig, bed)


def test_a_lane_the_mixer_found_empty_at_its_frame_is_not_sealed(monkeypatch):
    """The mixer marks a lane late under its own lock when it finds nothing written at the
    frame, so a write_whole after that raises LateStart, and the lane is never sealed."""
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + RATE)
        assert lane._pull_from(BLOCK, 0) is None          # the mixer's look, by hand
        assert lane.late is not None
        with pytest.raises(output.LateStart):
            lane.write_whole(blocks(line(BLOCK, 0.01)))
        assert not lane.sealed and lane.last_frame is None
    finally:
        shut(rig, bed)


def test_a_line_after_a_late_lane_is_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        a = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + RATE)
        a.write_whole(blocks(line(BLOCK, 0.01)))
        a.late = "the music it was held for ended"        # as _pull_held marks it
        with pytest.raises(output.NotAfter, match="late or cut"):
            rig.mix.speech_lane(RATE, start_frame=a.last_frame + 1, after=a)
        assert rig.mix.next_speech is None
    finally:
        shut(rig, bed)


@pytest.mark.parametrize("empty", [[], [np.zeros(0, dtype=np.float32)]])
def test_a_line_with_no_frames_is_not_handed_whole(monkeypatch, empty):
    """Sealed with nothing, it could never begin, and its last frame would fall before its
    first: a line could then be placed on its own frame."""
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + RATE)
        with pytest.raises(ValueError, match="at least one frame"):
            lane.write_whole(empty)
        assert not lane.sealed
    finally:
        shut(rig, bed)


def test_a_line_after_a_lane_held_on_another_song_is_refused(monkeypatch):
    """A's song ends while A sounds, and the next song's bed joins the same mixer: a frame
    for B would count the old song's frames on the new one. Refused."""
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    bed2 = None
    try:
        time.sleep(0.1)
        fa = bed.lane.frames_played + 2 * BLOCK
        a = rig.mix.speech_lane(RATE, start_frame=fa)
        a.write_whole(blocks(line(RATE, 0.01)))          # 1 s: it sounds through the change
        while a.frames_played == 0:
            time.sleep(0.005)
        bed.end()                                         # the song ends under A
        bed2 = Bed(rig.mix)                               # the next song joins the mixer
        assert bed2.lane is not None and rig.mix.speech is a and not a.late
        with pytest.raises(output.NotAfter, match="music changed"):
            rig.mix.speech_lane(RATE, start_frame=a.last_frame + 1, after=a)
        assert rig.mix.next_speech is None
    finally:
        if bed2 is not None:
            shut(rig, bed2)
        shut(rig, bed)
