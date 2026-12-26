"""Flow: a spoken line's stress lands on a downbeat of the music its device plays.

The rig. The music is a WAV with one click (:data:`CLICK`) on each downbeat of a grid
that falls on no block edge, played as a bed on a recording output. The voice is a fake
Kokoro whose render is silence with ONE negative sample (:data:`STRESS`), its "stressed
vowel"; where it falls, and how long the render is, are the numbers in the line's text.
Only a line makes a negative sample, so where each stress landed is read from the mix
itself: sample ``k`` of the mix is frame ``k`` of the music (every click the mix shows
is on its downbeat's frame, which each check asserts).

``flow.locate`` is replaced by one that finds the negative sample in the render, so
these cases pin the placement, the hold and the record; the stamps and the onset picker
have their own files (test_mouth_kokoro_stamps.py, test_mouth_stress.py). The cases that
use the real ``locate`` run it against ``tests/fixtures/fake_stamps.py``: no model, no
network, and no real stamps child is ever started here.
"""

from __future__ import annotations

import email
import email.policy
import json
import os
import random
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import mouth
from mouth import bed, flow, kokoro_stamps, notice, output, player

from test_mouth_bed import env, kind, run, say, started, wait_for  # noqa: F401 - fixture

FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_stamps.py"
SR = 24000
BLOCK = int(SR * output.MIX_BLOCK_S)
BAR_S, BAR1_S = 0.4, 0.137          # a downbeat every 9600 frames, from frame 3288
GRID = {"version": 1, "beat_s": BAR_S / 4, "bar_s": BAR_S, "bar1_s": BAR1_S,
        "beats_per_bar": 4, "bpm": 600.0}
CLICK, STRESS = 0.2, -0.9
DEV = "dev-flow"
REAL_LOCATE = flow.locate


class FakeKokoro:
    """``"line S TAIL"`` renders S frames of silence, the stress, then TAIL frames."""

    name = "kokoro"
    sample_rate = SR
    seen: list = []

    def stream(self, text, voice, speed):
        FakeKokoro.seen.append(text)
        s, tail = (int(x) for x in text.split()[-2:])
        y = np.zeros(s + tail, dtype=np.float32)
        y[s] = STRESS
        for i in range(0, len(y), 2400):
            yield y[i:i + 2400]


def by_ear(y, sr, text, voice, speed, backend="kokoro") -> dict:
    """``flow.locate`` for the fake voice: the stress is the render's negative sample."""
    return {"onset_s": int(np.argmin(y)) / sr, "word": "line", "onset_from": "the rig"}


def downbeats(n: int, grid: dict = GRID, start: float = 0.0) -> list:
    """The music frames a downbeat falls on, in a bed of ``n`` frames begun at ``start``."""
    out, k = [], 0
    while True:
        f = int(round((grid["bar1_s"] + k * grid["bar_s"] - start) * SR))
        if f >= n:
            return out
        if f >= 0:
            out.append(f)
        k += 1


def song(e, seconds: float, name: str = "song.wav", grid: dict = GRID, dc: float = 0.0) -> Path:
    n = int(seconds * SR)
    x = np.full(n, dc, dtype=np.float64)
    if not dc:
        x[downbeats(n, grid)] = CLICK
    path = e.tmp / name
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype("<i2").tobytes())
    return path


