"""The mouth's own words do not hold its next line (flow bars, step 3).

On the speakers the mic hears the mouth: the ears write the line's words as mic
partials, then a mic turn, and the turn-end hold read them as the user speaking. The
fixture is three back-to-back pairs from one evening's heard log, mic and mouth rows,
with every word swapped for a neutral one (the same word for the same word, so the
echo still matches its line) and the times kept as offsets. Each test writes the log
as it stood at an instant (the rows written by then) and asks ``hold.check`` then.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mouth import hold
from tests._anchor import ANCHOR_SUMMER

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "echo_hold_pairs.jsonl"
BASE = ANCHOR_SUMMER.astimezone()
#: The three pairs: (the line before, the held line after it).
PAIRS = (("f7d77e2c036d", "df0b2109e41b"), ("df0b2109e41b", "c8c8667b085c"),
         ("c8c8667b085c", "db4a75df05c3"))


def _rows() -> list:
    return [json.loads(x) for x in FIXTURE.read_text().splitlines() if x.strip()]


def _iso(dt: float) -> str:
    return (BASE + timedelta(seconds=dt)).isoformat(timespec="milliseconds")


def _t(dt: float) -> float:
    return (BASE + timedelta(seconds=dt)).timestamp()


def _record(row: dict) -> dict:
    rec = {k: v for k, v in row.items() if k not in ("dt", "audio_dt", "requested_dt")}
    rec["ts"] = _iso(row["dt"])
    if "audio_dt" in row:
        rec["audio_ts"] = _iso(row["audio_dt"])
    return rec


def _write(d: Path, rows: list, upto: float) -> None:
    """The heard log as it stood at offset ``upto``: every row written by then."""
    name = f"heard_{BASE.strftime('%Y-%m-%d')}.jsonl"
    (d / name).write_text("".join(json.dumps(_record(r)) + "\n" for r in rows if r["dt"] <= upto))
    for c in hold._caches.values():
        c.update(t=0.0, v=None)


def _item(rows: list, utt: str) -> dict:
    s = next(r for r in rows if r["kind"] == "saying" and r["utt"] == utt)
    return {"hold": s["hold"], "hold_from": s["hold_from"], "device": s["device"],
            "requested_t": _t(s["requested_dt"]), "text": s["text"], "utt": utt}


def _said_dt(rows: list, utt: str) -> float:
    return next(r["dt"] for r in rows if r["kind"] == "said" and r["utt"] == utt)


def _verdicts(d: Path, rows: list, item: dict, t0: float, t1: float, step: float = 0.02) -> list:
    out, t = [], t0
    while t <= t1 + 1e-9:
        _write(d, rows, t)
        out.append((round(t - t0, 3), str(hold.check(item, now=_t(t), directory=d))))
        t += step
    return out


@pytest.fixture
def logdir(tmp_path):
    d = tmp_path / "heard"
    d.mkdir()
    return d


@pytest.mark.parametrize("before,after", PAIRS)
def test_the_mouths_echo_does_not_hold_its_next_line(logdir, before, after):
    """Once the line before has ended (its said row: the player is free to take the
    next), ``check`` says play within 0.1 s. Was: wait, until the echo's own mic turn
    ended 1.3 to 2.4 s later (or the hold ceiling freed it)."""
    rows = _rows()
    end = _said_dt(rows, before)
    got = _verdicts(logdir, rows, _item(rows, after), end, end + 0.1)
    assert ("play" in [v for _, v in got]), got


@pytest.mark.parametrize("before,after", PAIRS)
def test_the_echo_does_not_hold_it_later_either(logdir, before, after):
    """From the said row until the held line really began, the echo's later partials and
    its turn never put it back to waiting."""
    rows = _rows()
    end = _said_dt(rows, before)
    began = next(r["dt"] for r in rows if r["kind"] == "saying" and r["utt"] == after)
    got = _verdicts(logdir, rows, _item(rows, after), end + 0.1, began, step=0.05)
    assert {v for _, v in got} == {"play"}, [x for x in got if x[1] != "play"]


def _with_user(rows: list, at: float, text: str) -> list:
    """The rows, and the user's own partial said and written at offset ``at``."""
    extra = {"dt": at, "kind": "partial", "source": "mic", "audio_dt": at - 0.1,
             "device": "MacBook Microphone", "text": text}
    return sorted(rows + [extra], key=lambda r: r["dt"])


@pytest.mark.parametrize("before,after", PAIRS)
def test_the_user_speaking_over_the_same_window_still_holds(logdir, before, after):
    rows = _rows()
    end = _said_dt(rows, before)
    rows = _with_user(rows, end + 0.05, "hang about a second there")
    got = _verdicts(logdir, rows, _item(rows, after), end + 0.06, end + 0.3)
    assert {v for _, v in got} == {"wait"}, got


