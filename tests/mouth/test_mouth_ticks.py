"""mouth play --ticks: a tick on each beat of the song's map, over the music as it plays.

The user, by voice: "can mouth play with ticks on the beat? That way we
check if the beat seems right." The unit cases pin where :class:`mouth.beats.Ticks` puts
each tick; the rig cases (test_mouth_flow's: a WAV with a click on each downbeat, on a
recording output) read the ticks back out of the mix itself.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

import mouth
from mouth import __main__ as cli
from mouth import beats

from test_mouth_bed import env, kind, run, started, wait_for  # noqa: F401 - fixture
from test_mouth_flow import DEV, GRID, SR, rig, song  # noqa: F401 - fixture

N = int(beats.TICK_S * SR)
BEAT, ONE = beats.tick_wave(beats.TICK_HZ, SR), beats.tick_wave(beats.ONE_HZ, SR)


def beat_frames(n: int, grid: dict = GRID, start: float = 0.0, ones: bool = False) -> list:
    """``(frame, is_one)`` for each beat whose tick starts in a bed of ``n`` frames from ``start``."""
    out, k = [], -100
    while True:
        t = grid["bar1_s"] + k * grid["beat_s"]
        f = int(round((t - start) * SR))
        if f >= n:
            return out
        one = k % grid["beats_per_bar"] == 0
        if t >= 0 and f >= 0 and (one or not ones):
            out.append((f, one))
        k += 1


def ticked_at(y: np.ndarray, frames: list) -> bool:
    """Each tick's samples, from its second frame on, sit in ``y`` where they should."""
    return all(np.allclose(y[f + 1:f + N], (ONE if one else BEAT)[1:N][:len(y) - f - 1], atol=2e-4)
               for f, one in frames)


# -- where the ticks go ---------------------------------------------------------------

def test_every_beat_ticks_and_the_one_ticks_higher():
    t = beats.Ticks(GRID, 0.0, SR)
    y = t.over(np.zeros(SR * 2, np.float32), 0)
    want = beat_frames(len(y))
    assert want[0] == (int(round(GRID["bar1_s"] % GRID["beat_s"] * SR)), False)   # before bar 1 too
    assert ticked_at(y, want)
    assert sum(1 for _, one in want if one) == 5 and t.count == len(want) == 20
    hot = np.abs(y) > 1e-6
    assert hot.sum() <= len(want) * N   # nothing between the ticks


def test_ones_tick_the_downbeats_only():
    t = beats.Ticks(GRID, 0.0, SR, mode="ones")
    y = t.over(np.zeros(SR * 2, np.float32), 0)
    want = beat_frames(len(y), ones=True)
    assert ticked_at(y, want) and t.count == len(want) == 5
    assert (np.abs(y) > 1e-6).sum() <= len(want) * N


def test_ticks_cut_into_blocks_are_the_ticks_whole():
    whole = beats.Ticks(GRID, 0.0, SR).over(np.zeros(SR * 2, np.float32), 0)
    t = beats.Ticks(GRID, 0.0, SR)
    parts, f = [], 0
    for n in (7, 480, 333, 2400, 1, 997, 50000):   # ticks cross every kind of edge
        parts.append(t.over(np.zeros(min(n, SR * 2 - f), np.float32), f))
        f += len(parts[-1])
    assert np.array_equal(np.concatenate(parts), whole) and t.count == 20


def test_a_bed_begun_mid_song_ticks_on_the_song_s_beats():
    start = 0.05
    t = beats.Ticks(GRID, start, SR)
    y = t.over(np.zeros(SR, np.float32), 0)
    want = beat_frames(len(y), start=start)
    assert want[0] == (int(round((GRID["bar1_s"] - start) * SR)), True)   # bar 1's one, 87 ms in
    assert ticked_at(y, want) and t.first_s == GRID["bar1_s"]
    # the beat before it began 13 ms before the bed: its tail is heard, and it is not counted
    late = int(round((start - (GRID["bar1_s"] - GRID["beat_s"])) * SR))
    assert np.allclose(y[:N - late], BEAT[late:], atol=1e-6) and t.count == len(want)


