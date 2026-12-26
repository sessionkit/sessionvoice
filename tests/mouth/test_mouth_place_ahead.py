"""The next line is placed on its bar while the line before it plays (flow bars, step 4,
the player).

While a flow line plays, its lane sealed, the next line (rendered, its stress found
ahead) is placed on the first bar after the playing line's last frame, on the same
mixer, whole (``Mixer.speech_lane(after=)``). At its turn the player adopts that lane.
So lines that fit a bar land on consecutive bars.

The rig is test_mouth_flow.py's: a mapped song of clicks on a recording output, a fake
Kokoro whose render carries its stress as one negative sample. A bar is 9600 frames
(0.4 s); "line 500 6000" is 6500 frames with its stress 500 in, so it fits a bar.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime

import numpy as np
import pytest

import mouth
from ears import heard
from mouth import bed as _bed, flow, hold, output, player

from test_mouth_bed import env, rows, wait_for  # noqa: F401 - fixture
from test_mouth_flow import BLOCK, SR, off_the_beat, rig, stresses  # noqa: F401 - fixture
from test_mouth_flow_ahead import by_ear, calls  # noqa: F401 - fixture

ONE_BAR = "line 500 6000"


def _lines(rig, n: int, text=lambda i: f"line {500 + 10 * i} 6000") -> list:
    return [rig.line(text(i), wait=False) for i in range(n)]


def _flows(rig, utts) -> list:
    return [rig.said()[u]["flow"] for u in utts]


def test_six_one_bar_lines_land_on_six_consecutive_bars(rig, calls):
    """The proof: six lines queued together over a mapped song. The first is placed at its
    turn; each of the others while the one before plays, on the next bar."""
    m = rig.music()
    utts = _lines(rig, 6)
    assert wait_for(lambda: set(utts) <= set(rig.said()), 20.0)
    w = rig.end(m)
    flows = _flows(rig, utts)
    bars = [f["bar"] for f in flows]
    assert all(f["hold"] == flow.HOLD for f in flows), flows
    assert bars == list(range(bars[0], bars[0] + 6)), bars
    assert [f.get("placed") for f in flows[1:]] == ["ahead"] * 5, flows
    assert "placed" not in flows[0]
    assert [f.get("song") for f in flows] == ["song.wav"] * 6, flows   # ahead names it too
    assert off_the_beat(w, m) == [0] * 6
    assert stresses(w) == [f["stress_frame"] for f in flows]


def test_three_in_a_row_place_one_at_a_time(rig, calls, monkeypatch):
    """B is placed during A, C during B: the mixer takes one next line at a time."""
    placed_during: list = []
    real = player._place_after

    def spy(item, synth, after, music, d, **k):
        pl = real(item, synth, after, music, d, **k)
        if pl is not None:
            placed_during.append((item["text"], music.mix.speech is after))
        return pl
    monkeypatch.setattr(player, "_place_after", spy)
    m = rig.music()
    a, b, c = _lines(rig, 3)
    assert wait_for(lambda: {a, b, c} <= set(rig.said()), 15.0)
    rig.end(m)
    bars = [f["bar"] for f in _flows(rig, (a, b, c))]
    assert bars == [bars[0], bars[0] + 1, bars[0] + 2], bars
    assert [t for t, _ in placed_during] == ["line 510 6000", "line 520 6000"]
    assert all(during for _, during in placed_during)


def test_the_placed_lines_saying_row_carries_its_true_first_frame(rig, calls):
    """B may begin before the player turns to it: its saying row's time is its first
    frame, back-dated by what the mixer took, so it sits on its bar, not on the turn."""
    m = rig.music()
    a, b = _lines(rig, 2)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 15.0)
    rig.end(m)
    sayings = {r["utt"]: r for r in rows(rig.env) if r["kind"] == "saying"}
    fa, fb = _flows(rig, (a, b))
    assert fb.get("placed") == "ahead"
    ta = datetime.fromisoformat(sayings[a].get("first_frame_ts") or sayings[a]["ts"]).timestamp()
    tb = datetime.fromisoformat(sayings[b].get("first_frame_ts") or sayings[b]["ts"]).timestamp()
    frames = fb["start_frame"] - fa["start_frame"]
    assert tb - ta == pytest.approx(frames / SR, abs=0.08), (tb - ta, frames / SR)
    if "adopted_after_s" in fb:            # it began before its turn: the row says when
        assert "first_frame_ts" in sayings[b] and fb["adopted_after_s"] > 0


def test_a_flush_cuts_the_placed_line(rig, calls, monkeypatch):
    placed = threading.Event()
    real = player._place_after

    def spy(*a, **k):
        pl = real(*a, **k)
        if pl is not None:
            placed.set()
        return pl
    monkeypatch.setattr(player, "_place_after", spy)
    m = rig.music()
    a = rig.line("line 500 48000", wait=False)               # 2 s: B is placed during it
    b = rig.line(ONE_BAR, wait=False)
    assert placed.wait(8), "B was never placed"
    mouth.stop(d=rig.env.d)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    w = rig.end(m)
    assert rig.said()[b]["reason"] == "stop" and rig.said()[b]["played_s"] == 0.0
    assert len(stresses(w)) <= 1                               # B's stress never sounded


def test_an_amended_placed_line_is_cut_and_the_amend_placed_afresh(rig, calls, monkeypatch):
    placed: list = []
    real = player._place_after

    def spy(item, *a, **k):
        pl = real(item, *a, **k)
        if pl is not None:
            placed.append(item["text"])
        return pl
    monkeypatch.setattr(player, "_place_after", spy)
    m = rig.music()
    a = rig.line("line 500 48000", wait=False)
    b = rig.line(ONE_BAR, wait=False)
    assert wait_for(lambda: placed == [ONE_BAR], 8.0), placed
    mouth.amend(b, "line 900 6000", d=rig.env.d)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    w = rig.end(m)
    fb = rig.said()[b]["flow"]
    assert rig.said()[b]["text_played_est"] == "line 900 6000"
    assert fb["onset_s"] == pytest.approx(900 / SR, abs=1e-6)
    assert off_the_beat(w, m) == [0, 0]                         # the old B never sounded
    assert placed[-1] == "line 900 6000"


def _mic(kind: str, text: str, at: float = None) -> None:
    t = time.time() if at is None else at
    ts = datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")
    with open(heard.log_path(), "a") as f:
        f.write(json.dumps({"ts": ts, "audio_ts": ts, "seq": 1, "kind": kind, "text": text,
                            "source": "mic"}) + "\n")
    for c in hold._caches.values():
        c.update(t=0.0, v=None)


def test_the_user_talking_after_b_is_placed_cuts_its_lane_and_b_waits(rig, calls, monkeypatch):
    """The hold: B (a room line) is placed, then the user starts talking before its frame.
    Its lane is cut, it waits for the turn, and then plays (placed afresh or at its turn)."""
    placed = threading.Event()
    real = player._place_after

    def spy(*a, **k):
        pl = real(*a, **k)
        if pl is not None:
            placed.set()
        return pl
    monkeypatch.setattr(player, "_place_after", spy)
    m = rig.music()
    a = rig.line("line 500 48000", wait=False)                 # 2 s: the floor is free as it starts
    b = rig.line("line 700 6000", wait=False)                  # a room line: held while he talks
    assert placed.wait(8), "B was never placed"
    _mic("partial", "hang about")
    assert wait_for(lambda: a in rig.said(), 10.0)
    time.sleep(0.6)
    assert b not in rig.said(), "B played while the user was talking"
    _mic("turn", "hang about")
    assert wait_for(lambda: b in rig.said(), 10.0)
    w = rig.end(m)
    sayings = {r["utt"]: r for r in rows(rig.env) if r["kind"] == "saying"}
    said_a = datetime.fromisoformat(rig.said()[a]["ts"]).timestamp()
    assert datetime.fromisoformat(sayings[b]["ts"]).timestamp() > said_a + 0.5
    assert rig.said()[b]["flow"]["hold"] == flow.HOLD
    assert off_the_beat(w, m) == [0, 0]


def test_the_music_is_not_unducked_between_a_and_b(rig, calls, monkeypatch):
    """Between A and B there is no lines_done (the beds' "no line" cause letting go)."""
    events: list = []
    for name in ("lines_done", "line_held", "line_started"):
        real = getattr(_bed.Beds, name)

        def wrap(self, *a, _real=real, _name=name, **k):
            events.append(_name)
            return _real(self, *a, **k)
        monkeypatch.setattr(_bed.Beds, name, wrap)
    real_done = player._done

    def done(d, item, rec):
        events.append(("done", item.get("utt")))
        return real_done(d, item, rec)
    monkeypatch.setattr(player, "_done", done)
    m = rig.music()
    a, b = _lines(rig, 2)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 15.0)
    rig.end(m)
    assert _flows(rig, (a, b))[1].get("placed") == "ahead"
    i = events.index(("done", a))
    j = events.index("line_started", events.index("line_started") + 1)   # B's first frame
    between = events[min(i, j):max(i, j)]
    assert "lines_done" not in between, events


