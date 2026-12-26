"""Slice 3: barge_permit gates scopes and harder-to-cut flags. Temp HOME; no audio."""
from __future__ import annotations

import json

import pytest

from mouth import __main__ as cli
from mouth import bargeswitch, duckswitch, flowswitch, output, permit, sender
from tests import env_fence


@pytest.fixture
def d(tmp_path, monkeypatch):
    m = tmp_path / "mouth"
    m.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(m))
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "mouth.json"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    for v in sender.IDENTITY_VARS:
        env_fence.delenv(monkeypatch, v)
    monkeypatch.setattr(output, "output_names", lambda rescan=True: ["B1"])
    monkeypatch.setattr(sender, "_login", lambda: "user")
    monkeypatch.setattr(output, "open_calls", lambda: [(3, "bot", "/s3")])
    monkeypatch.setattr(output, "find_call", lambda name: (int(name.split(":")[1]), "/s"))
    return m


def conf(tmp_path, **kw):
    (tmp_path / "mouth.json").write_text(json.dumps(kw))


def test_caller_seat():
    assert permit.caller_seat({}) is None
    assert permit.caller_seat({"CLAUDE_CODE_AGENT": "pat"}) == "pat"


def test_seat_of_from(d):
    assert permit.seat_of_from("pat@host") == "pat"
    assert permit.seat_of_from("user@host") is None
    assert permit.seat_of_from("mouth@host") is None
    assert permit.seat_of_from("") is None


def test_allowed():
    assert permit.allowed("pat", {})
    assert not permit.allowed("pat", {"barge_permit": "none"})
    assert permit.allowed(None, {"barge_permit": "none"})
    assert permit.allowed("pat", {"barge_permit": "any"})
    assert permit.allowed("pat", {"barge_permit": 7})
    lst = {"barge_permit": ["Pat"]}
    assert permit.allowed("pat", lst) and not permit.allowed("zed", lst)


def test_check_message():
    with pytest.raises(permit.Refused, match="mouth barge: pat lacks barge permission"):
        permit.check("barge", {"CLAUDE_CODE_AGENT": "pat"}, {"barge_permit": "none"})
    permit.check("barge", {}, {"barge_permit": "none"})


def test_cli_refused_and_passes(d, tmp_path, monkeypatch, capsys):
    conf(tmp_path, barge_permit="none")
    monkeypatch.setenv("CLAUDE_CODE_AGENT", "pat")
    files = set(d.rglob("*"))
    assert cli.main(["barge", "off", "--call", "call:3"]) == 3
    assert cli.main(["flow", "on", "--call", "call:3"]) == 3
    assert cli.main(["duck", "off", "--call", "call:3"]) == 3
    assert "lacks barge permission" in capsys.readouterr().err
    assert set(d.rglob("*")) == files
    env_fence.delenv(monkeypatch, "CLAUDE_CODE_AGENT")
    assert cli.main(["barge", "off", "--call", "call:3"]) == 0
    assert cli.main(["flow", "on", "--call", "call:3"]) == 0


def test_readout_never_checked(d, tmp_path, monkeypatch):
    conf(tmp_path, barge_permit="none")
    monkeypatch.setenv("CLAUDE_CODE_AGENT", "pat")
    assert cli.main(["barge"]) == 0
    assert cli.main(["flow"]) == 0
    assert cli.main(["duck"]) == 0


def test_harder():
    assert permit.harder("off", 2) and permit.harder(False, 2)
    assert permit.harder(3, 2)
    assert not permit.harder(1, 2)
    assert not permit.harder(2, 2)
    for flag in ("off", False, 9):
        assert not permit.harder(flag, None)
    assert not permit.harder("x", 2)


def test_gate_line(d):
    s = {"barge_permit": "none"}
    it = permit.gate_line({"barge_words": "off", "mail_from": "pat@host"}, 2, s)
    assert "barge_words" not in it and it["barge_refused"] == "off"
    it = permit.gate_line({"barge_words": 1, "mail_from": "pat@host"}, 2, s)
    assert it["barge_words"] == 1 and "barge_refused" not in it
    it = permit.gate_line({"barge_words": "off", "mail_from": "user@host"}, 2, s)
    assert it["barge_words"] == "off"
    it = permit.gate_line({"barge_words": "off", "mail_from": "pat@host"}, 2, {})
    assert it["barge_words"] == "off"


def test_barge_current_gate_reads_device_setting(d, tmp_path, monkeypatch):
    from mouth import hold
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.delenv("MOUTH_SETTINGS", raising=False)
    (other / "settings.json").write_text(json.dumps({"devices": {"B1": {"barge_words": 2}}}))
    c = hold.barge_current(other, output_name="B1")
    assert c["gate"] is True and c["can_cut"] is True


def test_barge_refused_rides_only_its_own_said_row():
    from mouth import player
    assert "barge_refused" not in player.CUT_KEYS
    item = {"utt": "a1e470000009", "text": "hi", "barge_refused": "off"}
    assert player._common(item)["barge_refused"] == "off"
