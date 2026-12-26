"""The mixer holds a line until a frame of the music.

A line's lane may carry ``start_frame``, a frame of the bed. The pacing thread
takes nothing from it until the block in which the bed reaches that frame, and
begins it at that frame's exact offset inside the block. A frame already passed
is refused (``LateStart``), never played late, so the caller can take the next.

The rig: the bed is a click (0.5) every ``BEAT`` frames; a line is ``S`` frames
of silence and then one sample (0.25), so its "stress" is ``S`` frames in, and
it is held for ``F - S`` to put the stress on click ``F``. On its click the mix
reads 0.75; a sample off reads 0.25 beside a 0.5. Every block is recorded on a
null output, so where each line landed is read from the mix itself.
"""

from __future__ import annotations

import random
import threading
import time

import numpy as np
import pytest

from mouth import output

from test_mouth_mixer import BLOCK, RATE, Rig  # noqa: F401 - the hand-built mixer

BEAT = 2 * BLOCK          # a click every 0.1 s: two blocks, so offsets vary in a block
CLICK, STRESS = 0.5, 0.25


def clip(s: int, tail: int = 600) -> np.ndarray:
    x = np.zeros(s + tail, dtype=np.float32)
    x[s] = STRESS
    return x


class Bed:
    """A click track fed into the mixer's bed lane until stopped."""

    def __init__(self, mix: output.Mixer) -> None:
        self.lane = mix.bed_lane()
        self.stop = threading.Event()
        self.t = threading.Thread(target=self._feed, daemon=True)
        self.t.start()

    def _feed(self) -> None:
        k = 0
        try:
            while not self.stop.is_set():
                b = np.zeros(BLOCK, dtype=np.float32)
                b[np.arange(k, k + BLOCK) % BEAT == 0] = CLICK
                k += BLOCK
                self.lane.write(b)
        except output.DeviceLost:
            pass

    def end(self) -> None:
        self.stop.set()
        self.t.join(2)
        self.lane.abort()


def say_held(mix: output.Mixer, x: np.ndarray, start_frame: int) -> output.MixLane:
    """Write a held line the way play_one writes one: block by block, then drain."""
    lane = mix.speech_lane(RATE, start_frame=start_frame)
    assert lane is not None and lane.held
    for i in range(0, len(x), BLOCK):
        lane.write(x[i:i + BLOCK])
    lane.drain()
    return lane


def landed(mix_out: np.ndarray) -> tuple[int, int]:
    """(stresses on a click, stresses off every click), read from the mix."""
    on = int(np.isclose(mix_out, CLICK + STRESS).sum())
    off = int(np.isclose(mix_out, STRESS).sum())
    return on, off


def errors(mix_out: np.ndarray, targets: list) -> list:
    """The second method: each stress's place in the mix minus its click's frame,
    in samples. The mix's sample k is the bed's frame k while the bed never ran
    dry (``place`` asserts it)."""
    at = np.nonzero(np.isclose(mix_out, STRESS) | np.isclose(mix_out, CLICK + STRESS))[0]
    return [int(at[np.argmin(np.abs(at - f))]) - f for f in targets] if len(at) else []