@pytest.fixture
def rig(env, monkeypatch):  # noqa: F811
    maps: dict = {}
    FakeKokoro.seen = []
    monkeypatch.setenv(kokoro_stamps.ENV, f"{sys.executable} {FAKE} ok")
    monkeypatch.setattr(flow, "_STAMPS", None)
    monkeypatch.setattr(flow, "locate", by_ear)
    monkeypatch.setattr(flow._beats, "read", lambda path, d=None: maps.get(Path(path).name))
    monkeypatch.setattr(player._backends, "resolve", lambda backend, voice: (FakeKokoro(), voice))
    env.settings.write_text(json.dumps({"music_duck": False}))   # the clicks keep their level

    def music(seconds=12.0, name="song.wav", grid=GRID, mapped=True, **kw):
        path = song(env, seconds, name, grid, **kw)
        if mapped:
            maps[name] = grid
        f = mouth.play(str(path), spawn=False, d=env.d, device=DEV)
        th = run(env, idle=0.5)
        assert wait_for(lambda: started(env, f["utt"]))
        if mapped and os.environ.get(kokoro_stamps.ENV, "").endswith(" ok"):
            # a line flows only once the stamps helper is ready (flow.can_flow)
            assert wait_for(lambda: flow.stamps().helper.ready is not None, 5.0)
        return SimpleNamespace(utt=f["utt"], th=th, frames=int(seconds * SR), grid=grid)

    def line(text, wait=True, **kw) -> str:
        u = say(env, text, device=DEV, **kw)["utt"]
        if wait:
            assert wait_for(lambda: u in kind(env, "said"), 8.0), f"{text!r} was never said"
        return u

    def end(m) -> np.ndarray:
        """Stop the music; the mix, whole."""
        mouth.stop(d=env.d)
        m.th.join(10)
        assert not m.th.is_alive()
        return np.concatenate([np.asarray(b) for b in env.outs[DEV][0].blocks])

    yield SimpleNamespace(env=env, maps=maps, music=music, line=line, end=end,
                          said=lambda: kind(env, "said"))
    if flow._STAMPS is not None:
        flow._STAMPS.helper.close()


def stresses(w: np.ndarray) -> list:
    """The mix frames a line's stress landed on."""
    return [int(i) for i in np.nonzero(w < -0.05)[0]]


def off_the_beat(w: np.ndarray, m) -> list:
    """Each stress's distance from the nearest downbeat, in samples (0: on it)."""
    beats = np.array(downbeats(m.frames, m.grid))
    shown = [int(i) for i in np.nonzero(w > 0.01)[0]]
    assert shown and set(shown) <= set(beats.tolist()), "the mix's clicks left the music's frames"
    return [int(k - beats[np.argmin(np.abs(beats - k))]) for k in stresses(w)]


# -- the decision ------------------------------------------------------------------------

def test_the_slot_is_the_first_downbeat_whose_pickup_is_still_open():
    m = flow.Music(None, None, "song", GRID, 0.0, SR)
    assert flow.slot(m, 1000, 500) == (3288 - 500, 1, BAR1_S)
    assert flow.slot(m, 2788, 500)[:2] == (2788, 1)           # its first sound is exactly open
    f, bar, t = flow.slot(m, 2789, 500)                       # one frame late: the next bar
    assert (f, bar) == (3288 + 9600 - 500, 2) and t == pytest.approx(BAR1_S + BAR_S)


def test_a_bed_begun_mid_song_counts_its_frames_from_its_start():
    m = flow.Music(None, None, "song", GRID, 31.54, SR)       # --start 31.54
    f, bar, t = flow.slot(m, 0, 0)
    assert t >= 31.54 and f == int(round((t - 31.54) * SR)) and 0 <= f < BAR_S * SR
    assert bar == round((t - BAR1_S) / BAR_S) + 1


# -- the placement, read from the mix ------------------------------------------------------

def six_lines(rig, seed: int = 11):
    m = rig.music()
    rnd = random.Random(seed)
    utts = []
    for _ in range(6):
        time.sleep(rnd.uniform(0.0, 0.3))                      # a line arrives at any moment
        utts.append(rig.line(f"line {rnd.randrange(0, 3 * BLOCK)} 600"))
    w = rig.end(m)
    return m, w, [rig.said()[u] for u in utts]


def test_six_lines_land_their_stress_on_a_downbeat_to_the_sample(rig):
    m, w, said = six_lines(rig)
    flows = [r["flow"] for r in said]
    assert [f["hold"] for f in flows] == ["bar"] * 6, flows
    assert off_the_beat(w, m) == [0] * 6
    assert stresses(w) == [f["stress_frame"] for f in flows]   # the record names the mix's frame
    bars = [f["bar"] for f in flows]
    assert bars == sorted(set(bars)), f"two lines on one bar, or out of order: {bars}"
    for f in flows:
        assert f["downbeat_s"] == pytest.approx(BAR1_S + (f["bar"] - 1) * BAR_S, abs=1e-4)
        assert f["stress_frame"] == int(round(f["downbeat_s"] * SR))
    assert all(r["reason"] == "done" and not r["cut"] for r in said)


