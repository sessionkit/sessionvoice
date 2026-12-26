"""``mouth say --over``: the mark that lets sessionmail's pager end the turn.

An accepted say leaves ``<session dir>/turn/over`` (JSON ``utt``, ``at_ns``);
a refused or failed one leaves none. No session, no ``session`` or no dir:
one line on stderr, and the say still exits 0. The CLI is driven with
``spawn=False`` so no player starts.
"""
from __future__ import annotations

import json
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mouth import __main__ as cli
from mouth import over
from tests import env_fence

SID = "s-over-1"


@pytest.fixture
def box(tmp_path, monkeypatch):
    d, logs = tmp_path / "mouth", tmp_path / "logs"
    monkeypatch.setenv("MOUTH_DIR", str(d))
    monkeypatch.setenv("MOUTH_LOG_DIR", str(logs))
    monkeypatch.setenv("VOICEMODE_AGENT", "ivy")
    monkeypatch.setenv("VOICEMODE_SESSION_ID", "s-voicemode")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    for k in ("MOUTH_SETTINGS", "MOUTH_MAILBOX", "MOUTH_MAIL_LOG"):
        env_fence.delenv(monkeypatch, k)
    real = cli.say
    monkeypatch.setattr(cli, "say", lambda text, **kw: real(text, spawn=False, **kw))
    sessions = tmp_path / "sessions"
    sdir = sessions / SID
    sdir.mkdir(parents=True)
    calls = tmp_path / "session-calls"
    exe = tmp_path / "session"
    exe.write_text(
        "#!/bin/sh\n"
        f"echo \"$@\" >> '{calls}'\n"
        "if [ \"$1\" = path ] && [ \"$2\" = sessions ]; then\n"
        f"  echo '{sessions}'/\"$3\"\n"
        "  exit 0\n"
        "fi\n"
        "echo '{}'\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("MOUTH_SESSION_BIN", str(exe))
    return SimpleNamespace(d=d, sdir=sdir, mark=sdir / "turn" / "over", calls=calls, exe=exe)


def say(capsys, *args) -> tuple[int, str, str]:
    rc = cli.main(["say", "--device", "null", "--backend", "silence", *args])
    out, err = capsys.readouterr()
    return rc, out, err


def queued(box) -> list[Path]:
    new = box.d / "box" / "new"
    return sorted(new.iterdir()) if new.exists() else []


# -- an accepted say leaves the mark ----------------------------------------

def test_an_accepted_say_leaves_the_mark_with_its_utt_and_a_fresh_clock(box, capsys):
    before = time.time_ns()
    rc, out, err = say(capsys, "--over", "that is all")
    after = time.time_ns()
    assert rc == 0 and err == ""
    mark = json.loads(box.mark.read_text())
    assert set(mark) == {"utt", "at_ns"}
    assert mark["utt"] == out.strip()
    assert isinstance(mark["at_ns"], int) and before <= mark["at_ns"] <= after
    assert len(queued(box)) == 1


def test_the_mark_names_the_claude_session_not_the_voicemode_one(box, capsys):
    say(capsys, "--over", "hi")
    assert f"path sessions {SID}" in box.calls.read_text()
    assert box.mark.exists()


def test_the_turn_dir_is_private_and_git_ignored_and_no_temp_file_is_left(box, capsys):
    say(capsys, "--over", "hi")
    turn = box.mark.parent
    assert stat.S_IMODE(turn.stat().st_mode) == 0o700
    assert (turn / ".gitignore").read_text() == "*\n"
    assert stat.S_IMODE(box.mark.stat().st_mode) == 0o600
    assert sorted(p.name for p in turn.iterdir()) == [".gitignore", "over"]


def test_a_second_say_replaces_the_mark(box, capsys):
    say(capsys, "--over", "one")
    first = json.loads(box.mark.read_text())
    _, out, _ = say(capsys, "--over", "two")
    second = json.loads(box.mark.read_text())
    assert second["utt"] == out.strip() != first["utt"]
    assert second["at_ns"] > first["at_ns"]


def test_a_say_without_over_leaves_no_mark(box, capsys):
    rc, _, _ = say(capsys, "plain")
    assert rc == 0
    assert not box.mark.parent.exists()


# -- a refused or failed say leaves none -------------------------------------

def test_a_line_over_the_cap_is_refused_and_leaves_no_mark(box, capsys):
    rc, out, err = say(capsys, "--over", "x" * 301)
    assert rc == 2 and out == "" and "over 300 characters" in err
    assert not box.mark.exists() and queued(box) == []


def test_a_bad_value_is_refused_and_leaves_no_mark(box, capsys):
    rc, _, _ = say(capsys, "--over", "--volume", "loud", "hi")
    assert rc == 2
    assert not box.mark.exists()


def test_a_device_that_cannot_play_leaves_no_mark(box, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_can_play", lambda device: False)
    rc, _, _ = say(capsys, "--over", "hi")
    assert rc == 1
    assert not box.mark.exists()


def test_a_waited_line_that_did_not_end_done_leaves_no_mark(box, capsys, monkeypatch):
    monkeypatch.setattr(cli, "say", lambda text, **kw: {"utt": "u-1", "reason": "expired"})
    rc, _, _ = say(capsys, "--over", "--wait", "hi")
    assert rc == 1
    assert not box.mark.exists()


def test_a_waited_line_said_to_the_end_leaves_the_mark(box, capsys, monkeypatch):
    monkeypatch.setattr(cli, "say", lambda text, **kw: {"utt": "u-2", "reason": "done"})
    rc, _, _ = say(capsys, "--over", "--wait", "hi")
    assert rc == 0
    assert json.loads(box.mark.read_text())["utt"] == "u-2"


# -- no session, no dir: one line, exit 0 ------------------------------------

def _one_line(err: str) -> str:
    lines = err.strip().splitlines()
    assert len(lines) == 1, err
    assert lines[0].startswith(over.NO_MARK)
    return lines[0]


def test_no_session_id_says_one_line_and_still_exits_0(box, capsys, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    rc, out, err = say(capsys, "--over", "hi")
    assert rc == 0 and out.strip()
    assert "no session id" in _one_line(err)
    assert len(queued(box)) == 1


def test_a_blank_session_id_counts_as_none(box, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "  ")
    monkeypatch.setenv("CLAUDE_SESSION_ID", "s-older-name")
    say(capsys, "--over", "hi")
    assert "path sessions s-older-name" in box.calls.read_text()


def test_no_session_command_says_one_line_and_still_exits_0(box, capsys, monkeypatch):
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    rc, _, err = say(capsys, "--over", "hi")
    assert rc == 0
    assert "no `session` command" in _one_line(err)
    assert not box.mark.exists()


def test_a_session_dir_that_is_not_there_is_never_made(box, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-gone")
    rc, _, err = say(capsys, "--over", "hi")
    assert rc == 0
    assert "is not there" in _one_line(err)
    assert not (box.sdir.parent / "s-gone").exists()


def test_a_session_command_that_fails_says_one_line(box, capsys, monkeypatch):
    box.exe.write_text("#!/bin/sh\nexit 3\n")
    rc, _, err = say(capsys, "--over", "hi")
    assert rc == 0
    assert "exit 3" in _one_line(err)


def test_a_relative_dir_from_session_is_refused(box, capsys, monkeypatch):
    monkeypatch.chdir(box.sdir.parent.parent)   # where the relative path WOULD resolve
    box.exe.write_text(f"#!/bin/sh\necho sessions/{SID}\n")
    rc, _, err = say(capsys, "--over", "hi")
    assert rc == 0
    assert "is not there" in _one_line(err)
    assert not box.mark.exists()


def test_a_session_that_fails_is_not_believed_even_with_one_line(box, capsys):
    box.exe.write_text(f"#!/bin/sh\necho '{box.sdir}'\nexit 1\n")
    rc, _, err = say(capsys, "--over", "hi")
    assert rc == 0
    assert "exit 1" in _one_line(err)
    assert not box.mark.exists()


def test_a_turn_dir_already_there_is_made_private(box, capsys):
    turn = box.sdir / "turn"
    turn.mkdir(mode=0o755)
    turn.chmod(0o755)
    say(capsys, "--over", "hi")
    assert stat.S_IMODE(turn.stat().st_mode) == 0o700
    assert box.mark.exists()


def test_a_write_that_fails_says_one_line_and_still_exits_0(box, capsys):
    (box.sdir / "turn").write_text("not a dir")
    rc, _, err = say(capsys, "--over", "hi")
    assert rc == 0
    _one_line(err)
    assert (box.sdir / "turn").read_text() == "not a dir"


# -- the help says how to chain it -------------------------------------------

def test_the_help_names_over_and_says_join_with_and_and(capsys):
    with pytest.raises(SystemExit):
        cli.main(["say", "-h"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--over" in out and "&&" in out and "never a pipe" in out