def test_the_user_speaking_in_bs_first_300_ms_cuts_b(rig, calls, monkeypatch):
    """B sounds before the player turns to it; its barge count starts at its true first
    frame, so words said in its first 300 ms count toward its cut."""
    monkeypatch.setattr(hold, "barge_device", lambda name, **_: True)
    m = rig.music()
    a = rig.line(ONE_BAR, wait=False)
    b = rig.line("line 500 48000", wait=False)                 # 2 s: long enough to be cut
    assert wait_for(lambda: any(r["kind"] == "saying" and r["utt"] == b for r in rows(rig.env)), 10.0)
    first = datetime.fromisoformat(next(r for r in rows(rig.env)
                                        if r["kind"] == "saying" and r["utt"] == b)["ts"]).timestamp()
    _mic("partial", "hang on a second", at=first + 0.2)        # said in B's first 300 ms
    assert wait_for(lambda: b in rig.said(), 10.0)
    rig.end(m)
    r = rig.said()[b]
    assert r["flow"].get("placed") == "ahead", r["flow"]
    assert r["cut"] is True and r["reason"] == "barge-in", r


def test_a_placed_line_whose_song_ends_before_its_frame_is_still_spoken(rig, calls, monkeypatch):
    """Flow never loses a line (Wren): B is placed after A, and at B's turn, before B's
    frame, the song ends. B's lane is cut and B is spoken whole on its own output, its
    record saying it was placed and why it moved. Was: said "device-lost", never spoken."""
    from test_mouth_flow import GRID
    slow = {**GRID, "beat_s": 0.4, "bar_s": 1.6}               # long bars: B's frame is well after A
    real_fits = player.Placed.fits
    seen: list = []

    def fits(self, item):
        ok = real_fits(self, item)
        if ok and not seen and threading.current_thread().name != "prefetch":
            # adopted at its turn (not the prefetch pass's check): now, before its frame,
            seen.append(item["utt"])                           # the song ends
            mouth.retract(song_utt[0], d=rig.env.d)
            assert wait_for(lambda: self.lane.late is not None or self.lane.closed, 5.0)
        return ok
    monkeypatch.setattr(player.Placed, "fits", fits)
    levelled: list = []
    real_level = player._level.for_line

    def for_line(item, *a, **k):
        levelled.append(item.get("utt"))
        return real_level(item, *a, **k)
    monkeypatch.setattr(player._level, "for_line", for_line)
    song_utt: list = []
    m = rig.music(grid=slow)
    song_utt.append(m.utt)
    a = rig.line("line 500 600", wait=False)
    b = rig.line(ONE_BAR, wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 15.0)
    m.th.join(10)
    r = rig.said()[b]
    assert seen == [b], "B was never adopted"
    assert r["reason"] == "done" and not r["cut"], r
    assert r["played_s"] == pytest.approx(6500 / SR, abs=0.02), r
    assert r["flow"]["placed"] == "ahead" and "ended" in r["flow"]["unplaced"], r["flow"]
    assert r["flow"]["hold"] == "none"
    assert levelled.count(b) == 2       # placed, then a fresh leveller for the line that fell back