def test_a_line_whose_caller_asked_for_the_flow_notice_is_mailed_its_bar_and_song(
        rig, monkeypatch):
    """The per-line flow notice over real music (tests/mouth/test_mouth_flow_notice.py has
    the rest): the record names the song, and the notice carries the record."""
    monkeypatch.setenv("MOUTH_FLOW_NOTICE", "1")
    box = Path(os.environ["MOUTH_FAKE_MAIL_ROOT"]) / "s-bed"
    for sub in ("new", "cur", "tmp"):
        (box / sub).mkdir(parents=True, exist_ok=True)
    m = rig.music()
    u = rig.line("line 700 600")
    rig.end(m)
    assert notice.drain(60.0)
    f = rig.said()[u]["flow"]
    assert f["hold"] == flow.HOLD and f["song"] == "song.wav", f
    mail = [email.message_from_bytes(p.read_bytes(), policy=email.policy.default)
            for p in sorted((box / "new").iterdir())]
    [got] = [x for x in mail if x["Mouth-Notice"] == "flow"]   # the stopped music's is a drop
    assert got["Subject"].startswith(f"bar {f['bar']}, held "), got["Subject"]
    assert got["Mouth-Notice"] == "flow" and got["Mouth-Utt"] == u
    assert f"flow:   {json.dumps(f)}" in got.get_content()


def test_the_placement_check_fails_a_stress_found_one_block_out(rig, monkeypatch):
    """The planted fault: the stress is said to be a block later than it is, so every
    line starts a block early. The check above must see it."""
    def a_block_out(y, sr, text, voice, speed, backend="kokoro"):
        return {**by_ear(y, sr, text, voice, speed), "onset_s": (int(np.argmin(y)) + BLOCK) / sr}
    monkeypatch.setattr(flow, "locate", a_block_out)
    m, w, _said = six_lines(rig)
    assert off_the_beat(w, m) == [-BLOCK] * 6


def test_a_line_said_over_another_waits_its_turn_and_takes_a_later_downbeat(rig):
    m = rig.music()
    a = rig.line("line 2000 12000", wait=False)                # 0.58 s of it
    b = rig.line("line 500 600", wait=False)                   # said while the first is held
    assert wait_for(lambda: {a, b} <= set(rig.said()), 8.0)
    w = rig.end(m)
    fa, fb = rig.said()[a]["flow"], rig.said()[b]["flow"]
    assert off_the_beat(w, m) == [0, 0]
    assert fb["start_frame"] >= fa["start_frame"] + 2000 + 12000, "the second began inside the first"
    assert fb["bar"] > fa["bar"]


# -- spoken at once, and the record says why ---------------------------------------------------

@pytest.mark.parametrize("how", [{"hold": "none"}, {"priority": "now"}])
def test_a_line_that_asks_to_speak_at_once_is_not_held(rig, how):
    m = rig.music(grid={**GRID, "bar_s": 4.0, "bar1_s": 3.9})  # the next downbeat is far off
    t0 = time.time()
    u = rig.line("line 700 600", **how)
    took = time.time() - t0
    w = rig.end(m)
    r = rig.said()[u]
    assert r["flow"]["hold"] == "none" and "at once" in r["flow"]["why"], r["flow"]
    assert r["reason"] == "done" and len(stresses(w)) == 1
    assert took < 2.0, f"it waited {took:.2f} s: it was held for the downbeat"


def test_music_with_no_beat_map_is_spoken_over_as_today(rig):
    m = rig.music(mapped=False)
    u = rig.line("line 700 600")
    w = rig.end(m)
    r = rig.said()[u]
    assert r["flow"] == {"hold": "none", "why": "no beat map for this music (mouth beats FILE)"}
    assert r["reason"] == "done" and len(stresses(w)) == 1


