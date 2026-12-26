"""One route probe a line: `hold._routes_probe` keeps its answer one second."""
from __future__ import annotations

import json

import pytest

from mouth import __main__ as cli
from mouth import bargeswitch, hold, output, standing
from tests import env_fence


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
    monkeypatch.setattr(output, "output_names", lambda rescan=True: ["B1", "ipad"])
    return m


SET = {"devices": {"ipad": {"barge_words": 5,
                            "routes": {"speaker": {"barge_words": "off"}, "headphones": {"barge_words": 2}}}}}
REPLY = ([(3, "ipad", "/x.sock")], [], {"call:3": ("ipad", "headphones")})


def fake(monkeypatch, fn=None):
    calls = []

    def look():
        calls.append(1)
        return fn(len(calls)) if fn else REPLY
    monkeypatch.setattr(output, "_look_full", look)
    monkeypatch.setattr(hold, "_ROUTES_MEMO", None)
    return calls


def test_two_policies_of_one_line_probe_once(d, monkeypatch):
    calls = fake(monkeypatch)
    a = hold.barge_policy("call:3", settings=SET, d=d)
    b = hold.barge_policy("call:3", settings=SET, d=d)
    assert len(calls) == 1
    assert a["words"] == b["words"] == 2 and a["words_scope"] == "route"


def test_a_policy_after_the_memo_ends_probes_again(monkeypatch):
    calls = fake(monkeypatch)
    hold._routes_probe(100.0)
    hold._routes_probe(100.0 + hold.ROUTES_MEMO_S / 2)
    assert len(calls) == 1
    hold._routes_probe(100.0 + hold.ROUTES_MEMO_S)
    assert len(calls) == 2


def test_a_probe_that_raised_is_not_kept(d, monkeypatch):
    def fn(n):
        if n == 1:
            raise OSError("timeout")
        return REPLY
    calls = fake(monkeypatch, fn)
    a = hold.barge_policy("call:3", settings=SET, d=d)
    assert a["words_scope"] != "route"
    b = hold.barge_policy("call:3", settings=SET, d=d)
    assert len(calls) == 2
    assert b["words"] == 2 and b["words_scope"] == "route"


def test_a_local_device_never_probes(d, monkeypatch):
    def boom(n):
        raise AssertionError("probed")
    calls = fake(monkeypatch, boom)
    hold.barge_policy("airpods", settings=SET, d=d)
    assert calls == []


def test_a_failed_probe_after_the_memo_ends_gives_no_route(d, monkeypatch):
    # The old answer is not served when the next probe fails: no route, as today.
    def fn(n):
        if n == 2:
            raise OSError("timeout")
        return REPLY
    calls = fake(monkeypatch, fn)
    clock = [100.0]
    monkeypatch.setattr(hold.time, "monotonic", lambda: clock[0])
    a = hold.barge_policy("call:3", settings=SET, d=d)
    assert a["words_scope"] == "route"
    clock[0] += hold.ROUTES_MEMO_S
    b = hold.barge_policy("call:3", settings=SET, d=d)
    assert len(calls) == 2
    assert b["words_scope"] != "route"
