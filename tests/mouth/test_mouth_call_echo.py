"""Our own words, back on a call: an echo the recogniser mishears cuts no line.

On a loudspeaker or in a car the phone sends our line back. A word misheard there
is a new word, and two new words cut a line. What tells it from the user is how
many of the line's own words came with it (`hold.ECHO_OWN`). The partials here
are as a call in a car heard them. No sound, no live ears, no live bot.
"""
from __future__ import annotations

import time

import pytest

from mouth import hold

from test_mouth import run_player, say
from test_mouth_call import bots  # noqa: F401  (fixture)
from test_mouth_call_barge import CALL, _said, on_call  # noqa: F401  (fixture)
from test_mouth_inbox import box  # noqa: F401  (fixture)
from test_mouth_onset import _wait, ears  # noqa: F401  (fixture)

LINE = ("We tell Apple three things leave the phone: your chat address, a token to wake the phone, "
        "and the encrypted messages. No ads, no tracking.")
BACK = ("A token device.", "The", "encrypted", "messages now add.")   # "a token to wake", "No ads"
OLD = "It grows its own way, so we cut a bit longer there. For old photos: the album."


@pytest.fixture(autouse=True)
def no_memory(monkeypatch):
    monkeypatch.setattr(hold, "_CAME_BACK", {})


def barge(ears, line, heard, said=None, **kw):  # noqa: F811
    t = time.time() - 0.01
    for text in heard:
        ears.partial(text, source="call")
    own, trace = set(), []
    got = hold.barge(t, line, sources=("call",), words=kw.pop("words", 2), trace=trace,
                     said=line if said is None else said, own=own, **kw)
    return got, own, trace


def test_an_echo_misheard_does_not_cut(ears):  # noqa: F811
    got, own, trace = barge(ears, LINE, BACK)
    assert got is None
    assert own == {"token", "encrypted", "messages"}       # "add" for "ads" is too short to forgive: a new word
    assert trace[-1]["verdict"] == "echo" and trace[-1]["own"] == sorted(own)


def test_without_said_the_same_words_cut_as_before(ears):  # noqa: F811
    """The room and the headphones: nothing changes there. This is also the fault itself."""
    t = time.time() - 0.01
    for text in BACK:
        ears.partial(text, source="call")
    trace = []
    assert hold.barge(t, LINE, sources=("call",), words=2, trace=trace) is not None
    assert hold.cut_words(trace) == (["device", "add"], "words")


@pytest.mark.parametrize("heard, own", [
    (("phone probably", "can't connect"), {"phone"}),                  # one word of ours, and new ones
    (("Yes, the token", "for the messages", "goes away"), {"token", "messages"}),   # two of ours
    (("token encrypted", "messages", "should", "really go", "somewhere", "else", "today"),
     {"token", "encrypted", "messages"}),                              # three of ours, and more new ones
])
def test_the_user_still_cuts_when_he_repeats_our_words(ears, heard, own):  # noqa: F811
    got, back, _ = barge(ears, LINE, heard)
    assert got is not None and back == own


def test_words_not_yet_spoken_are_not_echo(ears):  # noqa: F811
    """Only what has been played can come back: before that they are the user's."""
    got, own, _ = barge(ears, LINE, ("token encrypted", "messages", "device today please"), said="We tell Apple")
    assert got is not None and not own


def test_a_stop_word_one_letter_from_ours_does_not_cut_while_we_come_back(ears):  # noqa: F811
    heard = ("grows its own", "way so it", "cut a bit", "longer", "there hold")
    assert barge(ears, OLD, heard, words=float("inf"))[0] is None


@pytest.mark.parametrize("line, heard, echoes", [
    (OLD, ("hold",), False),                                    # nothing of ours came back: it is his
    (OLD, ("grows its own", "way so it", "stop"), False),       # near no word of ours
    (OLD, ("stop",), True),                                     # nor on a call that echoes
])
def test_a_stop_ask_still_cuts(ears, line, heard, echoes):  # noqa: F811
    assert barge(ears, line, heard, words=float("inf"), echoes=echoes)[0] is not None


@pytest.mark.parametrize("line, heard", [
    ("I want to check the egg with the Dexter first.", "wait, check"),        # "wait" is one letter from "want"
    ("I want to check the egg with the Dexter first.", "wait, the dexter, check"),
    ("The next step is the address.", "stop, the address"),
    ("Press stop to end the recording.", "please stop the recording"),        # the line's very word
    ("The old picture has gone from the page.", "hold on, picture"),
])
def test_on_a_clean_call_a_stop_ask_with_a_word_or_two_of_ours_cuts(ears, line, heard):  # noqa: F811
    got, own, _ = barge(ears, line, (heard,))
    assert got is not None and own


def test_on_a_call_that_echoes_new_words_do_not_cut(ears):  # noqa: F811
    heard = ("Dexter", "killing to")
    assert barge(ears, OLD, heard)[0] is not None
    got, _, trace = barge(ears, OLD, heard, echoes=True)
    assert got is None and trace[-1]["verdict"] == "echo"


def test_the_call_remembers_for_three_lines_and_no_other_call():
    hold.echo_line(CALL, hold.ECHO_OWN)
    assert hold.call_echoes(CALL) and not hold.call_echoes("call:1") and not hold.call_echoes("AirPods")
    for _ in range(hold.ECHO_LINES - 1):
        hold.echo_line(CALL, 0)
        assert hold.call_echoes(CALL)
    hold.echo_line(CALL, hold.ECHO_OWN - 1)     # headphones in: three clean lines, and words cut again
    assert not hold.call_echoes(CALL)


def test_a_device_that_is_no_call_is_never_remembered():
    hold.echo_line("MacBook Air Speakers", 9)
    assert not hold._CAME_BACK


def test_old_calls_are_forgotten():
    for n in range(40):
        hold.echo_line(f"call:{n}", 9)
    assert len(hold._CAME_BACK) == 16 and hold.call_echoes("call:39")


def test_spoken_is_what_was_played_and_half_a_second():
    assert hold.spoken("0123456789", 4.5, 10.0) == "01234"
    assert hold.spoken("0123456789", 60.0, 10.0) == "0123456789" == hold.spoken("0123456789", 1.0, 0.0)


def _play(on_call, heard):  # noqa: F811
    on_call.tone(2.0)
    item = say(LINE, device=CALL)
    th, n = run_player(on_call.d), len(on_call.ducks)
    assert _wait(lambda: len(on_call.ducks) > n)
    time.sleep(1.2)                       # most of the line is out: its words can come back
    for text in heard:
        on_call.ears.partial(text, source="call")
        time.sleep(0.05)
    th.join(10)
    assert not th.is_alive()
    return _said(on_call, item)


def test_the_player_plays_on_through_its_echo_and_remembers_it(on_call):  # noqa: F811
    heard = ("Apple three things", "chat address")
    assert _play(on_call, (*heard, "leaf device"))["reason"] == "done"
    assert hold.call_echoes(CALL)
    assert _play(on_call, ("Dexter", "killing to"))["reason"] == "done"     # the next line, by memory


def test_the_player_is_still_cut_by_the_user(on_call):  # noqa: F811
    said = _play(on_call, ("Tuesday", "evening then"))
    assert said["reason"] == "barge-in" and said["cut_by"] == ["tuesday", "evening"]
    assert not hold.call_echoes(CALL)