def test_a_line_with_no_music_carries_no_flow_record(rig):
    u = say(rig.env, "line 700 600", device=DEV)["utt"]
    run(rig.env).join(8)
    r = rig.said()[u]
    assert r["reason"] == "done" and "flow" not in r


def test_a_frame_refused_every_time_is_spoken_at_once_never_late_on_the_beat(rig, monkeypatch):
    monkeypatch.setattr(flow, "MARGIN_S", -1.0)                # every ask is for a passed frame
    m = rig.music()
    u = rig.line("line 700 600")
    w = rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == "none" and "refused" in f["why"], f
    assert len(f["moved"]) == flow.TRIES and all("has passed" in x["why"] for x in f["moved"])
    assert rig.said()[u]["reason"] == "done" and len(stresses(w)) == 1   # heard once


class SlowKokoro(FakeKokoro):
    """FakeKokoro at twice real time: each 0.1 s block takes 0.05 s to render."""

    def stream(self, text, voice, speed):
        for block in super().stream(text, voice, speed):
            time.sleep(0.05)
            yield block


def test_a_line_that_cannot_flow_streams_and_never_waits_for_its_whole_render(rig, monkeypatch):
    # flow's parts are not installed: the line over a mapped song is spoken as it always
    # was, its first block heard while the rest still renders (a harm probe:
    # 2.15 s to first sound against 0.07 s, when the check came after the render)
    monkeypatch.setattr(flow, "locate", REAL_LOCATE)
    monkeypatch.delenv(kokoro_stamps.ENV)
    monkeypatch.setattr(flow._stamps, "missing", lambda: ["misaki"])
    monkeypatch.setattr(player._backends, "resolve", lambda backend, voice: (SlowKokoro(), voice))
    m = rig.music()
    t0 = time.time()
    u = rig.line("line 700 95000", wait=False)              # 4.0 s of audio, 2.0 s to render
    assert wait_for(lambda: started(rig.env, u), 8.0)
    first = time.time() - t0
    assert wait_for(lambda: u in rig.said(), 10.0)
    rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == "none" and f["why"].startswith("no stamps: flow needs misaki"), f
    assert first < 1.0, f"its first sound waited {first:.2f} s: the whole render came first"


def test_the_stamps_helper_that_cannot_load_leaves_the_line_spoken_at_once(rig, monkeypatch):
    monkeypatch.setattr(flow, "locate", REAL_LOCATE)
    monkeypatch.setenv(kokoro_stamps.ENV, f"{sys.executable} {FAKE} not-ready")
    m = rig.music()
    assert wait_for(lambda: flow.stamps().error is not None, 5.0)   # the bed's own warm-up failed
    u = rig.line("line 700 600")
    w = rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == "none" and f["why"].startswith("no stamps") and "no model here" in f["why"]
    assert len(stresses(w)) == 1


def test_a_line_never_waits_on_a_stamps_helper_that_is_still_loading(rig, monkeypatch):
    monkeypatch.setattr(flow, "locate", REAL_LOCATE)
    monkeypatch.setenv(kokoro_stamps.ENV, f"{sys.executable} {FAKE} silent")
    m = rig.music()
    t0 = time.time()
    u = rig.line("line 700 600")
    took = time.time() - t0
    rig.end(m)
    assert rig.said()[u]["flow"] == {"hold": "none", "why": "the stamps helper is still loading"}
    assert took < 2.0


@pytest.mark.parametrize("text, why", [
    ("line 700 600", "the stamps have 0 words, the line 3, and their letters differ"),
    ("line 2400 2400", "the stamps' durations total 0.0750 s, the render is 0.2000 s"),
])
def test_stamps_that_do_not_fit_the_render_leave_the_line_spoken_at_once(rig, monkeypatch, text, why):
    """The fake child's stamps carry no words and total 75 ms. A 54 ms render is within a
    frame of that, so the word check refuses it; a 200 ms one fails the total first."""
    monkeypatch.setattr(flow, "locate", REAL_LOCATE)
    m = rig.music()
    assert wait_for(lambda: flow.stamps().helper.ready is not None, 5.0)
    u = rig.line(text)
    w = rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == "none" and f["why"] == f"the stamps do not fit the render: {why}", f
    assert len(stresses(w)) == 1


