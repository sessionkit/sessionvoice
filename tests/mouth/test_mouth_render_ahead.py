"""The player renders queued lines ahead while a line plays (flow bars, step 1).

A line queued while another plays is rendered before its turn, however late it
came; several lines dropped together are all rendered ahead, up to
``player.AHEAD_S`` of audio; the speech server has one render at a time; a flush
or an amend drops what is no longer wanted.

No sound and no server: the ``silence`` backend, counted, and the ``null`` device,
held at a known place in the playing line (``held_at``) so nothing races its length.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

import mouth
from mouth import backends, box as _box, output, player
from test_mouth import box, held_at, lines, run_player, say, wait_for  # noqa: F401 - fixtures


@pytest.fixture
def renders(monkeypatch):
    """Every render the silence backend makes, in one ordered log with every take:
    ``("start", text)``, ``("end", text)`` (finished whole, not cancelled) and
    ``("take", utt)``. ``live``/``most`` count renders running at once; ``ended[text]``
    is set when one finishes; ``cancelled`` lists ``(utt, text)`` per ``Synth.cancel``.
    ``gen_s`` holds each render that long before its first block."""
    r = SimpleNamespace(lock=threading.Lock(), live=0, most=0, log=[], ended={},
                        cancelled=[], gen_s=0.0)
    real_stream = backends.Silence.stream

    def ended(text):
        with r.lock:
            return r.ended.setdefault(text, threading.Event())
    r.ended_ev = ended

    def stream(self, text, voice, speed):
        with r.lock:
            r.live += 1
            r.most = max(r.most, r.live)
            r.log.append(("start", text))
        try:
            if r.gen_s:
                time.sleep(r.gen_s)
            yield from real_stream(self, text, voice, speed)
            with r.lock:
                r.log.append(("end", text))
            ended(text).set()
        finally:
            with r.lock:
                r.live -= 1
    monkeypatch.setattr(backends.Silence, "stream", stream)

    real_take = _box.Queue.take

    def take(self, x):
        with r.lock:
            r.log.append(("take", x.get("utt")))
        return real_take(self, x)
    monkeypatch.setattr(_box.Queue, "take", take)

    real_cancel = player.Synth.cancel

    def cancel(self):
        with r.lock:
            r.cancelled.append((self.utt, self.text))
        real_cancel(self)
    monkeypatch.setattr(player.Synth, "cancel", cancel)
    return r


def _saying(logs, utt):
    return next(x for x in lines(logs) if x["kind"] == "saying" and x["utt"] == utt)


def _said(logs):
    return {x["utt"]: x for x in lines(logs) if x["kind"] == "said"}


def test_a_line_queued_mid_play_renders_before_its_turn(box, renders, monkeypatch):
    """Was: prefetch ran only when a render finished or a line was taken, so a line
    queued after the playing line's render finished waited for its turn to render."""
    hold = held_at(monkeypatch, 0.3)
    first = "word " * 6
    a = say(first)
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        assert ("end", first) in renders.log   # its render finished long before
        b = say("queued while the first plays")
    finally:
        hold.release.set()
    th.join(10)
    assert _saying(box.logs, b["utt"]).get("prefetched") is True
    log = renders.log
    assert log.index(("end", "queued while the first plays")) < log.index(("take", b["utt"]))
    assert _said(box.logs)[a["utt"]]["reason"] == "done"


def test_three_lines_dropped_together_are_all_ready_before_the_first_ends(box, renders, monkeypatch):
    """Was: prefetch held one render, so the third of three was never ready."""
    hold = held_at(monkeypatch, 0.1)
    a, b, c = say("word " * 4), say("the second"), say("the third")
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        assert renders.ended_ev("the third").wait(5), "the third was not rendered while the first played"
    finally:
        hold.release.set()
    th.join(10)
    said = _said(box.logs)
    assert [said[x["utt"]]["reason"] for x in (a, b, c)] == ["done"] * 3
    assert _saying(box.logs, c["utt"]).get("prefetched") is True


def test_no_render_starts_past_ten_seconds_ahead_until_a_line_is_taken(box, renders, monkeypatch):
    """B and C are 6 s each: C starts (6 s ahead is under the cap), D does not (12 s
    is over it), through every poll of the first line, until B is taken."""
    assert player.AHEAD_S == 10.0
    hold = held_at(monkeypatch, 0.1)
    six = "word " * 18                      # 90 characters: 6 s of silence
    say("word " * 6)
    b = say(six)
    say(six.upper())
    say("the fourth")
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        assert renders.ended_ev(six.upper()).wait(5), "the second 6 s line was not rendered ahead"
    finally:
        hold.release.set()   # the first line plays on, polling, ~1.9 s
    try:
        assert wait_for(lambda: ("start", "the fourth") in renders.log, 15)
    finally:
        mouth.stop()
        th.join(10)
    log = renders.log
    assert log.index(("start", "the fourth")) > log.index(("take", b["utt"]))
    assert log.index(("end", six.upper())) < log.index(("take", b["utt"]))
    assert ("start", "the fourth") not in log[:log.index(("take", b["utt"]))]


