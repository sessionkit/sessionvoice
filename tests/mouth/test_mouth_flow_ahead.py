"""Flow, found ahead: a line's stress is located on the prefetch side, before its turn
(flow bars, step 2).

The rig is test_mouth_flow.py's: a mapped song of clicks as a bed on a recording
output, and a fake Kokoro whose render carries its stress as one negative sample.
``flow.locate`` is wrapped to say which thread called it, for which line, and how many
ran at once. The player's own thread is any thread but the one named ``locate``.
"""
from __future__ import annotations

import threading
import time

import pytest

import mouth
from mouth import flow

from test_mouth_bed import env, wait_for  # noqa: F401 - fixture
from test_mouth_flow import by_ear, rig  # noqa: F401 - fixture


@pytest.fixture
def calls(monkeypatch):
    """Every ``flow.locate`` call: ``(text, thread name)``, and the most at once."""
    c = {"log": [], "live": 0, "most": 0, "lock": threading.Lock(), "slow_s": 0.0, "fn": by_ear}

    def locate(y, sr, text, voice, speed, backend="kokoro"):
        with c["lock"]:
            c["live"] += 1
            c["most"] = max(c["most"], c["live"])
            c["log"].append((text, threading.current_thread().name))
        try:
            if c["slow_s"]:
                time.sleep(c["slow_s"])
            return c["fn"](y, sr, text, voice, speed, backend)
        finally:
            with c["lock"]:
                c["live"] -= 1
    monkeypatch.setattr(flow, "locate", locate)
    # the fake locate needs no helper, but the locate thread asks for a ready one first
    c["ready"] = True
    monkeypatch.setattr(flow.Stamps, "ready", lambda self: c["ready"])
    return c


def _where(calls, text) -> list:
    return [name for t, name in calls["log"] if t == text]


def test_the_second_of_two_lines_is_located_ahead_off_the_turns_path(rig, calls):
    """Was: every line was located at its turn, after the line before had ended."""
    calls["slow_s"] = 0.3                     # a slow locate: the turn must not pay it
    m = rig.music()
    a = rig.line("line 500 24000", wait=False)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    fa, fb = rig.said()[a]["flow"], rig.said()[b]["flow"]
    assert fb["hold"] == flow.HOLD and fb.get("located") == "ahead", fb
    assert _where(calls, "line 700 600") == ["locate"]          # never on the player's thread
    assert fb["locate_s"] >= 0.3                                # its own time, kept from ahead
    assert "located" not in fa                                  # the first had nothing before it
    assert fb["start_frame"] >= fa["start_frame"] + 500 + 24000


def test_a_line_whose_music_came_after_its_render_is_located_at_its_turn(rig, calls, monkeypatch):
    """No music when the prefetch side looked (here: never), so the turn finds the stress
    itself, as before."""
    monkeypatch.setattr(flow, "would_flow", lambda item, beds, d=None, unheld=False: False)
    m = rig.music()
    a = rig.line("line 500 24000", wait=False)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    fb = rig.said()[b]["flow"]
    assert fb["hold"] == flow.HOLD and "located" not in fb, fb
    assert _where(calls, "line 700 600") and "locate" not in _where(calls, "line 700 600")


def test_a_skip_found_ahead_gives_the_record_a_skip_at_the_turn_gives(rig, calls):
    def unfit(y, sr, text, voice, speed, backend="kokoro"):
        raise flow.Skip("the stamps do not fit the render: a fake mismatch")
    calls["fn"] = unfit
    m = rig.music()
    a = rig.line("line 500 24000", wait=False)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    fa, fb = rig.said()[a]["flow"], rig.said()[b]["flow"]
    assert _where(calls, "line 700 600") == ["locate"]
    assert fb.get("located") == "ahead"
    assert {k: fb[k] for k in ("hold", "why")} == {k: fa[k] for k in ("hold", "why")} == {
        "hold": "none", "why": "the stamps do not fit the render: a fake mismatch"}


def test_an_amended_lines_answer_is_dropped_with_its_render(rig, calls):
    m = rig.music()
    a = rig.line("line 500 72000", wait=False)                 # 3 s: the amend lands in it
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: _where(calls, "line 700 600") == ["locate"], 5.0)
    assert a not in rig.said(), "the first line ended before the amend"
    mouth.amend(b, "line 900 600", d=rig.env.d)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    fb = rig.said()[b]["flow"]
    assert rig.said()[b]["text_played_est"] == "line 900 600"
    assert _where(calls, "line 900 600") == ["locate"] and fb.get("located") == "ahead"
    assert fb["onset_s"] == pytest.approx(900 / 24000, abs=1e-6)   # the amend's own answer