def test_stamps_a_frame_off_the_render_are_counted_in_the_flow_record(rig, monkeypatch):
    def a_frame_off(y, sr, text, voice, speed, backend="kokoro"):
        return {**by_ear(y, sr, text, voice, speed), "stamps_off_ms": 25}
    monkeypatch.setattr(flow, "locate", a_frame_off)
    m = rig.music()
    u = rig.line("line 700 600")
    rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == flow.HOLD and f["stamps_off_ms"] == 25, f


def test_stamps_on_the_render_add_nothing_to_the_flow_record(rig):
    m = rig.music()
    u = rig.line("line 700 600")
    rig.end(m)
    assert "stamps_off_ms" not in rig.said()[u]["flow"]


def test_a_line_with_no_music_loses_its_cue_stars_too(rig):
    """Music or none, a cue's stars never reach the voice (the user: "the music stops, so no
    asterisks, please"); the log keeps the writer's text."""
    u = say(rig.env, "and the *line* 700 600", device=DEV)["utt"]
    run(rig.env).join(8)
    assert FakeKokoro.seen == ["and the line 700 600"]
    assert rig.said()[u]["text_played_est"] == "and the *line* 700 600"
    assert "flow" not in rig.said()[u] or rig.said()[u]["flow"] is None


def test_stars_that_hug_no_word_stay_with_no_music(rig):
    say(rig.env, "2 * 3 * 4 700 600", device=DEV)
    run(rig.env).join(8)
    assert FakeKokoro.seen == ["2 * 3 * 4 700 600"]


def test_a_cued_line_that_flows_is_rendered_without_its_stars_and_lands(rig):
    m = rig.music()
    u = rig.line("and the *line* 700 600")
    w = rig.end(m)
    # rendered once, stars stripped from the start: no second render for flowing
    assert FakeKokoro.seen == ["and the line 700 600"], FakeKokoro.seen
    assert rig.said()[u]["flow"]["hold"] == "bar"
    assert off_the_beat(w, m) == [0]
    assert rig.said()[u]["text_played_est"] == "and the *line* 700 600"   # the log keeps the writer's


def test_stars_that_hug_no_word_stay_even_in_flow_and_cost_no_second_render(rig):
    m = rig.music()
    u = rig.line("2 * 3 * 4 700 600")
    w = rig.end(m)
    assert FakeKokoro.seen == ["2 * 3 * 4 700 600"]
    assert rig.said()[u]["flow"]["hold"] == "bar"
    assert off_the_beat(w, m) == [0]


def test_stars_in_code_reach_the_voice_as_written(rig):
    # a cue hugs its word; "rm *.pyc and *.log" is no cue, so nothing is stripped (the old
    # pattern sent "rm .pyc and .log" to the voice)
    u = say(rig.env, "rm *.pyc and *.log 700 600", device=DEV)["utt"]
    run(rig.env).join(8)
    assert FakeKokoro.seen == ["rm *.pyc and *.log 700 600"]
    assert rig.said()[u]["reason"] == "done"


# -- the hold: stops, and the duck ----------------------------------------------------------------

FAR = {**GRID, "bar_s": 2.0, "bar1_s": 1.9}                    # one downbeat, 1.9 s in


def test_a_stop_while_a_line_is_held_cuts_it_unheard_and_the_next_line_plays(rig):
    m = rig.music(grid=FAR)
    a = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: any(mx.speech is not None and mx.speech.held
                                for mx in list(bed._MIX.values())), 3.0), "the line was never held"
    mouth.retract(a, d=rig.env.d)
    assert wait_for(lambda: a in rig.said(), 3.0)
    b = rig.line("line 300 600", hold="none")
    w = rig.end(m)
    ra = rig.said()[a]
    assert ra["cut"] and ra["played_s"] == 0, ra
    assert a not in kind(rig.env, "saying"), "a line cut while held was logged as begun"
    assert rig.said()[b]["reason"] == "done" and len(stresses(w)) == 1   # only the second was heard


