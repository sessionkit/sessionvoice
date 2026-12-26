"""An open, silent call is found by its number. A fake probe of several bots; temp HOME; no audio."""
from __future__ import annotations

import json
import socket

import pytest

from mouth import __main__ as cli
from mouth import bargeswitch, hold, output
from tests import env_fence

NOW = 1_000_000.0
SET = {"devices": {"ipad": {"barge_words": 5, "routes": {"headphones": {"barge_words": 2}}}}}


@pytest.fixture
def d(tmp_path, monkeypatch):
    m = tmp_path / "mouth"
    m.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(m))
    monkeypatch.setenv("MOUTH_SETTINGS", str(tmp_path / "mouth.json"))
    env_fence.delenv(monkeypatch, "MOUTH_BARGE_WORDS")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    monkeypatch.setenv("MOUTH_CALL_SOCKS", str(tmp_path / "none.sock"))
    monkeypatch.setattr(output, "output_names", lambda rescan=True: ["B1"])
    monkeypatch.setattr(bargeswitch, "clock", lambda: NOW)
    monkeypatch.setattr(hold, "_ROUTES_MEMO", None)
    return m


def fake_probe(monkeypatch, *bots):
    """Each bot is a reply, or a list of replies, one a look (the last one stays);
    ``None`` is a bot that times out. Returns the (socket, timeout) of every probe."""
    looks = {f"/{i}.sock": list(b) if isinstance(b, list) else [b] for i, b in enumerate(bots)}
    asked = []
    monkeypatch.setattr(output, "call_socks", lambda: list(looks))

    class S:
        def close(self):
            pass

    def ask(path, header, timeout=None):
        asked.append((path, timeout))
        q = looks[path]
        reply = q.pop(0) if len(q) > 1 else q[0]
        if reply is None:
            raise socket.timeout()
        return S(), reply
    monkeypatch.setattr(output, "_ask", ask)
    return asked


LIVE = {"calls": [3], "agent": "ipad"}
QUIET = {"calls": [], "silent": {"5": 400}, "agent": "ivy"}


def test_live_calls_leaves_the_silent_one_out_and_open_calls_puts_it_last(d, monkeypatch):
    fake_probe(monkeypatch, QUIET, LIVE)
    assert output.live_calls() == [(3, "ipad", "/1.sock")]
    assert output.open_calls() == [(3, "ipad", "/1.sock"), (5, "ivy", "/0.sock")]


def test_a_silent_call_is_found_by_its_number(d, monkeypatch):
    fake_probe(monkeypatch, QUIET, LIVE)
    assert output.find_call("call:5") == (5, "/0.sock")


@pytest.mark.parametrize("bots, sock", [((QUIET, LIVE), "/1.sock"), ((LIVE, QUIET), "/0.sock")])
def test_bare_call_takes_the_live_one(d, monkeypatch, bots, sock):
    fake_probe(monkeypatch, *bots)
    assert output.find_call("call") == (3, sock)


def test_bare_call_takes_the_one_silent_call_with_one_probe(d, monkeypatch):
    asked = fake_probe(monkeypatch, QUIET, {"calls": [], "agent": "ipad"})
    assert output.find_call("call") == (5, "/0.sock")
    assert asked == [("/0.sock", None), ("/1.sock", None)]


def test_bare_call_waits_for_a_slow_bot_before_it_takes_a_silent_one(d, monkeypatch):
    asked = fake_probe(monkeypatch, QUIET, [None, LIVE])
    assert output.find_call("call") == (3, "/1.sock")
    assert asked[2:] == [("/0.sock", output.CALL_SLOW_S), ("/1.sock", output.CALL_SLOW_S)]


def test_two_silent_calls_and_none_live_are_ambiguous(d, monkeypatch):
    fake_probe(monkeypatch, QUIET, {"calls": [], "silent": {"6": 900}, "agent": "ipad"})
    with pytest.raises(output.DeviceAbsent) as e:
        output.find_call("call")
    assert str(e.value) == "'call' is ambiguous; open calls: call:5 (ivy, silent), call:6 (ipad, silent)"


def test_the_list_names_the_live_calls_first(d, monkeypatch):
    fake_probe(monkeypatch, QUIET, LIVE)
    with pytest.raises(output.DeviceAbsent) as e:
        output.find_call("call:9")
    assert str(e.value) == "call 9 is not open; open calls: call:3 (ipad), call:5 (ivy, silent)"


def test_a_silent_call_keeps_its_routes_barge_words(d, monkeypatch):
    fake_probe(monkeypatch, {"calls": [], "silent": {"5": 400}, "agent": "ipad", "routes": {"5": "headphones"}})
    assert output.call_routes() == {"call:5": ("ipad", "headphones")}
    p = hold.barge_policy("call:5", settings=SET, d=d)
    assert p["words"] == 2 and p["words_scope"] == "route"


