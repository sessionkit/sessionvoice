"""Mends of feat/voice-scopes: a --call id read the way find_call reads it, a mailed
string barge_words gated, a standing device flow shown on. Temp HOME and mouth dir; no audio."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mouth import __main__ as cli
from mouth import bargeswitch, duckswitch, flowswitch, hold, output, permit, standing
from tests import env_fence
from tests._anchor import ANCHOR

NOW = ANCHOR.timestamp()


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
    for mod in (bargeswitch, duckswitch, flowswitch):
        monkeypatch.setattr(mod, "clock", lambda: NOW)
    monkeypatch.setattr(output, "output_names", lambda rescan=True: ["B1", "airpods"])
    return m


@pytest.fixture
def calls(monkeypatch):
    """The real find_call over a fake bot probe: call 3 is live."""
    live = [(3, "luke", "/s3")]
    monkeypatch.setattr(output, "_look_all", lambda timeout=None: (list(live), [], [], {}))
    return live


def out_of(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def test_call_03_sets_the_scope_call_3_reads(d, calls, capsys):
    assert cli.main(["barge", "off", "--call", "call:03"]) == 0
    assert out_of(capsys)["words_scope"] == "call"
    assert hold.barge_policy("call:3", d=d, now=NOW)["words_scope"] == "call"
    assert bargeswitch.read(d, scope="call", key="call:3")["words"] == "off"


def test_bare_call_with_one_live_call_sets_call_3(d, calls, capsys):
    assert cli.main(["barge", "off", "--call", "call"]) == 0
    assert out_of(capsys)["words_scope"] == "call"
    assert hold.barge_policy("call:3", d=d, now=NOW)["words_scope"] == "call"


def test_read_of_ended_call_03_reads_call_3s_file(d, monkeypatch, capsys):
    bargeswitch.set(d, words="off", scope="call", key="call:3", now=NOW)

    def unknown(timeout=None):       # the probe cannot say: the record still answers
        raise OSError("no bot answers")
    monkeypatch.setattr(output, "_look_all", unknown)
    monkeypatch.setattr(output, "find_call", lambda name: pytest.fail("a read runs no find_call"))
    assert cli.main(["barge", "--call", "call:03"]) == 0
    o = out_of(capsys)
    assert o["override"] is not None and o["override"]["key"] == "call:3"
    assert o["words_scope"] == "call"


def test_read_of_bare_call_reads_the_live_call(d, calls, capsys):
    bargeswitch.set(d, words="off", scope="call", key="call:3", now=NOW)
    assert cli.main(["barge", "--call", "call"]) == 0
    o = out_of(capsys)
    assert o["words_scope"] == "call"
    assert o["override"]["key"] == "call:3"


@pytest.mark.parametrize("verb", ["duck", "flow"])
def test_bare_call_reads_for_duck_and_flow(d, calls, verb, capsys):
    assert cli.main([verb, "--call", "call"]) == 0


def test_reset_of_bare_call_clears_the_live_calls_scope(d, calls, capsys):
    bargeswitch.set(d, words="off", scope="call", key="call:3", now=NOW)
    assert cli.main(["barge", "reset", "--call", "call"]) == 0
    assert bargeswitch.read(d, scope="call", key="call:3") is None


def test_read_of_bare_call_with_no_live_call_is_exit_2(d, monkeypatch, capsys):
    monkeypatch.setattr(output, "_look_all", lambda timeout=None: ([], [], [], {}))
    assert cli.main(["barge", "--call", "call"]) == 2
    assert "no call is open" in capsys.readouterr().err


def test_read_of_bare_call_with_two_live_calls_is_exit_2(d, monkeypatch, capsys):
    monkeypatch.setattr(output, "_look_all", lambda timeout=None: ([(3, "luke", "/s3"), (4, "nora", "/s4")], [], [], {}))
    assert cli.main(["barge", "--call", "call"]) == 2
    assert "ambiguous" in capsys.readouterr().err


def test_read_of_a_word_that_is_not_call_is_still_refused(d, calls, capsys):
    assert cli.main(["barge", "--call", "banana"]) == 2
    assert "not call:N" in capsys.readouterr().err


@pytest.mark.parametrize("word", ["banana", "call:", "calls", "call:3x"])
def test_a_write_of_a_word_that_is_not_call_is_refused(d, calls, word, capsys):
    # find_call reads a word with no colon as the bare form: one live call took it.
    assert cli.main(["barge", "off", "--call", word]) == 2
    assert "not call:N" in capsys.readouterr().err
    assert bargeswitch.read(d, scope="call", key="call:3") is None


@pytest.mark.parametrize("verb,state", [("duck", "off"), ("flow", "on")])
def test_a_write_of_banana_is_refused_for_duck_and_flow(d, calls, verb, state, capsys):
    assert cli.main([verb, state, "--call", "banana"]) == 2
    assert "not call:N" in capsys.readouterr().err


def test_a_write_of_bare_call_in_capitals_still_sets_the_live_call(d, calls, capsys):
    assert cli.main(["barge", "off", "--call", "CALL"]) == 0
    assert bargeswitch.read(d, scope="call", key="call:3")["words"] == "off"


@pytest.mark.parametrize("word", ["Call:3", " call:3 ", "CALL:03"])
def test_a_write_of_call_n_in_capitals_or_spaces_still_sets_that_call(d, calls, word, capsys):
    # find_call takes call:N in any case, spaced; the word check must too, as bare call does.
    assert cli.main(["barge", "off", "--call", word]) == 0
    assert bargeswitch.read(d, scope="call", key="call:3")["words"] == "off"


def test_the_call_help_names_the_bare_form(capsys):
    with pytest.raises(SystemExit):
        cli.main(["barge", "--help"])
    assert "the only live call" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("flag", ["5", "Off", " off"])
def test_mailed_string_barge_words_is_gated(flag):
    item = {"barge_words": flag, "mail_from": "someseat@host"}
    out = permit.gate_line(item, 2, {"barge_permit": "none"})
    assert "barge_words" not in out
    assert out["barge_refused"] == flag


def test_string_barge_words_not_harder_passes():
    item = {"barge_words": "1", "mail_from": "someseat@host"}
    assert permit.gate_line(item, 2, {"barge_permit": "none"})["barge_words"] == "1"


SHOWN = {"on": True, "scope": "device", "key": "B1", "by": "setting"}


@pytest.fixture
def standing_flow(d):
    standing.set_value("B1", "flow", True, d)
    assert not flowswitch.path(d, "device", "B1").exists()
    return d


def test_flow_readout_with_only_standing_flow(standing_flow, capsys):
    assert cli.main(["flow", "--device", "B1"]) == 0
    assert out_of(capsys) == SHOWN


@pytest.mark.parametrize("verb", ["barge", "duck"])
def test_flow_block_of_barge_and_duck_with_only_standing_flow(standing_flow, verb, capsys):
    assert cli.main([verb, "--device", "B1"]) == 0
    assert out_of(capsys)["flow"] == SHOWN