def dips_before(w: np.ndarray, frame: int) -> bool:
    """The music (a steady level) is lower anywhere before ``frame`` than at its start."""
    head = w[BLOCK:frame]
    return bool(head.min() < 0.98 * w[BLOCK])


def held_over_a_level(rig):
    rig.env.settings.write_text(json.dumps({"music_duck": True, "music_duck_restore_s": 0.3}))
    m = rig.music(seconds=6.0, grid=FAR, dc=0.1)
    u = rig.line("line 700 12000")
    w = rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == "bar" and f["bar"] == 1, f
    after = w[f["start_frame"]:f["start_frame"] + 12000]
    assert after[after > 0].min() < 0.9 * w[BLOCK], "the music never dipped under the line"
    return w, f


def test_a_held_line_does_not_duck_the_music_before_its_frame(rig):
    w, f = held_over_a_level(rig)
    assert f["start_frame"] > SR, "the rig: the line was not held long enough to tell"
    assert not dips_before(w, f["start_frame"])


def test_the_early_duck_check_fails_a_dip_that_starts_with_the_hold(rig, monkeypatch):
    """The planted fault: the hold itself counts as a line being said."""
    monkeypatch.setattr(bed.Beds, "line_held", lambda self: self.line_started())
    w, f = held_over_a_level(rig)
    assert dips_before(w, f["start_frame"])


# -- a clone voice: lined up against Kokoro, its words heard ------------------------------------

class FakeClone(FakeKokoro):
    """The fake voice as a clone: no stamps of its own. The fake helper's line-up answers
    with the render's negative sample (tests/fixtures/fake_stamps.py)."""

    name = "clone"


@pytest.fixture
def clone(rig, monkeypatch):
    """The real ``locate`` for a clone, against the fake helper; the words check hears
    what ``rig.heard`` says (default: the line itself); the onset picker keeps the
    line-up's estimate, so where the stress lands is the line-up's answer."""
    monkeypatch.setattr(flow, "locate", REAL_LOCATE)
    monkeypatch.setattr(player._backends, "resolve", lambda backend, voice: (FakeClone(), voice))
    monkeypatch.setattr(flow._stress, "refine", lambda y, sr, est: (est, "the rig"))
    rig.heard = None

    def heard(y, sr):
        if isinstance(rig.heard, Exception):
            raise rig.heard
        return rig.heard if rig.heard is not None else rig.last
    monkeypatch.setattr(flow, "heard", heard)
    say_line = rig.line

    def line(text, **kw):
        rig.last = flow.voice_text(text)
        return say_line(text, **kw)
    rig.line = line
    return rig


def test_a_clone_line_flows_its_stress_onto_a_downbeat_and_its_record_says_how(clone):
    m = clone.music()
    assert wait_for(lambda: flow.stamps().helper.ready is not None, 5.0)
    u = clone.line("line 7200 600")       # 0.3 s: the record keeps the onset to the ms
    w = clone.end(m)
    f = clone.said()[u]["flow"]
    assert f["hold"] == "bar", f
    assert off_the_beat(w, m) == [0]
    assert stresses(w) == [f["stress_frame"]]
    c = f["clone"]
    assert (c["gap_ms"], c["spread_ms"], c["refs"], c["words"]) == (0.0, 0.0, 3, 1.0), c
    assert c["heard"] == "line 7200 600" and c["estimate_s"] == 0.3


def test_a_clone_line_whose_two_line_ups_disagree_is_spoken_at_once_saying_by_how_much(clone, monkeypatch):
    monkeypatch.setenv(kokoro_stamps.ENV, f"{sys.executable} {FAKE} disagree")
    m = clone.music()
    assert wait_for(lambda: flow.stamps().helper.ready is not None, 5.0)
    u = clone.line("line 7000 600")
    w = clone.end(m)
    f = clone.said()[u]["flow"]
    assert f["hold"] == "none" and "disagree by 338 ms (at most 40)" in f["why"], f
    assert f["clone"]["gap_ms"] == 337.5 and f["clone"]["words"] == 1.0
    assert len(stresses(w)) == 1