def test_never_two_renders_at_once(box, renders, monkeypatch):
    renders.gen_s = 0.05   # each render takes a while, so two started together overlap
    hold = held_at(monkeypatch, 0.2)
    queued = [say(t) for t in ("one two three four", "the second", "the third", "the fourth")]
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        queued.append(say("one more, queued mid-play"))
    finally:
        hold.release.set()
    th.join(15)
    said = _said(box.logs)
    assert [said[x["utt"]]["reason"] for x in queued] == ["done"] * 5
    assert renders.most == 1
    assert sum(1 for e in renders.log if e[0] == "start") == 5   # each line rendered once


def test_a_flush_cancels_every_render_ahead(box, renders, monkeypatch):
    hold = held_at(monkeypatch, 0.1)
    a, b, c = say("word " * 6), say("the second"), say("the third")
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        assert renders.ended_ev("the third").wait(5), "the third was not rendered ahead"
        mouth.stop()
    finally:
        hold.release.set()
    th.join(10)
    cancelled = {u for u, _ in renders.cancelled}
    assert {b["utt"], c["utt"]} <= cancelled
    said = _said(box.logs)
    assert said[b["utt"]]["reason"] == "stop" and said[c["utt"]]["reason"] == "stop"


def test_an_amended_lines_old_render_is_dropped_and_the_amend_rendered_ahead(box, renders, monkeypatch):
    hold = held_at(monkeypatch, 0.3)
    a, b = say("word " * 6), say("the old words")
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        assert renders.ended_ev("the old words").wait(5), "the line was not rendered ahead"
        mouth.amend(b["utt"], "the new words")
    finally:
        hold.release.set()
    th.join(10)
    assert (b["utt"], "the old words") in renders.cancelled
    log = renders.log
    assert log.index(("end", "the new words")) < log.index(("take", b["utt"]))
    saying_b = _saying(box.logs, b["utt"])
    assert saying_b["text"] == "the new words" and saying_b.get("prefetched") is True
    assert renders.most == 1


def test_a_cue_is_rendered_ahead_as_a_line(box, renders, monkeypatch):
    """A cue (mouth.cues) is a LINE with a ``file``, not a bed: its WAV is decoded
    ahead like any line's render, so it sounds on time after the line before it."""
    decoded = threading.Event()

    def stream(self, text, voice, speed):   # no ffmpeg: a tenth of a second of silence
        import numpy as np
        yield np.zeros(self.sample_rate // 10, dtype=np.float32)
        decoded.set()
    monkeypatch.setattr(backends.FileSound, "stream", stream)
    hold = held_at(monkeypatch, 0.2)
    a = say("word " * 6)
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        c = mouth.cue("clip-write", device="null", spawn=False)
        assert c.get("cue") == "clip-write" and c.get("file")
    finally:
        hold.release.set()
    th.join(10)
    assert decoded.is_set()
    assert _saying(box.logs, c["utt"]).get("prefetched") is True
    assert _said(box.logs)[a["utt"]]["reason"] == "done"


def test_the_playing_line_never_waits_for_a_render_ahead_to_start(box, renders, monkeypatch):
    """A render ahead is started off the playing thread: its backends.resolve (for Kokoro
    under auto, a TCP probe with a 0.3 s timeout) never holds the line's writes. Here the
    second line's resolve blocks until the test lets it go, and the first line must go on
    writing meanwhile. Was: the playing line's poll built the Synth itself, and the line
    stopped until resolve returned."""
    entered, release = threading.Event(), threading.Event()
    real_resolve = backends.resolve

    def resolve(backend, voice):
        if voice == "slowvoice":
            entered.set()
            release.wait(10)
        return real_resolve(backend, voice)
    monkeypatch.setattr(backends, "resolve", resolve)
    writes = [0]
    real_write = output.NullOut.write

    def write(self, block):
        writes[0] += 1
        real_write(self, block)
    monkeypatch.setattr(output.NullOut, "write", write)
    hold = held_at(monkeypatch, 0.2)
    a = say("word " * 9)                      # 3 s
    th = run_player(box.d)
    try:
        assert hold.reached.wait(10), "the line never played"
        b = say("queued mid-play, slow to resolve", voice="slowvoice")
        hold.release.set()
        assert entered.wait(5), "the second line's render never started while the first played"
        w0 = writes[0]
        assert wait_for(lambda: writes[0] >= w0 + 5, 3), "the playing line stopped writing"
    finally:
        hold.release.set()
        release.set()
    th.join(10)
    said = _said(box.logs)
    assert said[a["utt"]]["reason"] == "done" and said[b["utt"]]["reason"] == "done"