def test_a_reply_that_quotes_the_line_then_goes_on_holds(logdir):
    """Wren's case: the line's last four words, then six new ones, in one partial. The
    longest run of the line's words is 4 of 10, under ECHO_RUN, and 6 of its 10 content
    words are not the line's, under ECHO_BAG: it is the user, and it holds."""
    rows = _rows()
    before, after = PAIRS[2]
    line = next(r["text"] for r in rows if r["kind"] == "saying" and r["utt"] == before)
    words = line.rstrip(".").split()
    assert len(words) >= 4
    quoted = " ".join(words[-4:] + "and then we drove somewhere else".split())
    assert not hold.is_echo(quoted, line)
    end = _said_dt(rows, before)
    rows = _with_user(rows, end + 0.05, quoted)
    got = _verdicts(logdir, rows, _item(rows, after), end + 0.06, end + 0.2)
    assert {v for _, v in got} == {"wait"}, got


def test_the_quote_alone_is_echo_and_does_not_hold(logdir):
    """The same four words alone are the line coming back: no hold."""
    rows = _rows()
    before, after = PAIRS[2]
    line = next(r["text"] for r in rows if r["kind"] == "saying" and r["utt"] == before)
    quoted = " ".join(line.rstrip(".").split()[-4:])
    assert hold.is_echo(quoted, line)
    end = _said_dt(rows, before)
    rows = _with_user(rows, end + 0.05, quoted)
    got = _verdicts(logdir, rows, _item(rows, after), end + 0.06, end + 0.2)
    assert {v for _, v in got} == {"play"}, got


@pytest.mark.parametrize("before,after", PAIRS)
def test_on_airpods_nothing_changes(logdir, before, after):
    """The same rows with the mouth on AirPods: the mic cannot hear the mouth there, so
    words in it are the user's, line's words or not, and they hold as before."""
    rows = [{**r, "device": "AirPods Pro"} if r.get("source") == "mouth" else r for r in _rows()]
    end = _said_dt(rows, before)
    item = _item(rows, after)
    got = _verdicts(logdir, rows, item, end + 0.05, end + 0.3)
    assert {v for _, v in got} == {"wait"}, got


def test_a_turn_of_echo_alone_starts_no_beat(logdir, monkeypatch):
    """With a beat set, the echo's own mic turn does not start it: the turn frees
    nothing new. A turn with a word of the user's in it still does."""
    monkeypatch.setenv("MOUTH_HOLD_GRACE_S", "2")
    rows = _rows()
    before, after = PAIRS[0]
    turn = next(r for r in rows if r["kind"] == "turn" and r["dt"] > _said_dt(rows, before))
    item = _item(rows, after)
    _write(logdir, rows, turn["dt"] + 0.1)
    assert hold.check(item, now=_t(turn["dt"] + 0.1), directory=logdir) == "play"
    rows = _with_user(rows, turn["dt"] - 0.5, "hang about a second there")
    _write(logdir, rows, turn["dt"] + 0.1)
    assert hold.check(item, now=_t(turn["dt"] + 0.1), directory=logdir) == "wait"


def test_the_fixture_holds_no_real_words():
    """Neutral words only: the fixture was made from a real log, words swapped."""
    words = {w.strip(".,").lower() for r in _rows() for w in str(r.get("text") or "").split()}
    assert words <= set("""rain cold may sit table lamp river quiet stone garden apple window
        paper music yellow bridge morning orange pencil copper meadow ladder basket candle
        [sound song.flac]""".split())


def test_a_line_with_no_said_row_stops_being_an_echo_source(logdir):
    """A said row that never comes (the player died mid-line): the line counts as
    sounding only to its first frame plus its estimated length (15 characters a second)
    plus the tail. Inside that, its words in the mic are echo; past it, they hold."""
    rows = [r for r in _rows() if not (r["kind"] == "said" and r["utt"] == PAIRS[2][0])]
    before, after = PAIRS[2]
    s = next(r for r in rows if r["kind"] == "saying" and r["utt"] == before)
    est_end = s["dt"] + len(s["text"]) / 15.0
    quoted = " ".join(s["text"].rstrip(".").split()[-2:])
    item = {**_item(rows, after), "requested_t": _t(est_end)}   # well inside the ceiling
    inside = _with_user(rows, est_end + hold.ECHO_TAIL_S - 0.3, quoted)
    _write(logdir, inside, est_end + hold.ECHO_TAIL_S)
    assert hold.check(item, now=_t(est_end + hold.ECHO_TAIL_S), directory=logdir) == "play"
    late = est_end + hold.ECHO_TAIL_S + 2.0
    past = _with_user(rows, late, quoted)
    _write(logdir, past, late + 0.05)
    assert hold.check(item, now=_t(late + 0.05), directory=logdir) == "wait"


