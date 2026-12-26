"""``mail_to``: a seat whose mouth is another user's mails each line there.

The fake ``message send`` is the conftest's (``fixtures/fake_sendmail.py``): it logs each
call to ``$MOUTH_FAKE_MAIL_ROOT/.sendmail.jsonl`` and writes the mail to
``<local part>/new/``.
"""

from __future__ import annotations

import email
import email.policy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import mouth
from mouth import box, remote

HOST = "kinbox"
ADDR = f"mouth@{HOST}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A caller with no mouth of its own settings: a mouth dir that does not exist yet."""
    d = tmp_path / "mouth"
    monkeypatch.setenv("MOUTH_DIR", str(d))
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("MOUTH_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("TM_AGENT_ADDRESS", "kin")
    monkeypatch.setenv("SESSIONMAIL_HOST", HOST)
    for k in ("MOUTH_BACKEND", "MOUTH_PAN"):
        monkeypatch.delenv(k, raising=False)
    root = Path(os.environ["MOUTH_FAKE_MAIL_ROOT"])
    return SimpleNamespace(d=d, root=root, tmp=tmp_path, settings=tmp_path / "settings.json")


@pytest.fixture
def to(env, monkeypatch):
    monkeypatch.setenv("MOUTH_MAIL_TO", ADDR)
    return env


def sends(env) -> list:
    log = env.root / ".sendmail.jsonl"
    return [json.loads(x)["argv"] for x in log.read_text().splitlines()] if log.exists() else []


def mail_file(env) -> Path:
    (p,) = (env.root / "mouth" / "new").iterdir()
    return p


def mail(env):
    return email.message_from_bytes(mail_file(env).read_bytes(), policy=email.policy.default)


def forbid(monkeypatch) -> list:
    """Every way to queue or play here, made to fail; the calls it saw."""
    seen: list = []

    def refuse(name):
        def f(*a, **kw):
            seen.append(name)
            raise AssertionError(f"{name} was called")
        return f

    monkeypatch.setattr(mouth, "ensure_player", refuse("ensure_player"))
    monkeypatch.setattr(box, "drop", refuse("drop"))
    monkeypatch.setattr(box, "box_dir", refuse("box_dir"))
    monkeypatch.setattr(box, "live_box", refuse("live_box"))

    real = subprocess.Popen

    def popen(argv, *a, **kw):   # subprocess.run goes through Popen: only a player is refused
        if "serve" in argv:
            refuse("Popen")()
        return real(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", popen)
    return seen


# -- the send ----------------------------------------------------------------------

def test_a_line_is_mailed_and_nothing_is_queued_or_played_here(to, monkeypatch):
    seen = forbid(monkeypatch)
    item = mouth.say("Hello from kin")
    (argv,) = sends(to)
    assert argv[:2] == ["send", ADDR] and "--raw" in argv
    assert argv[argv.index("-s") + 1] == "Hello from kin"
    m = mail(to)
    assert m.get_content() == "Hello from kin\n"
    assert item["utt"] and m["X-Mouth-Utt"] == item["utt"]
    assert item["mail_id"] == str(m["Message-ID"]) and item["mailed_to"] == ADDR
    assert not to.d.exists() and not seen


def test_the_settings_file_names_the_mouth_and_the_env_beats_it(env, monkeypatch):
    env.settings.write_text(json.dumps({"mail_to": f"  filed@{HOST} "}))
    assert mouth.say("by the file")["mailed_to"] == f"filed@{HOST}"
    monkeypatch.setenv("MOUTH_MAIL_TO", f" {ADDR} ")
    assert mouth.say("by the env")["mailed_to"] == ADDR
    assert [a[1] for a in sends(env)] == [f"filed@{HOST}", ADDR]


def test_an_empty_variable_switches_it_off(env, monkeypatch):
    env.settings.write_text(json.dumps({"mail_to": ADDR}))
    monkeypatch.setenv("MOUTH_MAIL_TO", "")
    assert remote.mail_to() is None
    item = mouth.say("stay here", spawn=False)
    assert "mailed_to" not in item and not sends(env)
    assert len(list((env.d / "box" / "new").iterdir())) == 1


def test_with_no_mail_to_a_line_drops_here_as_before(env):
    item = mouth.say("stay here", spawn=False)
    assert "mailed_to" not in item and not sends(env)
    (p,) = (env.d / "box" / "new").iterdir()
    assert box.read(p, env.d)["utt"] == item["utt"]


# -- what the owner's mouth reads ---------------------------------------------------

def owner_reads(env, monkeypatch) -> dict:
    """The mail as the owner's mouth reads it: its own dir, no mail_to, no device."""
    monkeypatch.delenv("MOUTH_MAIL_TO")
    monkeypatch.delenv("MOUTH_DEVICE", raising=False)
    return box.read(mail_file(env), env.tmp / "owner")


def test_round_trip_keeps_the_lines_own_asks(to, monkeypatch):
    item = mouth.say("Dinner is ready", voice="bob", priority="next", hold="turn-end",
                     interest="low", expires_s=90, device="null", barge_words=3)
    m = mail(to)
    assert m["X-Mouth-Device"] == "null"
    got = owner_reads(to, monkeypatch)
    assert got["text"] == "Dinner is ready" and got["utt"] == item["utt"]
    assert got["voice"] == "bob" and got["device"] == "null"
    assert got["priority"] == "next" and got["hold"] == "turn-end"
    assert got["interest"] == "low" and got["expires_s"] == 90
    assert got["barge_words"] == 3   # an extra


def test_what_was_not_asked_is_left_to_the_owner(to, monkeypatch):
    monkeypatch.setenv("MOUTH_DEVICE", "airpods")   # the caller's env is not an ask
    mouth.say("plain")
    m = mail(to)
    for h in ("X-Mouth-Voice", "X-Mouth-Device", "X-Mouth-Backend", "X-Mouth-Log-Dir",
              "X-Mouth-Mail-Log"):
        assert h not in m, h
    extra = json.loads(str(m["X-Mouth-Extra"] or "{}"))
    assert not {"device_from", "mail_log", "log_root"} & set(extra), extra


def test_a_voice_from_a_setting_and_a_backend_flag_ride(to):
    to.settings.write_text(json.dumps({"voice": "alice"}))
    mouth.say("set voice", backend="silence")
    m = mail(to)
    assert m["X-Mouth-Voice"] == "alice" and m["X-Mouth-Backend"] == "silence"


def test_the_session_header_is_left_to_send(to, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "f007adea")
    item = mouth.say("from a session")
    assert item["session"] == "f007adea" and item["mailed_to"] == ADDR
    (argv,) = sends(to)
    assert not [a for a in argv if a.lower().startswith("x-session-from")], argv


def test_a_reply_threads_the_mail(to):
    mouth.say("yes", in_reply_to=f"<q1@{HOST}>")
    (argv,) = sends(to)
    assert argv[argv.index("-r") + 1] == f"<q1@{HOST}>"


# -- refused, and failed ------------------------------------------------------------

@pytest.mark.parametrize("kw, why", [
    ({"wait": True}, "--wait needs the mouth"),
    ({"log_dir": "LOGS"}, "--log-dir needs the mouth"),
    ({"backend": "file", "extra": {"file": "/x.wav"}}, "a play or a cue needs the mouth"),
    ({"extra": {"resume_of": "x"}}, "a resume or a say-again needs the mouth"),
    ({"extra": {"again_of": "x"}}, "a resume or a say-again needs the mouth"),
])
def test_what_needs_a_player_here_is_refused_before_any_send(to, kw, why):
    if kw.get("log_dir"):
        kw = {"log_dir": to.tmp / "logs"}   # under the log root: refused for mail_to alone
    with pytest.raises(ValueError, match=why) as e:
        mouth.say("no", spawn=False, timeout=0.1, **kw)
    assert ADDR in str(e.value)
    assert not sends(to) and not to.d.exists()


@pytest.mark.parametrize("bad", ["not an address", "mouth", "<mouth@h>", "a@b@c", "@h", "a@"])
def test_a_value_that_is_no_address_is_refused(env, monkeypatch, bad):
    monkeypatch.setenv("MOUTH_MAIL_TO", bad)
    with pytest.raises(ValueError, match="is not a plain address"):
        mouth.say("no", spawn=False)
    assert not sends(env) and not env.d.exists()
    assert mouth.ensure_player(env.d) is False and not env.d.exists()


def test_a_failed_send_is_refused_and_nothing_is_dropped_here(to, monkeypatch):
    monkeypatch.setenv("MOUTH_FAKE_SENDMAIL_EXIT", "3")
    seen = forbid(monkeypatch)
    with pytest.raises(ValueError) as e:
        mouth.say("lost")
    assert str(e.value) == (f"mouth: line not mailed to {ADDR}: "
                            "mta: fake message: told to fail")
    assert len(sends(to)) == 1 and not to.d.exists() and not seen


def test_ensure_player_starts_nothing(to, monkeypatch):
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: started.append(a))
    assert mouth.ensure_player(to.d) is False
    assert not started and not to.d.exists()


# -- the CLI ------------------------------------------------------------------------

def cli(*argv) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "mouth", *argv], capture_output=True, text=True,
                          timeout=60, check=False)


def test_cli_say_mails_and_asks_nothing_of_this_hosts_audio(to, monkeypatch):
    # a device this host cannot be asked about: _can_play would refuse with no audio
    blocker = to.tmp / "stub"
    blocker.mkdir()
    (blocker / "sounddevice.py").write_text("raise OSError('PortAudio library not found')\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(blocker), *sys.path]))
    p = cli("say", "hi")
    assert p.returncode == 0, p.stderr
    (argv,) = sends(to)
    assert argv[1] == ADDR
    assert p.stdout.strip() == str(mail(to)["X-Mouth-Utt"])


@pytest.mark.parametrize("argv", [("serve", "--idle", "1"), ("mail", "--once")])
def test_cli_runs_no_player(to, argv):
    p = cli(*argv)
    assert p.returncode == 2, p.stderr
    assert p.stderr.strip() == f"mouth: this user's mouth is {ADDR} (mail_to): no player here"
    assert not to.d.exists()
