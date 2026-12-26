"""Slice 5: routes from the call probe, and the --route what-if. Temp HOME; no audio."""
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


def fake_probe(monkeypatch, reply):
    monkeypatch.setattr(output, "call_socks", lambda: ["/x.sock"])

    class S:
        def close(self):
            pass
    monkeypatch.setattr(output, "_ask", lambda path, header, timeout=None: (S(), reply))


def test_call_routes(monkeypatch):
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad", "routes": {"3": "speaker"}})
    assert output.call_routes() == {"call:3": ("ipad", "speaker")}
    assert output.live_calls() == [(3, "ipad", "/x.sock")]
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad"})
    assert output.call_routes() == {}
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad", "routes": {"3": "tv"}})
    assert output.call_routes() == {}


def test_route_values_case_insensitive():
    assert standing.route_values("IPAD", "speaker", SET) == {"barge_words": "off"}
    assert standing.route_values("ipad", "tv", SET) == {}


def test_policy_route_wins_over_device(d, monkeypatch):
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad", "routes": {"3": "headphones"}})
    p = hold.barge_policy("call:3", route="speaker", settings=SET, d=d)
    assert p["words"] is None and p["words_scope"] == "route"
    p = hold.barge_policy("call:3", route="headphones", settings=SET, d=d)
    assert p["words"] == 2 and p["words_scope"] == "route"
    p = hold.barge_policy("call:3", settings=SET, d=d)       # the probe's own route
    assert p["words"] == 2


def test_override_beats_route(d, monkeypatch):
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad", "routes": {"3": "headphones"}})
    bargeswitch.set(d, words=7, for_s=None, scope="host", key=None)
    p = hold.barge_policy("call:3", route="speaker", settings=SET, d=d)
    assert p["words"] == 7 and p["words_scope"] != "route"


def test_local_device_never_probes(d, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("probed")
    monkeypatch.setattr(output, "_look_full", boom)
    p = hold.barge_policy("AirPods Pro", settings=SET, d=d)
    assert p["words_scope"] != "route"
    # a call with no route values in settings never probes either
    hold.barge_policy("call:3", settings={"devices": {"ipad": {"barge_words": 5}}}, d=d)


def test_set_route_value(d, tmp_path):
    standing.set_route_value("ipad", "speaker", "barge_words", "off", d)
    j = json.loads((tmp_path / "mouth.json").read_text())
    assert j["devices"]["ipad"]["routes"]["speaker"] == {"barge_words": "off"}
    with pytest.raises(ValueError):
        standing.set_route_value("ipad", "tv", "barge_words", 2, d)


def test_cli_standing_route_write(d, tmp_path, capsys):
    assert cli.main(["barge", "off", "--device", "ipad", "--route", "speaker", "--standing"]) == 0
    j = json.loads((tmp_path / "mouth.json").read_text())
    assert j["devices"]["ipad"]["routes"]["speaker"]["barge_words"] == "off"


def test_what_if_without_routes_in_probe(d, monkeypatch):
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad"})
    p = hold.barge_policy("call:3", route="speaker", settings=SET, d=d)
    assert p["words"] is None and p["words_scope"] == "route"
    assert hold.barge_policy("call:3", settings=SET, d=d)["words_scope"] != "route"


def test_one_probe_per_read(d, monkeypatch):
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad"})
    n = []
    real = output._look_full
    monkeypatch.setattr(output, "_look_full", lambda *a, **k: n.append(1) or real(*a, **k))
    hold.barge_policy("call:3", route="speaker", settings=SET, d=d)
    assert len(n) == 1


def test_cli_what_if_writes_nothing(d, tmp_path, capsys, monkeypatch):
    fake_probe(monkeypatch, {"calls": [3], "agent": "ipad"})
    f = tmp_path / "mouth.json"
    f.write_text(json.dumps(SET))
    before = f.read_bytes()
    assert cli.main(["barge", "--call", "call:3", "--route", "speaker", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["words_scope"] == "route"
    assert f.read_bytes() == before
    assert not (d / "barge.json").exists()


def test_cli_route_with_write_exits_2(d, tmp_path, capsys):
    assert cli.main(["barge", "off", "--call", "call:3", "--route", "speaker"]) == 2
    assert not (d / "barge.json").exists()
    assert cli.main(["barge", "--route", "speaker"]) == 2