def test_a_frame_that_came_first_is_the_next_bar(rig, calls, monkeypatch):
    """Part 1's one new branch (Wren): write_whole refused because the lane's frame came
    first ("has begun") is late: the lane is cut, moved names its bar, and the slot is
    asked again (live that is the next bar, since the frame has passed; here the refusal
    is forced, so the same bar is still open)."""
    real = output.MixLane.write_whole
    hits = []

    def once(self, blocks):
        if not hits:
            hits.append(self.start_frame)
            raise RuntimeError(f"{self.name!r}: this lane has begun: it can no longer be handed whole")
        return real(self, blocks)
    monkeypatch.setattr(output.MixLane, "write_whole", once)
    m = rig.music()
    u = rig.line(ONE_BAR)
    w = rig.end(m)
    f = rig.said()[u]["flow"]
    assert f["hold"] == flow.HOLD and f["moved"] and "has begun" in f["moved"][0]["why"], f
    assert f["moved"][0]["from_bar"] <= f["bar"]               # the slot asked again (here, the same)
    assert off_the_beat(w, m) == [0]


def _spy_placed(monkeypatch) -> list:
    """Every Placed made, in order."""
    made: list = []
    real = player._place_after

    def spy(*a, **k):
        pl = real(*a, **k)
        if pl is not None:
            made.append(pl)
        return pl
    monkeypatch.setattr(player, "_place_after", spy)
    return made