def test_never_two_locates_at_once(rig, calls):
    calls["slow_s"] = 0.05
    m = rig.music()
    utts = [rig.line(f"line {300 + 100 * i} 6000", wait=False) for i in range(4)]
    assert wait_for(lambda: set(utts) <= set(rig.said()), 15.0)
    rig.end(m)
    assert calls["most"] == 1, calls["log"]
    assert all(rig.said()[u]["flow"]["hold"] == flow.HOLD for u in utts)


# -- would_flow and music_for agree, gate by gate, with the mixer free ------------------

class _Bed:
    def __init__(self, item):
        self.item = item


class _Beds:
    def __init__(self, bed):
        self.bed = bed

    def on(self, item):
        return self.bed


@pytest.mark.parametrize("case", ["good", "no bed", "no beds", "hold none", "now", "a call",
                                  "no file", "no beat map"])
def test_would_flow_is_true_exactly_when_music_for_gives_music(case, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from mouth import bed as _bed
    grid = {"version": 1, "beat_s": 0.1, "bar_s": 0.4, "bar1_s": 0.1, "beats_per_bar": 4}
    monkeypatch.setattr(flow._beats, "read",
                        lambda path, d=None: None if case == "no beat map" else grid)
    mix = SimpleNamespace(bed=object(), device="dev", rate=24000)
    item = {"device": "call:1" if case == "a call" else "dev", "text": "x",
            "priority": "now" if case == "now" else None}
    bed_item = {} if case == "no file" else {"file": str(tmp_path / "song.wav")}
    beds = None if case == "no beds" else _Beds(None if case == "no bed" else _Bed(bed_item))
    unheld = case == "hold none"

    # the helper aside, as the mixer is: music_for also asks can_flow (flow-say), would_flow
    # never does (the locate thread asks Stamps.ready itself, and starts nothing)
    monkeypatch.setattr(flow, "can_flow", lambda: None)
    monkeypatch.setattr(_bed, "mixer_for", lambda device: pytest.fail("would_flow asked a mixer"))
    said = flow.would_flow(item, beds, tmp_path, unheld=unheld)
    monkeypatch.setattr(_bed, "mixer_for", lambda device: mix)   # the mixer free
    try:
        music = flow.music_for(item, beds, tmp_path, unheld=unheld)
    except flow.Skip:
        music = None
    assert said == (music is not None) == (case == "good")


def test_would_flow_does_not_ask_the_helper_and_music_for_does(monkeypatch, tmp_path):
    # the one place the two part (the merge of flow-say into flow-on): with the stamps helper
    # not ready, would_flow still says yes (a wrong yes costs one locate, or a line said at
    # once) and music_for skips with can_flow's own words, so the line streams as today
    from types import SimpleNamespace
    from mouth import bed as _bed
    grid = {"version": 1, "beat_s": 0.1, "bar_s": 0.4, "bar1_s": 0.1, "beats_per_bar": 4}
    monkeypatch.setattr(flow._beats, "read", lambda path, d=None: grid)
    monkeypatch.setattr(flow, "can_flow", lambda: "the stamps helper is still loading")
    item = {"device": "dev", "text": "x", "priority": None}
    beds = _Beds(_Bed({"file": str(tmp_path / "song.wav")}))
    monkeypatch.setattr(_bed, "mixer_for", lambda device: pytest.fail("would_flow asked a mixer"))
    assert flow.would_flow(item, beds, tmp_path) is True
    monkeypatch.setattr(_bed, "mixer_for", lambda device: SimpleNamespace(bed=object(), device="dev", rate=24000))
    with pytest.raises(flow.Skip, match="still loading"):
        flow.music_for(item, beds, tmp_path)


# -- the stamps helper not ready: the locate thread neither asks nor warms -----------------

def test_no_locate_ahead_while_the_helper_is_not_ready_then_one_when_it_is(rig, calls, monkeypatch):
    """Over a second of passes with the helper not ready, the locate thread locates
    nothing and warms nothing; once it is ready, the waiting line is located ahead."""
    warmed: list = []
    real_warm = flow.Stamps.warm
    monkeypatch.setattr(flow.Stamps, "warm",
                        lambda self: (warmed.append(threading.current_thread().name),
                                      real_warm(self))[1])
    calls["ready"] = False
    m = rig.music()
    a = rig.line("line 500 72000", wait=False)                 # 3 s of passes
    b = rig.line("line 700 600", wait=False)
    time.sleep(1.0)
    assert "locate" not in [n for _, n in calls["log"]] and "locate" not in warmed
    calls["ready"] = True
    assert wait_for(lambda: _where(calls, "line 700 600") == ["locate"], 5.0)
    assert a not in rig.said(), "the first line ended before the helper was ready"
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    assert rig.said()[b]["flow"].get("located") == "ahead"


def test_a_not_ready_skip_found_ahead_is_not_kept(rig, calls):
    """The helper went away between the check and the ask: that Skip says nothing about
    the render, so the turn locates the line itself, and it flows."""
    def ahead_not_ready(y, sr, text, voice, speed, backend="kokoro"):
        if threading.current_thread().name == "locate":
            raise flow.Skip("the stamps helper is still loading", not_ready=True)
        return by_ear(y, sr, text, voice, speed, backend)
    calls["fn"] = ahead_not_ready
    m = rig.music()
    a = rig.line("line 500 24000", wait=False)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    fb = rig.said()[b]["flow"]
    assert "locate" in _where(calls, "line 700 600")
    assert fb["hold"] == flow.HOLD and "located" not in fb, fb


# -- the turn goes first --------------------------------------------------------------

def test_the_first_lines_turn_does_not_wait_on_the_seconds_locate(rig, calls):
    """Two lines queued at once, the second's locate slow (2 s). The first's turn owes its
    own locate, so the locate thread starts none until the first has its answer; the
    first is said while the second's locate still runs, and the second is still found
    ahead. Was: the second's locate took the lock first and the first's turn waited."""
    def slow_b(y, sr, text, voice, speed, backend="kokoro"):
        if text == "line 700 600":
            time.sleep(2.0)
        return by_ear(y, sr, text, voice, speed, backend)
    calls["fn"] = slow_b
    m = rig.music()
    a = rig.line("line 500 600", wait=False)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: a in rig.said(), 10.0)
    assert calls["live"] == 1 and _where(calls, "line 700 600") == ["locate"], calls["log"]
    assert wait_for(lambda: b in rig.said(), 10.0)
    rig.end(m)
    fa, fb = rig.said()[a]["flow"], rig.said()[b]["flow"]
    assert "locate_wait_s" not in fa, fa
    assert fb.get("located") == "ahead", fb


