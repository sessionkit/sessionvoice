"""``mouth flow on``: one timed switch for barge-in, the ducks and the turn-end hold.

While it is on: no cut on a word count, no dip of a line under the user's voice, no dip
of the music under a line, and a line held for the end of the user's turn does not wait
when mapped music plays on its device. It is a layer of its own, above the ``mouth
barge`` and ``mouth duck`` overrides and below a line's own argument; it never writes
barge.json or duck.json, so off puts back exactly what was there.

No sound, no live mouth: a temp mouth dir and a fake clock on every switch.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

import mouth
from mouth import __main__ as cli
from mouth import bargeswitch, duckswitch, flow, flowswitch, hold, player
from tests import env_fence
from tests._anchor import ANCHOR_SUMMER

T0 = ANCHOR_SUMMER.timestamp()


@pytest.fixture
def d(tmp_path, monkeypatch) -> Path:
    m = tmp_path / "mouth"
    m.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(m))
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "mouth.json"))
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    monkeypatch.setenv("VOICEMODE_SESSION_ID", "flow-session")
    env_fence.delenv(monkeypatch, "MOUTH_BARGE_WORDS")
    env_fence.delenv(monkeypatch, "MOUTH_BARGE_WORDS_CALL")
    return m


@pytest.fixture
def clock(monkeypatch) -> list:
    t = [T0]
    for mod in (bargeswitch, duckswitch, flowswitch):
        monkeypatch.setattr(mod, "clock", lambda: t[0])
    return t


def _readers(d: Path) -> tuple:
    p = hold.barge_policy(d=d)
    return p["words"], p["words_by"], p["duck_level"], p["duck_level_by"], duckswitch.decide(None, d)


def test_on_turns_off_the_cut_and_both_ducks_and_off_puts_back_what_was_there(d, clock):
    bargeswitch.set(d, words=3, duck_level=40, for_s=3600)
    duckswitch.set(d, on=True, for_s=3600)
    barge_before = bargeswitch.path(d).read_text()
    duck_before = duckswitch.path(d).read_text()
    before = _readers(d)
    assert before == (3, "override", 40, "override", (True, "override"))
    flowswitch.set(d, for_s=7200, by="flow-session")
    assert _readers(d) == (None, "flow", 100, "flow", (False, "flow"))
    assert hold.need_of(hold.barge_policy(d=d)) == float("inf")
    flowswitch.reset(d)
    assert _readers(d) == before
    assert bargeswitch.path(d).read_text() == barge_before        # never written by flow
    assert duckswitch.path(d).read_text() == duck_before


def test_flow_runs_out_by_the_readers_clock(d, clock):
    flowswitch.set(d, for_s=60)
    assert flowswitch.on(d) and hold.barge_policy(d=d)["words_by"] == "flow"
    clock[0] += 61                                                 # no process ran
    assert not flowswitch.on(d)
    assert hold.barge_policy(d=d)["words_by"] != "flow"
    assert duckswitch.decide(None, d)[1] != "flow"
    shown = flowswitch.shown(d)
    assert shown["on"] is False and "expired_at" in shown


def test_a_lines_own_argument_beats_flow(d, clock):
    """A line's --barge-words 2 still cuts on two words; a file's --duck still dips."""
    flowswitch.set(d, for_s=600)
    p = hold.barge_policy(item={"barge_words": 2}, d=d)
    assert p["words"] == 2 and p["words_by"] == "argument" and hold.need_of(p) == 2
    assert duckswitch.decide({"duck": {"on": True, "from": "flag"}}, d) == (True, "argument")


def test_a_spoken_stop_ask_still_cuts_with_flow_on(d, clock, tmp_path, monkeypatch):
    from datetime import datetime
    from ears import heard
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path / "vm"))
    heard.log_dir().mkdir(parents=True, exist_ok=True)
    flowswitch.set(d, for_s=600, now=time.time())
    monkeypatch.setattr(flowswitch, "clock", time.time)
    need = hold.need_of(hold.barge_policy(d=d))
    assert need == float("inf")
    t0 = time.time() - 1
    ts = datetime.now().astimezone().isoformat(timespec="milliseconds")
    with open(heard.log_path(), "a") as f:
        f.write(json.dumps({"ts": ts, "seq": 1, "kind": "partial", "text": "I hope it rains today",
                            "source": "mic"}) + "\n")
    assert hold.barge(t0, "the weather on the coast", words=need) is None   # words never cut
    with open(heard.log_path(), "a") as f:
        f.write(json.dumps({"ts": ts, "seq": 2, "kind": "partial", "text": "Hang on.",
                            "source": "mic"}) + "\n")
    got = hold.barge(t0, "the weather on the coast", words=need)
    assert got is not None and got["text"] == "Hang on."                    # a stop ask does


class _Bed:
    def __init__(self, item):
        self.item = item


class _Beds:
    def __init__(self, bed):
        self.bed = bed

    def on(self, item):
        return self.bed


@pytest.mark.parametrize("case,expect", [("mapped", "play"), ("no music", "wait"),
                                         ("unmapped", "wait"), ("flow off", "wait")])
def test_a_turn_end_line_over_mapped_music_does_not_wait_while_flow_is_on(d, clock, monkeypatch,
                                                                          tmp_path, case, expect):
    """The user's turn is open (hold.check says wait). With flow on and mapped music on
    the line's device it plays; with no music, unmapped music, or flow off, it waits."""
    monkeypatch.setattr(hold, "check", lambda x, *a, **k: "wait")
    grid = {"version": 1, "beat_s": 0.1, "bar_s": 0.4, "bar1_s": 0.1, "beats_per_bar": 4}
    monkeypatch.setattr(flow._beats, "read",
                        lambda path, d=None: None if case == "unmapped" else grid)
    beds = _Beds(None if case == "no music" else _Bed({"file": str(tmp_path / "song.wav")}))
    if case != "flow off":
        flowswitch.set(d, for_s=600)
    x = {"utt": "u1", "text": "a line", "device": "dev", "hold": "turn-end", "requested_t": T0}
    assert player._held_verdict(x, beds, d) == expect


