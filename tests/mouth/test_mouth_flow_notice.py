"""The per-line flow notice: a line's sender is told how it played and flowed.

The user's ask ("off by default, but that'll be good for while we're
training"), cut down to "send the flow record".
``flow_notice`` (``$MOUTH_FLOW_NOTICE``, the cascade, the host file; off by default)
rides on a line as ``flow_notice: true``. Its said row, played in full, then sends
``notice.flowed``: ``Mouth-Notice: flow``, ``Priority: non-urgent``, the ``flow``
record in the body. A cut line's drop notice carries the record as one more line.
Off, nothing changes.

No sound, no music, no MTA: the silence backend on the null device, and the conftest's
recording ``message send`` (``fixtures/fake_sendmail.py``), which "delivers" into the
fenced ``$HOME/.mail/agents/<local part>/new``. A placed line over real music is in
test_mouth_flow.py.
"""

from __future__ import annotations

import email
import email.policy
import json
import os
import socket
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import mouth
from mouth import notice, player, voices
from tests import env_fence
from tests._anchor import ANCHOR

HOST = socket.gethostname().split(".")[0].lower()
DRAIN_S = 60.0   # a guard, never a bound: how long a helper waits for queued notices
TEXT = "The build is *green*, ship it."
MAIL_ID = f"<{int(ANCHOR.timestamp())}.1.2@hub>"   # a mailed line's Message-ID

#: a placed line's record, as player._flow_place writes it to the heard log
PLACED = {"hold": "bar", "word": "green", "onset_s": 0.698, "onset_from": "rise 300-3000 Hz",
          "locate_s": 0.222, "song": "song.wav", "bar": 84, "beat": 1, "downbeat_s": 210.5099,
          "start_frame": 5035486, "stress_frame": 5052238, "waited_s": 0.775, "moved": None}
AT_ONCE = {"hold": "none", "why": "the stamps do not fit the render: the stamps have 0 words, "
                                  "the line 3", "locate_s": 0.21}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A CLI caller: agent ivy, session s-test, a host file in tmp. No box until made."""
    d, logs, q = tmp_path / "mouth", tmp_path / "logs", tmp_path / "queue"
    for sub in ("new", "cur", "tmp"):
        (q / sub).mkdir(parents=True)
    monkeypatch.setenv("MOUTH_DIR", str(d))
    monkeypatch.setenv("MOUTH_MAILBOX", str(q))
    monkeypatch.setenv("MOUTH_LOG_DIR", str(logs))
    monkeypatch.setenv("MOUTH_BACKEND", "silence")
    monkeypatch.setenv("MOUTH_DEVICE", "null")
    monkeypatch.setenv("MOUTH_IDLE_S", "1")
    monkeypatch.setenv("MOUTH_RESUME_S", "0")
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "mouth.json"))
    monkeypatch.setenv("VOICEMODE_AGENT", "ivy")
    monkeypatch.setenv("VOICEMODE_SESSION_ID", "s-test")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    env_fence.delenv(monkeypatch, "MOUTH_MAIL_ALLOW")
    agents = Path(os.environ["MOUTH_FAKE_MAIL_ROOT"])
    return SimpleNamespace(d=d, logs=logs, agents=agents, settings=tmp_path / "mouth.json")


def host_file(env, **kv) -> None:
    env.settings.write_text(json.dumps(kv))


def mkbox(env, name: str) -> Path:
    b = env.agents / name
    for sub in ("new", "cur", "tmp"):
        (b / sub).mkdir(parents=True, exist_ok=True)
    return b


def say(text, **kw) -> dict:
    kw.setdefault("device", "null")
    kw.setdefault("backend", "silence")
    return mouth.say(text, spawn=False, **kw)


def run_player(d: Path, idle: float = 0.3) -> threading.Thread:
    """The player on a thread, which ends once the player has and its notices are sent."""
    def serve() -> None:
        try:
            player.serve(d=d, idle_exit_s=idle)
        finally:
            notice.drain(DRAIN_S)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return t


def said(logs: Path) -> dict:
    """The said rows by utt, each with ``end``: the row's ``notice`` when decided at once,
    else the outcome its ``event: notice`` row records."""
    rs = [json.loads(x) for f in sorted(Path(logs).glob("heard_*.jsonl"))
          for x in f.read_text().splitlines()]
    ended = {r["utt"]: r["outcome"] for r in rs
             if r["kind"] == "event" and r.get("event") == "notice"}
    out = {}
    for r in rs:
        if r["kind"] == "said":
            n = r.get("notice")
            out[r["utt"]] = {**r, "end": ended.get(r["utt"]) if str(n or "").startswith(
                "pending ") else n}
    return out


def mails(env, name: str) -> list:
    new = env.agents / name / "new"
    if not new.is_dir():
        return []
    return [email.message_from_bytes(p.read_bytes(), policy=email.policy.default)
            for p in sorted(new.iterdir())]


def line_item(env, **kw) -> dict:
    """A line as say() leaves it, its caller having turned the notice on from its seat."""
    return {"utt": "a1b2c3d4e5f6", "text": TEXT, "agent": "ivy", "session": "s-test",
            "device": "null", "log_dir": str(env.logs), "requested_t": ANCHOR.timestamp(),
            "flow_notice": True, "flow_notice_from": "seat", **kw}


def played(flow_rec=None) -> dict:
    """A said row's fields for a line played in full."""
    f = {"reason": "done", "cut": False, "played_s": 1.475, "device": "null"}
    return {**f, "flow": flow_rec} if flow_rec is not None else f