def test_barge_reads_a_silent_calls_own_override(d, monkeypatch, capsys):
    fake_probe(monkeypatch, QUIET, LIVE)
    bargeswitch.set(d, words=7, scope="host", key=None, now=NOW)
    bargeswitch.set(d, words=9, scope="call", key="call:5", now=NOW)
    assert cli.main(["barge", "--call", "call:5"]) == 0
    o = json.loads(capsys.readouterr().out)
    assert (o["words"], o["words_scope"]) == (9, "call")
    assert o["override"]["key"] == "call:5"


@pytest.mark.parametrize("silent, open_ids", [
    (["5"], [3]), (None, [3]), ("5", [3]), ({"x": 1, "-4": 1, "4.5": 1, "²": 1}, [3]),
    ({"x": 1, "5": 1}, [3, 5]), ({"3": 400}, [3]),
])
def test_an_odd_silent_is_no_error(d, monkeypatch, silent, open_ids):
    fake_probe(monkeypatch, {"calls": [3], "silent": silent, "agent": "ipad"})
    assert [c for c, _, _ in output.live_calls()] == [3]
    assert [c for c, _, _ in output.open_calls()] == open_ids
    assert output.find_call("call") == (3, "/0.sock")
    assert output.find_call("call:3") == (3, "/0.sock")


@pytest.mark.parametrize("bots, name, text", [
    (({"calls": [], "agent": "ipad"},), "call", "no call is open; open calls: none"),
    ((LIVE,), "call:9", "call 9 is not open; open calls: call:3 (ipad)"),
    ((LIVE, {"calls": [4], "agent": "ivy", "profile": "p"}), "call",
     "'call' is ambiguous; open calls: call:3 (ipad), call:4 (ivy/p)"),
])
def test_error_texts_of_a_bot_with_no_silent(d, monkeypatch, bots, name, text):
    fake_probe(monkeypatch, *bots)
    with pytest.raises(output.DeviceAbsent) as e:
        output.find_call(name)
    assert str(e.value) == text


# ---- one number on two bots: a call's number is its own bot's message id, and a
# line to it is never guessed: the other call is another person's

DEAD = {"calls": [], "silent": {"3": 400}, "agent": "ivy", "routes": {"3": "speaker"}}
HEARD = {"calls": [3], "agent": "ipad", "routes": {"3": "headphones"}}


@pytest.mark.parametrize("bots, text", [
    ((DEAD, HEARD), "call:3 (ipad), call:3 (ivy, silent)"),
    ((HEARD, DEAD), "call:3 (ipad), call:3 (ivy, silent)"),
    ((HEARD, {"calls": [3], "agent": "ivy"}), "call:3 (ipad), call:3 (ivy)"),
    ((DEAD, {"calls": [], "silent": {"3": 9}, "agent": "ipad"}), "call:3 (ivy, silent), call:3 (ipad, silent)"),
])
def test_one_number_on_two_bots_is_refused(d, monkeypatch, bots, text):
    fake_probe(monkeypatch, *bots)
    with pytest.raises(output.DeviceAbsent) as e:
        output.find_call("call:3")
    assert str(e.value) == f"'call:3' is ambiguous; open calls: {text}"


@pytest.mark.parametrize("bots", [(DEAD, HEARD), (HEARD, DEAD), (DEAD, LIVE), (LIVE, DEAD)])
def test_one_number_on_two_bots_has_no_route(d, monkeypatch, bots):
    fake_probe(monkeypatch, *bots, {"calls": [8], "agent": "pip", "routes": {"8": "speaker"}})
    assert output.call_routes() == {"call:8": ("pip", "speaker")}


@pytest.mark.parametrize("late", [HEARD, {"calls": [], "silent": {"3": 9}, "agent": "ipad"}])
def test_a_silent_number_waits_for_a_slow_bot_that_holds_it_too(d, monkeypatch, late):
    asked = fake_probe(monkeypatch, DEAD, [None, late])
    with pytest.raises(output.DeviceAbsent, match="'call:3' is ambiguous"):
        output.find_call("call:3")
    assert asked[2:] == [("/0.sock", output.CALL_SLOW_S), ("/1.sock", output.CALL_SLOW_S)]


def test_a_silent_number_is_taken_when_the_slow_bot_never_answers(d, monkeypatch):
    asked = fake_probe(monkeypatch, DEAD, None)
    assert output.find_call("call:3") == (3, "/0.sock")
    assert len(asked) == 4                         # one second look, no more


@pytest.mark.parametrize("bots, looks", [((HEARD, None), 2), ((DEAD, QUIET), 2)])
def test_a_live_number_or_no_slow_bot_costs_one_look(d, monkeypatch, bots, looks):
    asked = fake_probe(monkeypatch, *bots)
    assert output.find_call("call:3") == (3, "/0.sock")
    assert len(asked) == looks