def test_no_tick_before_the_song_begins_and_music_keeps_its_samples():
    # the beat before bar 1 falls at -10 ms: its tick would ring 20 ms into the song
    grid = {**GRID, "bar1_s": 0.09}
    x = np.full(SR // 2, 0.25, np.float32)
    y = beats.Ticks(grid, 0.0, SR).over(x, 0)
    assert np.array_equal(x, np.full(SR // 2, 0.25, np.float32))   # the music's own block untouched
    one = int(0.09 * SR)
    assert np.array_equal(y[:one], x[:one])                        # nothing before bar 1's one
    assert np.allclose(y[one + 1:one + N], 0.25 + ONE[1:N], atol=1e-6)
    assert np.all(np.abs(y) <= 1.0)


def test_a_block_with_no_tick_comes_back_as_it_was():
    x = np.zeros(10, np.float32)
    assert beats.Ticks(GRID, 0.0, SR).over(x, int(0.2 * SR)) is x


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError, match="beats, ones"):
        beats.Ticks(GRID, 0.0, SR, mode="claps")


# -- over a bed, read out of the mix ------------------------------------------------------

def play_ticked(rig, seconds=3.0, name="song.wav", **kw):
    path = song(rig.env, seconds, name)
    rig.maps[name] = GRID
    f = mouth.play(str(path), spawn=False, d=rig.env.d, device=DEV, **kw)
    th = run(rig.env, idle=0.5)
    assert wait_for(lambda: started(rig.env, f["utt"]))
    assert wait_for(lambda: f["utt"] in rig.said(), 10.0), "the bed never ended"
    w = rig.end(SimpleNamespace(th=th))
    return f["utt"], w, int(seconds * SR)


def test_a_ticked_bed_ticks_each_beat_in_the_mix_the_one_higher(rig):
    utt, w, n = play_ticked(rig, ticks="beats")
    want = beat_frames(n)
    assert ticked_at(w, want)
    assert rig.said()[utt]["ticks"] == {"mode": "beats", "count": len(want),
                                        "first_s": round(GRID["bar1_s"] - GRID["beat_s"], 4)}


def test_a_bed_from_a_start_ticks_where_the_song_s_beats_fall(rig):
    utt, w, n = play_ticked(rig, ticks="ones", start=0.25)
    want = beat_frames(n - int(0.25 * SR), start=0.25, ones=True)
    assert want and ticked_at(w, want)
    assert rig.said()[utt]["ticks"]["count"] == len(want)


def test_a_bed_with_no_ticks_asked_has_none_and_no_record(rig):
    utt, w, n = play_ticked(rig)
    assert not ticked_at(w, beat_frames(n)[:1]) and "ticks" not in rig.said()[utt]


def test_ticks_on_a_song_with_no_map_are_refused_before_anything_is_queued(rig):
    path = song(rig.env, 1.0, "bare.wav")
    with pytest.raises(ValueError, match="mouth beats"):
        mouth.play(str(path), spawn=False, d=rig.env.d, device=DEV, ticks="beats")
    assert not kind(rig.env, "saying")


# -- the flags --------------------------------------------------------------------------

@pytest.mark.parametrize("flags,mode", [(["--ticks"], "beats"), (["--ticks-ones"], "ones"), ([], None)])
def test_the_flags_reach_play(monkeypatch, tmp_path, flags, mode):
    got = {}
    monkeypatch.setattr(cli, "_can_play", lambda device: True)
    monkeypatch.setattr(cli, "play", lambda source, **kw: got.update(kw) or {"utt": "u1"})
    f = tmp_path / "s.wav"
    f.write_bytes(b"")
    assert cli.main(["play", str(f), *flags]) == 0
    assert got["ticks"] == mode


def test_the_two_flags_are_one_choice(capsys, tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["play", str(tmp_path / "s.wav"), "--ticks", "--ticks-ones"])