def flowed_now(env, item: dict, fields: dict):
    """``notice.flowed``, sent: the one mail it put in s-test's box."""
    assert notice.flowed(item, fields) == f"pending s-test@{HOST}"
    assert notice.drain(DRAIN_S)
    got = mails(env, "s-test")
    assert len(got) == 1, [m["Subject"] for m in got]
    return got[0]


# -- the setting ----------------------------------------------------------------------

def test_off_by_default_a_line_carries_nothing_and_its_sender_gets_nothing(env):
    mkbox(env, "s-test")
    item = say("hello there")
    assert "flow_notice" not in item and "flow_notice_from" not in item
    run_player(env.d).join(10)
    r = said(env.logs)[item["utt"]]
    assert r["reason"] == "done" and not r["cut"] and r.get("notice") is None
    assert mails(env, "s-test") == []


def test_the_host_file_turns_it_on_and_a_line_played_in_full_is_told(env):
    host_file(env, flow_notice=True)
    mkbox(env, "s-test")
    item = say("hello there")
    assert (item["flow_notice"], item["flow_notice_from"]) == (True, "settings")
    run_player(env.d).join(10)
    got = mails(env, "s-test")
    assert len(got) == 1
    m = got[0]
    assert m["Subject"] == 'played, no music: "hello there"'
    assert (m["Mouth-Notice"], m["Priority"], m["Mouth-Utt"]) == ("flow", "non-urgent", item["utt"])
    assert m["Auto-Submitted"] == "auto-generated"
    body = m.get_content()
    assert body.startswith("Your line played in full. No music was playing, so it was not "
                           "held for a beat.\nwhat:   hello there\n"), body
    assert "flow:" not in body   # no music: no record
    assert "Sent because flow_notice is on (from settings); it is off by default." in body
    assert said(env.logs)[item["utt"]]["end"] == f"sent s-test@{HOST}"


@pytest.mark.parametrize("value, on", [("1", True), ("on", True), ("off", False), ("0", False)])
def test_the_callers_variable_beats_the_host_file(env, monkeypatch, value, on):
    host_file(env, flow_notice=not on)
    monkeypatch.setenv("MOUTH_FLOW_NOTICE", value)
    item = say("hello there")
    assert item.get("flow_notice") is (True if on else None)
    assert item.get("flow_notice_from") == ("env" if on else None)