# -- a partial across the join of two lines played back to back (Wren's case) --------

LINE_A = "Pat has the plan for step four ready, and I will read it before the next egg."
LINE_B = "The bars change lands each queued line on the next bar of the music."


def _back_to_back(partial: str, span_s: float) -> tuple:
    """A then B on the speakers, B starting 0.1 s after A's said row, and one mic partial
    said 0.6 s into B whose audio ran ``span_s`` back. Returns (rows, the check's time)."""
    rows = [
        {"dt": 1.0, "kind": "saying", "source": "mouth", "utt": "aaaa", "device": "MacBook Speakers",
         "backend": "kokoro", "text": LINE_A},
        {"dt": 6.2, "kind": "said", "source": "mouth", "utt": "aaaa", "device": "MacBook Speakers",
         "reason": "done"},
        {"dt": 6.3, "kind": "saying", "source": "mouth", "utt": "bbbb", "device": "MacBook Speakers",
         "backend": "kokoro", "text": LINE_B},
        {"dt": 7.1, "kind": "partial", "source": "mic", "audio_dt": 6.9, "t0": 100.0,
         "t1": 100.0 + span_s, "device": "MacBook Microphone", "text": partial},
    ]
    return rows, 7.2


def _next_line(at: float) -> dict:
    return {"hold": "turn-end", "hold_from": "room", "device": "MacBook Speakers",
            "requested_t": _t(at - 1.0), "text": "the line after", "utt": "cccc"}


@pytest.mark.parametrize("partial,span_s", [
    ("read it before the next egg the bars change lands each", 3.5),
    ("before the next egg the bars change", 2.4),
    ("egg the bars", 0.9),                     # what the recogniser writes: a few words
])
def test_a_partial_across_the_join_of_two_lines_is_echo(logdir, partial, span_s):
    assert not hold.is_echo(partial, LINE_A) and not hold.is_echo(partial, LINE_B)
    rows, at = _back_to_back(partial, span_s)
    _write(logdir, rows, at)
    assert hold.check(_next_line(at), now=_t(at), directory=logdir) == "play"


def test_the_join_with_six_new_words_after_it_still_holds(logdir):
    partial = "read it before the next egg the bars change lands each" \
              " so then what do we cook tonight"
    assert not hold.is_echo(partial, LINE_A + " " + LINE_B)
    rows, at = _back_to_back(partial, 5.0)
    _write(logdir, rows, at)
    assert hold.check(_next_line(at), now=_t(at), directory=logdir) == "wait"



def test_a_placed_lines_echo_window_starts_at_its_first_frame(logdir):
    """A line placed ahead may begin before the player turns to it: its saying row is
    written late, and carries first_frame_ts. Its echo said between the two is echo."""
    rows = [
        {"dt": 1.3, "kind": "saying", "source": "mouth", "utt": "bbbb", "device": "MacBook Speakers",
         "backend": "kokoro", "text": LINE_B},
        {"dt": 1.25, "kind": "partial", "source": "mic", "audio_dt": 1.15,
         "device": "MacBook Microphone", "text": "the bars change"},
    ]
    rows[0]["first_frame_ts"] = _iso(1.0)                 # it began 0.3 s before its row
    rows.sort(key=lambda r: r["dt"])
    _write(logdir, rows, 1.35)
    assert hold.check(_next_line(1.35), now=_t(1.35), directory=logdir) == "play"
    plain = [{k: v for k, v in r.items() if k != "first_frame_ts"} for r in rows]
    _write(logdir, plain, 1.35)
    assert hold.check(_next_line(1.35), now=_t(1.35), directory=logdir) == "wait"


@pytest.mark.parametrize("device,verdict", [("B1", "play"), ("Theo's AirPods Pro", "wait"), ("call:3", "wait")])
def test_a_room_speaker_with_a_barge_value_of_its_own_is_still_heard_by_the_mic(
        logdir, tmp_path, monkeypatch, device, verdict):
    """``devices`` in mouth.json lets the user cut a line on that speaker. It does not make
    the speaker headphones: the mic hears the line, and its words hold nothing."""
    settings = tmp_path / "mouth.json"
    settings.write_text(json.dumps({"devices": {device: {"barge_words": 2}}}
                                   if device == "B1" else {}))
    monkeypatch.setenv("MOUTH_SETTINGS", str(settings))
    assert hold.barge_device(device)
    rows = [
        {"dt": 1.0, "kind": "saying", "source": "mouth", "utt": "bbbb", "device": device,
         "backend": "kokoro", "text": LINE_B},
        {"dt": 1.9, "kind": "partial", "source": "mic", "audio_dt": 1.8,
         "device": "MacBook Microphone", "text": "the bars change"},
    ]
    _write(logdir, rows, 2.0)
    assert hold.check(_next_line(2.0), now=_t(2.0), directory=logdir) == verdict