def test_a_line_that_does_not_flow_lets_the_next_be_located_ahead(rig, calls):
    """The first line asks for no hold, so it never locates: its turn frees the locate
    thread at once, and the line behind it is found ahead while it plays."""
    m = rig.music()
    a = rig.line("line 500 48000", wait=False, hold="none")     # 2 s, spoken at once
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: _where(calls, "line 700 600") == ["locate"], 5.0)
    assert a not in rig.said(), "the first line ended first"
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    assert rig.said()[a]["flow"]["hold"] == "none"
    assert rig.said()[b]["flow"].get("located") == "ahead"


def test_a_turn_that_arrives_while_its_own_locate_runs_waits_for_it(rig, calls, monkeypatch):
    """The second line's locate ahead is held until its turn has come, and 0.5 s more:
    the turn waits for that answer, never starts a second, and says it waited."""
    from mouth import player
    turn = threading.Event()
    real = player._flow_place

    def place(item, *a, **k):
        if item["text"] == "line 700 600":
            turn.set()
        return real(item, *a, **k)
    monkeypatch.setattr(player, "_flow_place", place)

    def held(y, sr, text, voice, speed, backend="kokoro"):
        if text == "line 700 600":
            assert turn.wait(8), "the turn never came"
            time.sleep(0.5)
        return by_ear(y, sr, text, voice, speed, backend)
    calls["fn"] = held
    m = rig.music()
    a = rig.line("line 500 24000", wait=False)
    assert wait_for(lambda: _where(calls, "line 500 24000") and calls["live"] == 0, 5.0)
    time.sleep(0.1)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 15.0)
    rig.end(m)
    fb = rig.said()[b]["flow"]
    assert fb["hold"] == flow.HOLD and fb.get("located") == "ahead", fb
    assert _where(calls, "line 700 600") == ["locate"]               # never a second
    assert fb.get("locate_wait_s", 0) >= 0.5, fb


def test_a_no_from_would_flow_is_asked_again_at_most_once_a_second(rig, calls, monkeypatch):
    asked: list = []
    monkeypatch.setattr(flow, "would_flow", lambda item, beds, d=None, unheld=False:
                        asked.append(item["text"]) or False)
    m = rig.music()
    a = rig.line("line 500 72000", wait=False)                  # 3 s of passes
    b = rig.line("line 700 600", wait=False)
    time.sleep(2.0)
    n = asked.count("line 700 600")
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    assert 1 <= n <= 3, f"asked {n} times in 2 s"


