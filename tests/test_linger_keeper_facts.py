"""The keeper's linger facts: "stand by" in Ears-Rule, and Ears-Said-Asked / Ears-Said-Id."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "keeper" / "ears-mail.py"
D = "D"
SID_A = "5e1d2c3b-4a59-4f68-8a7b-9c0d1e2f3a4b"
SID_B = "0a3f9c2e-5d41-4e7b-9f10-2b6c8d4e1a77"


@pytest.fixture(scope="module")
def em():
    spec = importlib.util.spec_from_file_location("ears_mail_linger_facts", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def rules(em):
    return em.rules_of({"seats": {"tess": {}, "ivy": {}}}, ())


def rule(em, rules, text):
    return em.rule_header(em.call_hits(text, rules), D)


@pytest.mark.parametrize("text", ["Tess, stand by", "hey Tess, stand by", "stand by, Tess",
                                  "Hey Tess, stand-by please"])
def test_standby_to_a_seat_is_no_call(em, rules, text):
    assert rule(em, rules, text) == "tess@D=standby"


def test_standby_in_verdicts_is_no_call(em, rules):
    rec = {"kind": "turn", "text": "hey Tess, stand by", "ts": "2030-06-09T01:00:10+10:00"}
    assert em.verdicts(rec, rules, em.Room()) == {"tess": "standby"}


def test_everyone_standby_is_one_entry(em, rules):
    assert rule(em, rules, "hey everyone, stand by") == "everyone=standby"


def test_standby_with_no_name_gives_nothing(em, rules):
    assert rule(em, rules, "stand by") == ""


def test_a_call_is_still_a_call(em, rules):
    assert rule(em, rules, "hey Tess") == "tess@D=call"
    assert rule(em, rules, "hey everyone") == "everyone=everyone"


def test_standby_beside_the_name_keeps_the_other_seats_call(em, rules):
    both = {"tess": "standby", "ivy": "call"}
    assert em.call_hits("Tess, stand by. Hey Ivy, are you there?", rules) == both
    assert em.call_hits("hey Ivy, what's up? Tess, stand by", rules) == both
    assert em.call_hits("hey Ivy, go on", rules) == {"ivy": "call"}


def test_standby_not_beside_the_name_is_no_standby(em, rules):
    assert em.call_hits("Tess, can you stand by", rules) == {}
    assert em.call_hits("hey Tess, can you stand by", rules) == {"tess": "call"}
    assert em.call_hits("Tess and Ivy, stand by", rules) == {"ivy": "standby"}
    assert em.call_hits("Tess. Stand by me is a song", rules) == {}


@pytest.mark.parametrize("text", ["Tess, please stand by", "Tess standby", "Tess stand by",
                                  "stand by Tess"])
def test_standby_forms(em, rules, text):
    assert rule(em, rules, text) == "tess@D=standby"


@pytest.mark.parametrize("text", ["everyone, stand by", "hey everyone, stand by",
                                  "stand by, everyone"])
def test_everyone_standby_forms(em, rules, text):
    assert rule(em, rules, text) == "everyone=standby"


def test_everyone_with_a_stand_by_elsewhere_is_everyone(em, rules):
    assert rule(em, rules, "hey everyone, I will stand by the door") == "everyone=everyone"


def test_everyone_standby_keeps_a_named_call(em, rules):
    hits = em.call_hits("hey everyone, stand by. Hey Ivy, are you there?", rules)
    assert hits == {"tess": "everyone-standby", "ivy": "call"}


def test_everyone_off_has_no_everyone_standby(em):
    r = em.rules_of({"seats": {"tess": {"everyone": False}}}, ())
    assert r["tess"]["_everyone_standby"] is None
    assert em.call_hits("everyone, stand by", r) == {}


def test_standby_beside_the_name_in_verdicts(em, rules):
    rec = {"kind": "turn", "text": "Tess, stand by. Hey Ivy, are you there?",
           "ts": "2030-06-09T01:00:10+10:00"}
    assert em.verdicts(rec, rules, em.Room()) == {"tess": "standby", "ivy": "call"}


def said_row(ts, session, **kw):
    return {"kind": "said", "utt": kw.pop("utt", ts), "agent": "ivy", "ts": ts,
            "session": session, "played_s": 1.0, **kw}


def room_of(em, rows):
    room = em.Room()
    for r in rows:
        room.note(r)
    return room


T1 = "2030-06-09T01:00:10.000+10:00"
T2 = "2030-06-09T01:00:20.000+10:00"


def at_of(em, ts, plus):
    return em._t({"ts": ts}) + plus


def test_said_headers_three_strings_same_sessions(em):
    room = room_of(em, [
        said_row(T1, SID_A, requested_ts="2030-06-09T00:59:58.000+10:00", mail_id="<a1@hub>"),
        said_row(T2, SID_B, requested_ts="2030-06-09T01:00:05.5+10:00", mail_id="<b1@hub>"),
    ])
    said, asked, ids = em.said_headers(room, at_of(em, T2, 5), D)
    assert said == f"{SID_B}@D={T2}, {SID_A}@D={T1}"
    assert asked == (f"{SID_B}@D=2030-06-09T01:00:05.5+10:00, "
                     f"{SID_A}@D=2030-06-09T00:59:58.000+10:00")
    assert ids == f"{SID_B}@D=<b1@hub>, {SID_A}@D=<a1@hub>"
    assert em.said_header(room, at_of(em, T2, 5), D) == said


def test_a_row_with_no_mail_id_is_in_said_not_in_id(em):
    room = room_of(em, [
        said_row(T1, SID_A, requested_ts="2030-06-09T00:59:58+10:00"),
        said_row(T2, SID_B, requested_ts="2030-06-09T01:00:05+10:00", mail_id="<b1@hub>"),
    ])
    said, asked, ids = em.said_headers(room, at_of(em, T2, 5), D)
    assert SID_A in said and SID_A in asked
    assert ids == f"{SID_B}@D=<b1@hub>"


def test_a_bad_value_leaves_only_its_own_header(em):
    room = room_of(em, [said_row(T1, SID_A, requested_ts="a b", mail_id="<x=y@hub>")])
    said, asked, ids = em.said_headers(room, at_of(em, T1, 5), D)
    assert said == f"{SID_A}@D={T1}"
    assert (asked, ids) == ("", "")


def test_spoken_entry(em):
    row = said_row(T1, SID_A, requested_ts="r", mail_id="m")
    assert em.spoken_entry(row) == (em._t(row), T1, SID_A, "normal", 1.0, "r", "m")
    assert em.spoken_entry(dict(row, lane="file")) is None
    assert em.spoken_entry(row, lane="file") is None
    assert em.spoken_entry(dict(row, ts=None)) is None


REC = {"kind": "turn", "text": "Right.", "ts": T2, "seq": 7, "source": "mic",
       "device": "MacBook Pro Microphone"}


def test_mail_for_puts_the_two_new_headers_right_after_said(em):
    m = em.mail_for(REC, ["heard+room"], {}, rule="", said="S", asked="A", said_id="I")
    keys = list(m["headers"])
    i = keys.index("Ears-Said")
    assert keys[i:i + 3] == ["Ears-Said", "Ears-Said-Asked", "Ears-Said-Id"]
    assert (m["headers"]["Ears-Said-Asked"], m["headers"]["Ears-Said-Id"]) == ("A", "I")


def test_mail_for_leaves_each_out_when_empty(em):
    m = em.mail_for(REC, ["heard+room"], {}, rule="", said="S", asked="", said_id="I")
    assert "Ears-Said-Asked" not in m["headers"] and m["headers"]["Ears-Said-Id"] == "I"
    m = em.mail_for(REC, ["heard+room"], {}, rule="", said="S", asked="A")
    assert "Ears-Said-Id" not in m["headers"] and m["headers"]["Ears-Said-Asked"] == "A"


def test_standby_mails_no_turn_to_the_seat_in_the_seats_path():
    # --to seats mails a turn To each seat it is for, and the pager's `wake to:$me`
    # would wake it: a seat told to stand by gets no mail; another seat's call still goes
    from tests import test_ears_mail as tem
    m = tem.run([tem.turn(1, "Ivy, stand by. Hey Vera, are you there?", seq=1)])
    assert tem.who(m) == [(1, ["vera"], "vera=call")]
    assert tem.run([tem.turn(1, "Ivy, stand by", seq=1)]) == []