def test_the_cascade_beats_the_host_file_and_a_bad_value_is_skipped(env):
    host_file(env, flow_notice=False)
    item = say("hello there", cascaded={"flow_notice": (True, "seat")})
    assert (item["flow_notice"], item["flow_notice_from"]) == (True, "seat")
    assert voices.flow_notice_setting(cascaded={"flow_notice": ("yes", "seat")}) == (False, "settings")
    host_file(env, flow_notice="yes")   # not a boolean: skipped, and the built-in answers
    assert voices.flow_notice_setting() == (False, "builtin")


def test_a_replay_a_resume_and_an_alert_line_read_none(env, monkeypatch):
    monkeypatch.setenv("MOUTH_FLOW_NOTICE", "1")
    assert "flow_notice" not in say("hello there", extra={"again_of": "a1b2c3d4e5f6"})
    assert "flow_notice" not in say("hello there", extra={"resume_of": "a1b2c3d4e5f6"})
    assert "flow_notice" not in say("hello there", alert=True)


# -- what the notice says -----------------------------------------------------------

def test_a_placed_line_names_its_bar_its_wait_and_its_song(env):
    mkbox(env, "s-test")
    m = flowed_now(env, line_item(env), played(PLACED))
    assert m["Subject"] == 'bar 84, held 0.78s: "The build is *green*, ship it."'
    assert (m["Mouth-Notice"], m["Priority"]) == ("flow", "non-urgent")
    body = m.get_content()
    assert body.startswith('Your line played in full. It was held 0.775 s for bar 84 beat 1 of '
                           'song.wav, with "green" on the downbeat.\n'), body
    assert f"\nflow:   {json.dumps(PLACED)}\n" in body   # the record as the heard log has it
    assert "(from seat)" in body


def test_a_line_spoken_at_once_over_music_says_why(env):
    mkbox(env, "s-test")
    m = flowed_now(env, line_item(env), played(AT_ONCE))
    assert m["Subject"] == 'spoken at once: "The build is *green*, ship it."'
    body = m.get_content()
    assert body.startswith("Your line played in full. Music was playing, but it was spoken at "
                           "once, off the beat: the stamps do not fit the render: the stamps "
                           "have 0 words, the line 3.\n"), body
    assert f"\nflow:   {json.dumps(AT_ONCE)}\n" in body


def test_a_mailed_line_is_told_in_a_reply_to_its_sender(env):
    mkbox(env, "s-test")
    mkbox(env, "tess")
    item = line_item(env, notice_to=f"tess@{HOST}", mail_id=MAIL_ID)
    assert notice.flowed(item, played(PLACED)) == f"pending tess@{HOST}"
    assert notice.drain(DRAIN_S)
    [m] = mails(env, "tess")
    assert m["In-Reply-To"] == MAIL_ID and m["Auto-Submitted"] == "auto-replied"
    assert mails(env, "s-test") == []


def test_the_notice_switch_silences_it_like_any_notice(env, monkeypatch):
    mkbox(env, "s-test")
    monkeypatch.setenv("MOUTH_NOTICE", "off")
    assert notice.flowed(line_item(env), played(PLACED)) == "none: off"
    assert notice.drain(DRAIN_S) and mails(env, "s-test") == []


def test_a_cut_line_carries_its_flow_record_only_when_its_caller_asked(env):
    rec = {"reason": "stop", "cut": True, "played_s": 0.5, "cut_at_s": 0.5,
           "text_played_est": "The build", "device": "null", "flow": PLACED}
    asked = notice.body(line_item(env), rec).splitlines()
    plain = notice.body({k: v for k, v in line_item(env).items()
                         if not k.startswith("flow_notice")}, rec).splitlines()
    record = f"flow:   {json.dumps(PLACED)}"
    assert record in asked and not any(x.startswith("flow:") for x in plain)
    # the record is the one line added: the rest is today's notice (its clock aside)
    assert [x for x in asked if x != record and not x.startswith("utt ")] == \
        [x for x in plain if not x.startswith("utt ")]
