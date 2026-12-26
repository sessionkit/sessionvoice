"""Slice 1b: the barge, duck and flow readers and the CLI take a scope.
A temp mouth dir; no audio, no live outputs or calls."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mouth import __main__ as cli
from mouth import bargeswitch, duckswitch, flowswitch, hold, output
from tests import env_fence
from tests._anchor import ANCHOR

T0 = ANCHOR.timestamp()


@pytest.fixture
def d(tmp_path, monkeypatch) -> Path:
    m = tmp_path / "mouth"
    m.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(m))
    env_fence.delenv(monkeypatch, "MOUTH_SETTINGS")
    env_fence.delenv(monkeypatch, "MOUTH_BARGE_WORDS")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    monkeypatch.setattr(bargeswitch, "clock", lambda: T0)
    monkeypatch.setattr(duckswitch, "clock", lambda: T0)
    monkeypatch.setattr(flowswitch, "clock", lambda: T0)
    return m


@pytest.fixture
def cli_env(d, monkeypatch):
    live = [(3, "bot", "/s3")]
    monkeypatch.setattr(output, "output_names", lambda rescan=True: ["B1", "airpods"])
    monkeypatch.setattr(output, "open_calls", lambda: list(live))
    monkeypatch.setattr(output, "find_call", lambda name: (int(name.split(":")[1]), "/s"))
    return live


def pol(d, device):
    return hold.barge_policy(device, d=d, now=T0, settings={})


def test_device_override_only_for_that_device(d):
    bargeswitch.set(d, words=5, for_s=600, now=T0)               # the host
    bargeswitch.set(d, words="off", for_s=600, now=T0, scope="device", key="B1")
    p = pol(d, "B1")
    assert (p["words"], p["words_by"], p["words_scope"]) == (None, "override", "device")
    q = pol(d, "airpods")
    assert (q["words"], q["words_by"], q["words_scope"]) == (5, "override", "host")


def test_call_override_beats_device_and_host(d):
    bargeswitch.set(d, words=5, for_s=600, now=T0)
    bargeswitch.set(d, words=4, for_s=600, now=T0, scope="device", key="call:9")  # not in call's chain
    bargeswitch.set(d, words="off", now=T0, scope="call", key="call:3")
    p = pol(d, "call:3")
    assert (p["words"], p["words_scope"]) == (None, "call")
    assert pol(d, "call:4")["words"] == 5
    assert pol(d, "call:4")["words_scope"] == "host"


def test_device_flow_beats_host_barge_for_that_device_only(d):
    bargeswitch.set(d, words=5, duck_level=40, for_s=600, now=T0)
    flowswitch.set(d, for_s=600, now=T0, scope="device", key="B1")
    p = pol(d, "B1")
    assert (p["words"], p["words_by"], p["words_scope"]) == (None, "flow", "device")
    assert (p["duck_level"], p["duck_level_scope"]) == (100, "device")
    q = pol(d, "airpods")
    assert (q["words"], q["words_by"], q["duck_level"]) == (5, "override", 40)


def test_scope_names_for_every_value(d):
    p = pol(d, None)
    assert p["words_scope"] == "default" and p["recover_scope"] == "default"
    assert p["ignore_added_scope"] is None
    bargeswitch.set(d, ignore="shell", for_s=60, now=T0, scope="device", key="B1")
    assert pol(d, "B1")["ignore_added_scope"] == "device"
    s = hold.barge_policy("B1", d=d, now=T0, settings={"barge_words": 3})
    assert (s["words_by"], s["words_scope"]) == ("setting", "setting")
    line = hold.barge_policy("B1", item={"barge_words": 2}, d=d, now=T0, settings={})
    assert (line["words_by"], line["words_scope"]) == ("argument", "line")


def test_duck_decide_follows_device_override(d):
    duckswitch.set(d, on=False, for_s=600, now=T0, scope="device", key="B1")
    assert duckswitch.decide(None, d, now=T0, device="B1") == (False, "override")
    assert duckswitch.decide(None, d, now=T0, device="airpods")[1] != "override"
    assert duckswitch.decide(None, d, now=T0)[1] != "override"
    assert duckswitch.readout(d, T0, device="B1")["scope"] == "device"
    assert duckswitch.readout(d, T0, device="airpods")["scope"] is None


def test_state_for_helpers(d):
    assert bargeswitch.state_for(d, "B1", T0) == (None, None)
    assert flowswitch.on_for(d, "B1", T0) == (False, None)
    flowswitch.set(d, for_s=60, now=T0)
    assert flowswitch.on_for(d, "B1", T0) == (True, "host")
    assert flowswitch.on_for(d, "B1", T0 + 61) == (False, None)


def out_of(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def test_cli_device_matches_case_insensitively(d, cli_env, capsys):
    assert cli.main(["barge", "off", "--device", "b1"]) == 0
    assert bargeswitch.read(d, scope="device", key="B1")["words"] == "off"
    assert bargeswitch.read(d) is None
    assert out_of(capsys)["words_scope"] == "device"


def test_cli_unknown_device_exits_2(d, cli_env, capsys):
    assert cli.main(["barge", "off", "--device", "nope"]) == 2
    assert "mouth barge: no output named nope; outputs: B1, airpods" in capsys.readouterr().err
    assert not (d / "scopes").exists()


def test_cli_call_scope_lasts_until_call_ends(d, cli_env, capsys):
    assert cli.main(["barge", "off", "--call", "call:3", "--json"]) == 0
    rec = bargeswitch.read(d, scope="call", key="call:3")
    assert rec["until"] is None
    o = out_of(capsys)
    assert o["words_scope"] == "call" and o["override"]["until_call_ends"] is True
    cli_env.clear()                       # the call ends
    assert cli.main(["barge", "--call", "call:3"]) == 0
    assert out_of(capsys)["override"] is None


def test_cli_missing_call_exits_2(d, monkeypatch, capsys):
    def gone(name):
        raise output.DeviceAbsent("call 7 is not live")
    monkeypatch.setattr(output, "find_call", gone)
    assert cli.main(["duck", "off", "--call", "call:7"]) == 2
    assert "call 7 is not live" in capsys.readouterr().err


def test_cli_device_and_call_are_exclusive(d, cli_env):
    with pytest.raises(SystemExit) as e:
        cli.main(["flow", "on", "--device", "B1", "--call", "call:3"])
    assert e.value.code == 2


def test_cli_duck_and_flow_take_a_scope(d, cli_env, capsys):
    assert cli.main(["duck", "off", "--device", "B1"]) == 0
    o = out_of(capsys)
    assert o["scope"] == "device" and o["override"]["on"] is False
    assert cli.main(["flow", "on", "--call", "call:3"]) == 0
    assert out_of(capsys)["until_call_ends"] is True
    assert flowswitch.on_for(d, "call:3", T0)[1] == "call"
    assert cli.main(["flow", "off", "--call", "call:3"]) == 0
    assert flowswitch.on_for(d, "call:3", T0) == (False, None)


@pytest.mark.parametrize("verb, mod", [("barge", bargeswitch), ("duck", duckswitch), ("flow", flowswitch)])
def test_help_carries_the_precedence_line(verb, mod, capsys):
    assert "(call > device > host)" in mod.PRECEDENCE
    with pytest.raises(SystemExit) as e:
        cli.main([verb, "--help"])
    assert e.value.code == 0
    assert "precedence: " + mod.PRECEDENCE in capsys.readouterr().out


def test_gone_call_record_does_not_answer_barge_status(d):
    bargeswitch.set(d, words="off", now=T0, scope="call", key="call:99")
    st = hold.barge_status(d, T0, "call:99", set())
    host = hold.barge_policy(None, d=d, now=T0)
    assert st["words"] == host["words"] and st["words_scope"] == host["words_scope"]
    assert st["words_by"] == host["words_by"]
    assert st["override"] is None


def test_barge_policy_live_calls(d):
    bargeswitch.set(d, words="off", now=T0, scope="call", key="call:99")
    gone = hold.barge_policy("call:99", d=d, now=T0, live_calls=set())
    assert gone["words"] is not None and gone["words_scope"] != "call"
    for live in ({"call:99"}, None):
        p = hold.barge_policy("call:99", d=d, now=T0, live_calls=live)
        assert (p["words"], p["words_scope"]) == (None, "call")


def test_gone_call_skipped_by_duck_and_flow(d):
    duckswitch.set(d, on=False, now=T0, scope="call", key="call:99")
    flowswitch.set(d, now=T0, scope="call", key="call:99")
    assert duckswitch.state_for(d, "call:99", T0)[1] == "call"
    assert duckswitch.state_for(d, "call:99", T0, live_calls=set()) == (None, None)
    assert flowswitch.on_for(d, "call:99", T0)[0] is True
    assert flowswitch.on_for(d, "call:99", T0, live_calls=set()) == (False, None)
    assert duckswitch.decide(None, d, T0, device="call:99", live_calls=set())[1] != "override"
    assert duckswitch.decide(None, d, T0, device="call:99")[1] == "flow"


def test_cli_readout_of_gone_call_prints_but_write_exits_2(d, monkeypatch, capsys):
    def gone(name):
        raise output.DeviceAbsent("call 99 is not live")
    monkeypatch.setattr(output, "find_call", gone)
    monkeypatch.setattr(output, "open_calls", lambda: [])
    bargeswitch.set(d, words="off", now=T0, scope="call", key="call:99")
    assert cli.main(["barge", "--call", "call:99", "--json"]) == 0
    assert out_of(capsys)["override"] is None
    assert cli.main(["barge", "off", "--call", "call:99"]) == 2


def test_cli_no_scope_flag_never_probes_calls(d, monkeypatch, capsys):
    def boom():
        raise AssertionError("probed")
    monkeypatch.setattr(output, "open_calls", boom)
    assert cli.main(["barge"]) == 0
    capsys.readouterr()