def test_a_clone_render_of_other_words_is_refused_though_its_line_ups_agree(clone):
    """The planted fault: the line-up follows rhythm, not sounds, so only the words
    check can refuse a render of the wrong sentence."""
    m = clone.music()
    assert wait_for(lambda: flow.stamps().helper.ready is not None, 5.0)
    clone.heard = "Tomorrow we ride to Timbuktu."
    u = clone.line("line 7000 600")
    w = clone.end(m)
    f = clone.said()[u]["flow"]
    assert f["hold"] == "none" and f["why"].startswith("the words heard are not the line's"), f
    assert f["clone"]["gap_ms"] == 0.0 and f["clone"]["words"] == 0.0
    assert f["clone"]["heard"] == "Tomorrow we ride to Timbuktu."
    assert len(stresses(w)) == 1


def test_a_clone_line_whose_words_cannot_be_checked_is_spoken_at_once(clone):
    m = clone.music()
    assert wait_for(lambda: flow.stamps().helper.ready is not None, 5.0)
    clone.heard = ConnectionError("no speech server")
    u = clone.line("line 7000 600")
    clone.end(m)
    f = clone.said()[u]["flow"]
    assert f["hold"] == "none" and f["why"].startswith("the words check could not run"), f
    assert "no speech server" in f["why"]


def test_a_clone_line_said_while_the_helper_loads_is_spoken_at_once_without_waiting(clone, monkeypatch):
    monkeypatch.setenv(kokoro_stamps.ENV, f"{sys.executable} {FAKE} silent")
    m = clone.music()
    t0 = time.time()
    u = clone.line("line 700 600")
    took = time.time() - t0
    clone.end(m)
    assert clone.said()[u]["flow"] == {"hold": "none", "why": "the stamps helper is still loading"}
    assert took < 2.0


def test_a_voice_neither_kokoro_nor_a_clone_is_spoken_at_once(rig, monkeypatch):
    class FakeApple(FakeKokoro):
        name = "apple"
    monkeypatch.setattr(player._backends, "resolve", lambda backend, voice: (FakeApple(), voice))
    m = rig.music()
    u = rig.line("line 700 600")
    w = rig.end(m)
    assert rig.said()[u]["flow"] == {"hold": "none", "why": "the apple backend cannot flow: "
                                     "only Kokoro and clone voices can"}
    assert len(stresses(w)) == 1


# -- the words check ----------------------------------------------------------------------------

def test_words_match_forgives_a_word_and_a_contraction_but_not_another_line():
    said = "The parcel can wait until morning."
    assert flow.words_match(said, "The parcel can wait until morning") == 1.0
    assert flow.words_match(said, "The parcel can wait till morning.") == pytest.approx(10 / 12)
    assert flow.words_match("It is a long way from here.", "It's a long way from here") >= flow.WORDS_MIN
    assert flow.words_match(said, "Good evening. The suite is green.") < flow.WORDS_MIN
    assert flow.words_match(said, "") == 0.0


def test_heard_sends_the_render_at_16k_to_the_ears_engine(monkeypatch):
    sent = {}

    class FakeSTT:
        def __init__(self, url, model=None, **kw):
            sent.update(url=url, model=model)

        def transcribe(self, audio):
            sent["audio"] = audio
            return "heard"

        def close(self):
            sent["closed"] = True
    import ears.listen.stt as stt
    monkeypatch.setattr(stt, "WhisperSTT", FakeSTT)
    monkeypatch.setenv("EARS_LISTEN_STT_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("EARS_LISTEN_STT_MODEL", "some-model")
    t = np.arange(SR) / SR
    assert flow.heard((0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32), SR) == "heard"
    a = sent["audio"]
    assert (sent["url"], sent["model"], sent["closed"]) == ("http://127.0.0.1:9/v1", "some-model", True)
    assert a.dtype == np.int16 and len(a) == 16000
    spec = np.abs(np.fft.rfft(a.astype(np.float64)))
    assert int(np.argmax(spec)) == 1000                          # 1 Hz bins: still 1 kHz
    assert abs(int(a.max()) - 16384) < 200                       # and still half scale
