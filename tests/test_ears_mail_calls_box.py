"""A new install has no box `calls`: the first call turn makes it, and a missing one is
never spoken about over a live call.

The real script against tests/fixtures/fake_message.py with ``$EARS_FAKE_MESSAGE_BOXES``.
"""
from __future__ import annotations

import json

import pytest
from test_ears_mail_alert import ALERT3, Keeper, turn


@pytest.fixture
def k(tmp_path):
    return Keeper(tmp_path)


def call_turns(n, start=0):
    return [turn(10 * (start + i + 1), f"number {start + i + 1}", seq=start + i + 1)
            | {"source": "call", "device": "call:271"} for i in range(n)]


def run(k, records, env=(), have=(), **kw):
    """One pass over RECORDS on a host with the boxes HAVE; the call 271 is lily's."""
    boxes = k.d / "boxes"
    if not boxes.exists():
        boxes.write_text("".join(b + "\n" for b in have))
    if not k.state.exists():
        k.state.write_text(json.dumps({"offsets": {}, "call_bots": {"271": "lily"}}))
        kw.setdefault("args", ("--from-start",))
    k.run(records, to="device", env={"EARS_FAKE_MESSAGE_BOXES": str(boxes), **dict(env)}, **kw)


def verbs(k):
    return [" ".join(x["argv"][:3 if x["argv"][0] == "setup" else 2]) for x in k.sent()]


def fires(k):
    return [(r["to"], r["exit"]) for r in map(json.loads, k.fire.read_text().splitlines())]


def test_the_first_call_turn_makes_the_box_and_is_sent_again(k):
    run(k, call_turns(4))
    to = "calls+lily-271@host1"
    assert verbs(k) == [f"send {to}", "path calls", "setup --box calls", "path calls",
                        *[f"send {to}"] * 4]
    assert fires(k) == [(["calls+lily-271"], 0)] * 4
    assert k.said() == [] and k.lines("ears-mail: no box") == ["ears-mail: no box `calls`: made it"]


def test_a_box_that_cannot_be_made_is_a_log_line_and_never_speech(k):
    run(k, call_turns(6), env={"EARS_FAKE_MESSAGE_NO_SETUP": "1"})
    assert [e for _, e in fires(k)] == [3] * 6
    assert len(k.lines("ears-mail: ERROR: send to calls+lily-271 failed")) == 6
    assert verbs(k).count("setup --box calls") == 1, "asked for once a process"
    assert len(k.lines("ears-mail: no box")) == 1
    assert k.said() == [] and k.alerts() == []
    assert json.loads(k.state.read_text())["mail_alert"] == {"failed": 0, "alerted": False}


def test_room_mail_after_such_a_call_brings_no_news_of_it(k):
    run(k, call_turns(4), env={"EARS_FAKE_MESSAGE_NO_SETUP": "1"})
    run(k, [turn(90, "Hello.", seq=90)], env={"EARS_FAKE_MESSAGE_NO_SETUP": "1"})
    assert k.sent()[-1]["argv"][1] == "heard+room@host1"
    assert k.said() == []


def test_a_call_turn_that_fails_with_the_box_there_still_counts(k):
    run(k, call_turns(3), have=["calls"], plan="fff")
    assert [e for _, e in fires(k)] == [75] * 3
    assert "path calls" not in verbs(k), "only a refusal for want of a box asks for it"
    assert k.texts() == [ALERT3]


def test_a_room_turn_never_makes_the_calls_box_and_still_speaks(k):
    run(k, [turn(10 * i, "Hello.", seq=i) for i in (1, 2, 3)],
        env={"EARS_FAKE_MESSAGE_UNDELIVERABLE": "heard+room@host1", "EARS_FAKE_MESSAGE_NO_SETUP": "1"})
    assert [v for v in verbs(k) if not v.startswith("send")] == []
    assert k.texts() == [ALERT3]