# -- the brake's two guards, each pinned (Wren's review of 2dce0d5) --------------------

def test_a_turn_that_starts_while_would_flow_runs_starts_no_locate(rig, calls, monkeypatch):
    """The locate thread asks would_flow of B; while it runs, A's turn starts owing its own
    locate. When would_flow returns, the second turn_owes check (with the mark, under
    guard) starts nothing: A is located (by its turn) before B. Without that check B's
    locate would start at once, while A's turn waits to begin its own."""
    from mouth import player
    a_text, b_text = "line 600 600", "line 700 600"
    a_turn = threading.Event()
    real_place = player._flow_place

    def place(item, *a, **k):
        if item["text"] == a_text:
            a_turn.set()
            time.sleep(0.3)                   # B's would_flow returns inside this
        return real_place(item, *a, **k)
    monkeypatch.setattr(player, "_flow_place", place)
    real_would = flow.would_flow

    def would_flow(item, beds, d=None, unheld=False):
        if item["text"] == a_text:
            return False                      # A is never found ahead: its turn owes it
        if item["text"] == b_text:
            assert a_turn.wait(10), "A's turn never came"
        return real_would(item, beds, d, unheld)
    monkeypatch.setattr(flow, "would_flow", would_flow)
    m = rig.music()
    z = rig.line("line 500 24000", wait=False)               # 1 s: A and B queue behind it
    a = rig.line(a_text, wait=False)
    b = rig.line(b_text, wait=False)
    assert wait_for(lambda: {z, a, b} <= set(rig.said()), 15.0)
    rig.end(m)
    log = calls["log"]
    first_a = next(i for i, (t, _) in enumerate(log) if t == a_text)
    b_ahead = [i for i, (t, n) in enumerate(log) if t == b_text and n == "locate"]
    assert "locate" not in _where(calls, a_text)
    assert b_ahead and b_ahead[0] > first_a, log


def test_a_line_that_fails_before_its_locate_frees_the_locate_thread(rig, calls, monkeypatch):
    """play_one raises before it calls locate_done: serve's finally frees the locate
    thread, so a line held for the user's turn behind it is located ahead while it waits."""
    import json as _json
    from datetime import datetime
    from ears import heard
    from mouth import hold, player

    def mic(kind: str, text: str) -> None:
        ts = datetime.now().astimezone().isoformat(timespec="milliseconds")
        with open(heard.log_path(), "a") as f:
            f.write(_json.dumps({"ts": ts, "seq": 1, "kind": kind, "text": text, "source": "mic"}) + "\n")
        for c in hold._caches.values():
            c.update(t=0.0, v=None)

    a_text, b_text = "line 600 600", "line 700 600"
    real_play = player.play_one

    def play_one(item, *a, **k):
        if item["text"] == a_text:
            raise RuntimeError("a line that fails before its locate")
        return real_play(item, *a, **k)
    monkeypatch.setattr(player, "play_one", play_one)
    m = rig.music()
    mic("partial", "the user is talking")                     # B, a room line, waits for the turn
    a = rig.line(a_text, wait=False, hold="none")             # A plays now, and fails
    b = rig.line(b_text, wait=False)
    assert wait_for(lambda: a in rig.said(), 8.0)
    assert rig.said()[a]["reason"] == "error"
    assert wait_for(lambda: _where(calls, b_text) == ["locate"], 5.0), calls["log"]
    assert b not in rig.said(), "B did not wait for the turn"
    mic("turn", "the user is talking")
    assert wait_for(lambda: b in rig.said(), 10.0)
    rig.end(m)
    assert rig.said()[b]["flow"].get("located") == "ahead", rig.said()[b]["flow"]


# -- a turn waits at most LOCATE_CAP_S for its stress ----------------------------------

@pytest.fixture
def cap(monkeypatch):
    """The cap at 0.2 s, so no test waits a second."""
    from mouth import player
    monkeypatch.setattr(player, "LOCATE_CAP_S", 0.2, raising=False)
    return 0.2


def _slow(calls, texts: set, s: float) -> None:
    def fn(y, sr, text, voice, speed, backend="kokoro"):
        if text in texts:
            time.sleep(s)
        return by_ear(y, sr, text, voice, speed, backend)
    calls["fn"] = fn