def _slow_done(monkeypatch, utts: list, s: float = 1.0) -> None:
    """The player files the first line slowly (its said row, the box): B, placed after
    it, begins before the player turns to it."""
    real = player._done

    def done(d, item, rec):
        if utts and item.get("utt") == utts[0]:
            time.sleep(s)
        return real(d, item, rec)
    monkeypatch.setattr(player, "_done", done)


def test_a_placed_line_that_has_begun_takes_its_turn_whatever_the_floor(rig, calls, monkeypatch):
    """B begins while the player is still filing A, and then the user starts talking. B
    is sounding already: its turn comes as soon as the player is free (watched, logged),
    not when the floor frees (8 s on). Was: B played on unwatched, held for the floor."""
    made = _spy_placed(monkeypatch)
    first: list = []
    _slow_done(monkeypatch, first)
    m = rig.music()
    a = rig.line(ONE_BAR, wait=False)
    first.append(a)
    b = rig.line("line 500 48000", wait=False)                 # 2 s, a room line
    assert wait_for(lambda: made and made[0].lane.frames_played > 0, 10.0), "B never began"
    _mic("partial", "hang about")
    began = time.monotonic()
    assert wait_for(lambda: any(r["kind"] == "saying" and r["utt"] == b for r in rows(rig.env)), 5.0)
    assert time.monotonic() - began < 1.5, "B's turn waited for the floor"
    assert wait_for(lambda: b in rig.said(), 10.0)
    rig.end(m)
    assert rig.said()[b]["flow"].get("placed") == "ahead"