def place(rig: Rig, trials: int = 20, seed: int = 7) -> tuple[int, int, list, list]:
    """``trials`` lines, each asked at a random moment for the first click it can make."""
    rnd = random.Random(seed)
    bed = Bed(rig.mix)
    time.sleep(0.15)
    offsets, targets = [], []
    try:
        for _ in range(trials):
            time.sleep(rnd.uniform(0.0, 0.1))           # a line arrives at any moment
            s = rnd.randrange(0, 3 * BLOCK)               # where its stress falls in it
            head = bed.lane.frames_played + 2 * BLOCK      # room to write it first
            f = -(-(head + s) // BEAT) * BEAT              # the first click it can make
            offsets.append((f - s) % BLOCK)
            targets.append(f)
            say_held(rig.mix, clip(s), f - s)
        time.sleep(0.1)
        assert bed.lane.underrun_frames == 0, "the click track ran dry: the rig, not the mixer"
    finally:
        bed.end()
    on, off = landed(rig.written)
    return on, off, offsets, errors(rig.written, targets)


def test_twenty_held_lines_land_on_their_clicks_to_the_sample(monkeypatch):
    rig = Rig(monkeypatch)
    on, off, offsets, err = place(rig)
    assert (on, off) == (20, 0), f"{on} stresses on a click, {off} off one"
    assert err == [0] * 20, f"samples off: {err}"
    assert len(set(offsets)) > 10, "the starts did not vary inside a block"


def test_the_placement_check_fails_a_start_one_block_out(monkeypatch):
    """The planted fault: the pacing thread believes each block begins one block
    earlier than it does, so a held line starts one block late. The check above
    must see every stress off its click."""
    real = output.Mixer._pull_held

    def one_block_out(self, lane, n, bed, start, bed_filled):
        return real(self, lane, n, bed, start - n, bed_filled)
    monkeypatch.setattr(output.Mixer, "_pull_held", one_block_out)
    rig = Rig(monkeypatch)
    on, off, _, err = place(rig, trials=5)
    assert (on, off) == (0, 5)
    assert err == [BLOCK] * 5


def test_a_line_held_past_its_fifo_and_the_lost_timer_still_lands(monkeypatch):
    """Held 1.5 s with eight blocks to write: the FIFO (four) fills and the writer
    waits on the hold, longer than ``lost_after_s``, and is not called lost."""
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        s = 7 * BLOCK + 123
        head = bed.lane.frames_played + int(1.5 * RATE)
        f = -(-(head + s) // BEAT) * BEAT
        t0 = time.monotonic()
        lane = say_held(rig.mix, clip(s), f - s)
        assert time.monotonic() - t0 > output.MixLane.lost_after_s
        assert lane.frames_played == lane.frames_queued and lane.underruns == 0
        time.sleep(0.1)
    finally:
        bed.end()
    assert landed(rig.written) == (1, 0)


def test_a_passed_frame_is_refused_and_says_the_first_open_one(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.2)
        with pytest.raises(output.LateStart) as e:
            rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played - 1)
        assert e.value.head is not None and e.value.frame < e.value.head
        # a frame inside the block the thread is taking now is passed too
        with pytest.raises(output.LateStart):
            rig.mix.speech_lane(RATE, start_frame=rig.mix._head - 1)
        assert rig.mix.speech is None and rig.mix.takes_speech()   # the music plays on
        lane = rig.mix.speech_lane(RATE, start_frame=e.value.head + 4 * BLOCK)
        assert lane is not None and lane.held                      # the next slot is open
        lane.abort()
    finally:
        bed.end()


def test_a_line_with_nothing_written_by_its_frame_is_refused_not_played_late(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + 2 * BLOCK)
        time.sleep(0.3)                                 # its frame passes with nothing written
        with pytest.raises(output.LateStart, match="nothing was written"):
            lane.write(clip(100))
        assert rig.mix.speech is None and rig.mix.takes_speech()
        time.sleep(0.1)
    finally:
        bed.end()
    assert landed(rig.written)[1] == 0 and not np.isclose(rig.written, CLICK + STRESS).any()


def test_a_line_held_for_music_that_ends_first_is_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    time.sleep(0.1)
    lane = rig.mix.speech_lane(RATE, start_frame=bed.lane.frames_played + RATE)
    bed.end()                                           # the song stops before the frame
    with pytest.raises(output.LateStart, match="music it was held for ended"):
        lane.write(clip(100))
        lane.drain()
    assert rig.mix.wait_closed(2.0)


def test_a_held_line_is_refused_on_a_call(monkeypatch):
    rig = Rig(monkeypatch, name="call:1")
    rig.mix.bed_lane()
    with pytest.raises(ValueError, match="not supported on a call"):
        rig.mix.speech_lane(RATE, start_frame=10 * BLOCK)
    assert rig.mix.speech is None
    rig.mix.bed.abort()


def test_a_line_with_no_start_frame_is_unchanged(monkeypatch):
    rig = Rig(monkeypatch)
    bed = Bed(rig.mix)
    try:
        time.sleep(0.1)
        lane = rig.mix.speech_lane(RATE)
        assert not lane.held and lane.start_frame is None
        lane.write(np.full(BLOCK, 0.1, dtype=np.float32))
        lane.drain()
        assert lane.frames_played == BLOCK
    finally:
        bed.end()