def test_a_locate_ahead_slower_than_the_cap_is_given_up_at_the_turn(rig, calls, cap):
    """B's locate ahead (1 s) is still running at its turn: B waits the cap, then is said
    whole with no hold. Was: the turn waited the locate out."""
    _slow(calls, {"line 700 6000"}, 1.0)
    m = rig.music()
    a = rig.line("line 500 600", wait=False)
    b = rig.line("line 700 6000", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    rig.end(m)
    r = rig.said()[b]
    f = r["flow"]
    assert f["hold"] == "none" and f["why"] == "the locate took too long (over 0.2 s)", f
    assert f.get("located") == "ahead" and f["locate_wait_s"] == pytest.approx(0.2, abs=0.1), f
    assert "locate_s" not in f
    assert r["reason"] == "done" and r["played_s"] == pytest.approx(6700 / 24000, abs=0.02)


def test_a_slow_locate_at_the_turn_is_given_up_and_never_on_the_turns_thread(rig, calls, cap):
    _slow(calls, {"line 600 600"}, 1.0)
    m = rig.music()
    a = rig.line("line 600 600")                              # the first line: found at its turn
    rig.end(m)
    f = rig.said()[a]["flow"]
    assert f["hold"] == "none" and "too long" in f["why"] and "located" not in f, f
    assert _where(calls, "line 600 600") == ["locate-turn"]


def test_an_abandoned_locate_behind_another_never_runs(rig, calls, cap, monkeypatch):
    """A's turn locate holds the lock 1 s; A gives up at the cap. B's turn comes, its locate
    waits behind A's, and B gives up too: when the lock frees, B's is never run."""
    monkeypatch.setattr(flow, "would_flow", lambda item, beds, d=None, unheld=False: False)
    _slow(calls, {"line 600 600"}, 1.0)
    m = rig.music()
    a = rig.line("line 600 600", wait=False)
    b = rig.line("line 700 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 10.0)
    time.sleep(1.2)                                            # A's locate ends; B's would run now
    rig.end(m)
    assert "too long" in rig.said()[b]["flow"]["why"], rig.said()[b]["flow"]
    assert _where(calls, "line 700 600") == [], calls["log"]


def test_a_fast_locate_still_lands_and_a_stop_in_the_wait_still_cuts(rig, calls, monkeypatch):
    from mouth import player
    m = rig.music()
    a = rig.line("line 500 600")
    assert rig.said()[a]["flow"]["hold"] == flow.HOLD
    monkeypatch.setattr(player, "LOCATE_CAP_S", 5.0, raising=False)
    _slow(calls, {"line 800 600"}, 3.0)
    b = rig.line("line 800 600", wait=False)
    assert wait_for(lambda: _where(calls, "line 800 600"), 5.0)
    mouth.stop(d=rig.env.d)
    assert wait_for(lambda: b in rig.said(), 5.0)
    rig.end(m)
    assert rig.said()[b]["reason"] == "stop" and rig.said()[b]["played_s"] == 0.0


def test_the_locate_thread_works_again_after_a_give_up(rig, calls, cap):
    _slow(calls, {"line 600 600"}, 0.6)
    m = rig.music()
    a = rig.line("line 600 600", wait=False)                  # found at its turn: given up
    b = rig.line("line 700 24000", wait=False)
    c = rig.line("line 800 600", wait=False)
    assert wait_for(lambda: {a, b, c} <= set(rig.said()), 15.0)
    rig.end(m)
    assert "too long" in rig.said()[a]["flow"]["why"]
    assert rig.said()[c]["flow"].get("located") == "ahead", rig.said()[c]["flow"]



def test_a_locate_waiting_for_the_lock_when_its_line_is_cut_never_runs(rig, calls, monkeypatch):
    """The turn's locate waits for the lock (held here by the test, as another line's
    locate would hold it); a stop cuts the line in that wait. Its locate is abandoned:
    when the lock frees it never runs. Was: abandoned only at the cap."""
    from mouth import player
    monkeypatch.setattr(player, "LOCATE_CAP_S", 30.0, raising=False)
    m = rig.music()
    player._LOCATE_LOCK.acquire()
    try:
        a = rig.line("line 600 600", wait=False)
        assert wait_for(lambda: any(t.name == "locate-turn" for t in threading.enumerate()), 5.0)
        mouth.stop(d=rig.env.d)
        assert wait_for(lambda: a in rig.said(), 5.0)
    finally:
        player._LOCATE_LOCK.release()
    time.sleep(0.3)
    rig.end(m)
    assert rig.said()[a]["reason"] == "stop"
    assert _where(calls, "line 600 600") == [], calls["log"]
