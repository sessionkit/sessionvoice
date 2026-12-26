"""Slice 2: standing device values in mouth.json. Temp HOME and mouth dir; no audio."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mouth import __main__ as cli
from mouth import bargeswitch, duckswitch, flowswitch, hold, output, standing
from tests import env_fence
from tests._anchor import ANCHOR

T0 = ANCHOR.timestamp()


@pytest.fixture
def d(tmp_path, monkeypatch) -> Path:
    m = tmp_path / "mouth"
    m.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(m))
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "mouth.json"))
    env_fence.delenv(monkeypatch, "MOUTH_BARGE_WORDS")
    env_fence.delenv(monkeypatch, "MOUTH_BARGE_DEVICES")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    monkeypatch.setattr(bargeswitch, "clock", lambda: T0)
    monkeypatch.setattr(duckswitch, "clock", lambda: T0)
    monkeypatch.setattr(flowswitch, "clock", lambda: T0)
    monkeypatch.setattr(output, "output_names", lambda rescan=True: ["B1", "airpods"])
    return m


def conf(tmp_path) -> Path:
    return tmp_path / "mouth.json"


def test_set_keeps_other_keys_and_replaces_case_variant(d, tmp_path):
    conf(tmp_path).write_text(json.dumps({"barge_words": 3, "devices": {"b1": {"flow": True}}}))
    os.chmod(conf(tmp_path), 0o640)
    standing.set_value("B1", "barge_words", "off", d)
    standing.set_value("b1", "barge_duck_level", 40, d)
    j = json.loads(conf(tmp_path).read_text())
    assert j["barge_words"] == 3
    assert j["devices"] == {"b1": {"flow": True, "barge_words": "off", "barge_duck_level": 40}}
    assert os.stat(conf(tmp_path)).st_mode & 0o777 == 0o640


def test_new_file_is_0600_and_bad_value_writes_nothing(d, tmp_path):
    with pytest.raises(ValueError):
        standing.set_value("B1", "barge_duck_level", 400, d)
    assert not conf(tmp_path).exists()
    standing.set_value("B1", "music_duck", False, d)
    assert os.stat(conf(tmp_path)).st_mode & 0o777 == 0o600


def test_non_object_file_refused_untouched(d, tmp_path):
    raw = b'[1,\n 2]  \n'
    conf(tmp_path).write_bytes(raw)
    with pytest.raises(standing.WriteRefused):
        standing.set_value("B1", "barge_words", 2, d)
    assert conf(tmp_path).read_bytes() == raw


def test_unset_drops_empty_entry(d, tmp_path):
    standing.set_value("B1", "barge_words", 2, d)
    assert standing.unset_values("b1", standing.BARGE_KEYS, d) is True
    assert json.loads(conf(tmp_path).read_text())["devices"] == {}
    assert standing.unset_values("B1", standing.BARGE_KEYS, d) is False


def test_device_values_call_and_junk():
    s = {"devices": {"call:3": {"flow": True}, "B1": "x"}}
    assert standing.device_values("call:3", s) == {}
    assert standing.device_values("B1", s) == {}
    assert standing.device_values("nope", s) == {}


def test_policy_reads_standing_for_that_device_only(d, tmp_path):
    standing.set_value("B1", "barge_words", "off", d)
    standing.set_value("B1", "barge_duck_level", 10, d)
    bargeswitch.reset(d)
    conf_s = json.loads(conf(tmp_path).read_text())
    conf_s["barge_words"] = 4
    conf(tmp_path).write_text(json.dumps(conf_s))
    p = hold.barge_policy("B1", d=d, now=T0)
    assert (p["words"], p["words_by"], p["words_scope"]) == (None, "setting", "device")
    assert (p["duck_level"], p["duck_level_scope"]) == (10, "device")
    q = hold.barge_policy("airpods", d=d, now=T0)
    assert (q["words"], q["words_scope"]) == (4, "setting")


def test_override_beats_standing(d):
    standing.set_value("B1", "barge_words", "off", d)
    bargeswitch.set(d, words=5, for_s=600, now=T0, scope="device", key="B1")
    p = hold.barge_policy("B1", d=d, now=T0)
    assert (p["words"], p["words_by"]) == (5, "override")


def test_barge_device_gate(d):
    assert hold.barge_device("B1", d=d, now=T0) is False
    standing.set_value("B1", "barge_words", "off", d)
    assert hold.barge_device("B1", d=d, now=T0) is True
    assert hold.barge_device("B2", d=d, now=T0) is False
    standing.unset_values("B1", standing.BARGE_KEYS, d)
    assert hold.barge_device("B1", d=d, now=T0) is False
    bargeswitch.set(d, words=2, for_s=600, now=T0, scope="device", key="B1")
    assert hold.barge_device("B1", d=d, now=T0) is True
    assert hold.barge_device("B1", d=d, now=T0 + 7200) is False


def test_standing_duck_and_flow(d):
    standing.set_value("B1", "music_duck", False, d)
    assert duckswitch.decide(None, d, T0, device="B1") == (False, "device-setting")
    assert duckswitch.decide(None, d, T0, device="airpods")[1] != "device-setting"
    duckswitch.set(d, on=True, for_s=600, now=T0)
    assert duckswitch.decide(None, d, T0, device="B1") == (True, "override")
    assert flowswitch.on_for(d, "B1", T0) == (False, None)
    standing.set_value("B1", "flow", True, d)
    assert flowswitch.on_for(d, "B1", T0) == (True, "device")
    assert flowswitch.on_for(d, "airpods", T0) == (False, None)


def run(*argv) -> int:
    return cli.main(list(argv))


def test_cli_standing_refusals(d, tmp_path, capsys):
    assert run("barge", "off", "--device", "B1", "--standing", "--for", "1h") == 2
    assert run("barge", "off", "--standing") == 2
    assert run("barge", "--ignore", "x", "--device", "B1", "--standing") == 2
    assert not conf(tmp_path).exists()


def test_cli_standing_set_and_reset(d, tmp_path, capsys):
    assert run("barge", "off", "--device", "b1", "--standing") == 0
    assert json.loads(conf(tmp_path).read_text())["devices"] == {"B1": {"barge_words": "off"}}
    assert run("duck", "off", "--device", "B1", "--standing") == 0
    assert run("flow", "on", "--device", "B1", "--standing") == 0
    assert json.loads(conf(tmp_path).read_text())["devices"]["B1"] == {
        "barge_words": "off", "music_duck": False, "flow": True}
    assert run("flow", "off", "--device", "B1", "--standing") == 0
    assert run("barge", "reset", "--device", "B1", "--standing") == 0
    assert json.loads(conf(tmp_path).read_text())["devices"]["B1"] == {"music_duck": False}


def test_cli_write_refused_exits_2(d, tmp_path, capsys):
    conf(tmp_path).write_text("[]")
    assert run("barge", "3", "--device", "B1", "--standing") == 2
    assert conf(tmp_path).read_text() == "[]"
    assert "not a JSON object" in capsys.readouterr().err


def test_schema_has_devices_and_precedence():
    root = Path(__file__).resolve().parents[2]
    sch = json.loads((root / "settings" / "mouth.schema.json").read_text())
    assert "devices" in sch["properties"]
    assert "standing device values (mouth.json devices)" in bargeswitch.PRECEDENCE
    assert "standing device values (mouth.json devices)" in duckswitch.PRECEDENCE
    assert "standing device values (mouth.json devices)" in flowswitch.PRECEDENCE