def test_a_now_line_as_b_begins_leaves_no_b_without_a_row(rig, calls, monkeypatch):
    """A now line queued as B begins: B is the line now, adopted and logged, and the now
    line cuts it as any line. Was: the now line's turn cut B mid-sound with no row, and
    B was said again whole later (its stress twice)."""
    made = _spy_placed(monkeypatch)
    first: list = []
    _slow_done(monkeypatch, first)
    m = rig.music()
    a = rig.line(ONE_BAR, wait=False)
    first.append(a)
    b = rig.line("line 500 48000", wait=False)
    assert wait_for(lambda: made and made[0].lane.frames_played > 0, 10.0), "B never began"
    n = rig.line("line 500 600", wait=False, priority="now")
    assert wait_for(lambda: {a, b, n} <= set(rig.said()), 15.0)
    w = rig.end(m)
    sayings = [r["utt"] for r in rows(rig.env) if r["kind"] == "saying"]
    assert sayings.count(b) == 1, sayings
    assert len(stresses(w)) == 3, "a line sounded that no row says"


def test_a_flushing_stop_near_the_end_of_a_cuts_b_before_it_sounds(rig, calls, monkeypatch):
    """A barge-in stop (it flushes, and leaves the music playing) lands 100 ms before A's
    end, B placed right after A, the player slow to file A: B never sounds. Was: B was
    cut only when the loop next found the queue empty, after A was filed. (A general
    stop also stops the music, so B, held for that music, never sounds either way.)"""
    made = _spy_placed(monkeypatch)
    afters: list = []
    real = player._place_after

    def spy(item, synth, after, music, d, **k):
        afters.append(after)
        return real(item, synth, after, music, d, **k)
    monkeypatch.setattr(player, "_place_after", spy)
    first: list = []
    _slow_done(monkeypatch, first, s=0.6)                      # the player is slow to file A
    m = rig.music()
    a = rig.line(ONE_BAR, wait=False)
    first.append(a)
    b = rig.line(ONE_BAR, wait=False)
    assert wait_for(lambda: bool(made), 10.0), "B was never placed"
    lane = afters[-1]
    assert wait_for(lambda: lane.frames_played >= lane.frames_queued - int(0.1 * SR), 5.0)
    player._write_stop(rig.env.d, {"t": time.time(), "reason": "barge-in", "flush": True,
                                   "heard": "hang about"})
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    w = rig.end(m)
    assert rig.said()[b]["played_s"] == 0.0
    assert len(stresses(w)) == 1, "B sounded after the stop"


def test_b_is_placed_on_its_bar_while_a_slow_locate_of_c_runs(rig, calls, monkeypatch):
    """C's locate (2 s) is in flight when A begins: B, already located, is placed on the
    bar after A all the same. Was: the locate thread placed only after every locate."""
    def slow_c(y, sr, text, voice, speed, backend="kokoro"):
        if text == "line 520 6000":
            time.sleep(2.0)
        return by_ear(y, sr, text, voice, speed, backend)
    calls["fn"] = slow_c
    m = rig.music()
    a, b, c = _lines(rig, 3)
    assert wait_for(lambda: {a, b, c} <= set(rig.said()), 15.0)
    rig.end(m)
    fa, fb = _flows(rig, (a, b))
    assert fb.get("placed") == "ahead" and fb["bar"] == fa["bar"] + 1, (fa, fb)


def test_with_flow_on_three_lines_queued_while_the_user_talks_land_on_three_bars(rig, calls):
    """mouth flow on: room lines held for the end of the user's turn do not wait over
    mapped music, so three queued while the user talks land on three consecutive bars.
    Without flow they would wait for the turn."""
    from mouth import flowswitch
    _mic("partial", "I am still talking about the song")
    flowswitch.set(rig.env.d, for_s=600)
    m = rig.music()
    _mic("partial", "and still talking")
    a, b, c = _lines(rig, 3)
    # well inside the floor's 8 s idle (hold.IDLE_S), which would free them anyway
    assert wait_for(lambda: {a, b, c} <= set(rig.said()), 5.0), "the lines waited for the turn"
    w = rig.end(m)
    bars = [f["bar"] for f in _flows(rig, (a, b, c))]
    assert bars == [bars[0], bars[0] + 1, bars[0] + 2], bars
    assert off_the_beat(w, m) == [0, 0, 0]