@pytest.mark.parametrize("verdict", ["stale", "expire"])
def test_flow_leaves_stale_and_expire_alone(d, clock, monkeypatch, tmp_path, verdict):
    monkeypatch.setattr(hold, "check", lambda x, *a, **k: verdict)
    monkeypatch.setattr(flow._beats, "read", lambda path, d=None: {"bar_s": 0.4})
    flowswitch.set(d, for_s=600)
    x = {"utt": "u1", "text": "a line", "device": "dev", "hold": "turn-end"}
    assert player._held_verdict(x, _Beds(_Bed({"file": "song.wav"})), d) == verdict


def test_mouth_flow_cli_on_off_and_state(d, capsys):
    assert cli.main(["flow", "on", "--for", "30m"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["on"] is True and 1795 <= got["remaining_s"] <= 1800 and got["by"] == "flow-session"
    assert mouth.status(d)["flow"]["on"] is True
    assert mouth.status(d)["barge"]["flow"]["on"] is True                # mouth barge says so
    assert mouth.duck_state(d)["by"] == "flow" and mouth.duck_state(d)["flow"]["on"] is True
    assert cli.main(["flow"]) == 0
    assert json.loads(capsys.readouterr().out)["on"] is True
    assert cli.main(["flow", "off"]) == 0
    assert json.loads(capsys.readouterr().out) == {"on": False}
    assert cli.main(["flow", "off", "--for", "1h"]) == 2


def test_mouth_flow_help_states_the_precedence(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["flow", "--help"])
    assert e.value.code == 0
    assert "precedence: " + flowswitch.PRECEDENCE in capsys.readouterr().out
