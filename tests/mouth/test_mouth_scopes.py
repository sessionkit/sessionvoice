"""Slice 1a: scoped switch files for barge, duck and flow."""
import json

import pytest

from mouth import bargeswitch, duckswitch, flowswitch, scopes
from tests._anchor import ANCHOR

T = ANCHOR.timestamp()
DAY = 86400.0

SWITCHES = [
    ("barge", bargeswitch, {"words": 3}, "barge.json"),
    ("duck", duckswitch, {"on": False}, "duck.json"),
    ("flow", flowswitch, {}, "flow.json"),
]
ids = [s[0] for s in SWITCHES]


def test_fold_key():
    assert scopes.fold_key("B1") == "b1"
    assert scopes.fold_key("  Usb Mic #2!! ") == "usb-mic-2"
    assert scopes.fold_key("call:3") == "call-3"
    assert scopes.fold_key("a.b_c-d") == "a.b_c-d"
    for bad in ("", "!!!", "---"):
        with pytest.raises(ValueError):
            scopes.fold_key(bad)


def test_scope_of():
    assert scopes.scope_of() == ("host", None)
    assert scopes.scope_of(call="call:12") == ("call", "call:12")
    assert scopes.scope_of(device="call:7") == ("call", "call:7")
    assert scopes.scope_of(device="B1") == ("device", "B1")
    for bad in ("call:", "call:x", "3", "call:1a"):
        with pytest.raises(ValueError):
            scopes.scope_of(call=bad)
    with pytest.raises(ValueError):
        scopes.scope_of(device="B1", call="call:1")


def test_path_for(tmp_path):
    assert scopes.path_for(tmp_path, "barge.json") == tmp_path / "barge.json"
    assert scopes.path_for(tmp_path, "barge.json", "device", "B1") == \
        tmp_path / "scopes" / "barge" / "device--b1.json"
    assert scopes.path_for(tmp_path, "flow.json", "call", "call:3") == \
        tmp_path / "scopes" / "flow" / "call--call-3.json"
    with pytest.raises(ValueError):
        scopes.path_for(tmp_path, "barge.json", "planet", "x")
    with pytest.raises(ValueError):
        scopes.path_for(tmp_path, "barge.json", "device")
    with pytest.raises(ValueError):
        scopes.path_for(tmp_path, "barge.json", "call", None)


def test_chain():
    assert scopes.chain(None) == [("host", None)]
    assert scopes.chain("call:4") == [("call", "call:4"), ("host", None)]
    assert scopes.chain("B1") == [("device", "B1"), ("host", None)]


def test_write_json_leaves_no_part(tmp_path):
    p = tmp_path / "a" / "b" / "x.json"
    scopes.write_json(p, {"k": 1})
    assert json.loads(p.read_text()) == {"k": 1}
    assert [f.name for f in p.parent.iterdir()] == ["x.json"]


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_device_set_leaves_host_alone(tmp_path, name, mod, kw, fn):
    rec = mod.set(tmp_path, now=T, scope="device", key="B1", **kw)
    f = tmp_path / "scopes" / name / "device--b1.json"
    assert json.loads(f.read_text()) == rec
    assert rec["scope"] == "device" and rec["key"] == "B1"
    assert not (tmp_path / fn).exists()
    assert mod.state(tmp_path, T + 1) is None
    assert mod.state(tmp_path, T + 1, scope="device", key="B1") is not None


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_device_one_off_expires_host_unchanged(tmp_path, name, mod, kw, fn):
    mod.set(tmp_path, now=T - 5, by="host", **kw)
    before = mod.state(tmp_path, T + 61)
    host_before = mod.state(tmp_path, T)
    mod.set(tmp_path, now=T, for_s=60, scope="device", key="B1", **kw)
    assert mod.state(tmp_path, T + 59, scope="device", key="B1") is not None
    assert mod.state(tmp_path, T + 61, scope="device", key="B1") is None
    assert mod.state(tmp_path, T + 61) == before
    assert mod.state(tmp_path, T) == host_before
    assert json.loads((tmp_path / fn).read_text())["set_t"] == T - 5


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_call_set_without_for_lasts(tmp_path, name, mod, kw, fn):
    mod.set(tmp_path, now=T, scope="call", key="call:3", **kw)
    f = tmp_path / "scopes" / name / "call--call-3.json"
    raw = json.loads(f.read_text())
    assert "until" in raw and raw["until"] is None
    assert mod.state(tmp_path, T + 7 * DAY, scope="call", key="call:3") is not None
    sh = mod.shown(tmp_path, T + 10, scope="call", key="call:3")
    assert sh["until_call_ends"] is True and "remaining_s" not in sh
    assert sh["scope"] == "call" and sh["key"] == "call:3"


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_call_for_s_has_until_and_host_null_is_invalid(tmp_path, name, mod, kw, fn):
    rec = mod.set(tmp_path, now=T, for_s=30, scope="call", key="call:3", **kw)
    assert rec["until"] == T + 30
    assert mod.state(tmp_path, T + 31, scope="call", key="call:3") is None
    # a null until on a non-call record is no record
    (tmp_path / fn).write_text(json.dumps({**mod.set(tmp_path, now=T, **kw), "until": None}))
    assert mod.read(tmp_path) is None


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_shown_gone_call_is_none_and_file_stays(tmp_path, name, mod, kw, fn):
    mod.set(tmp_path, now=T, scope="call", key="call:3", **kw)
    f = tmp_path / "scopes" / name / "call--call-3.json"
    out = mod.shown(tmp_path, T, scope="call", key="call:3", live_calls={"call:4"})
    assert out == ({"on": False} if name == "flow" else None)
    assert f.exists()
    assert mod.shown(tmp_path, T, scope="call", key="call:3", live_calls={"call:3"})


def _age(tmp_path, name, scope, key, age):
    p = scopes.path_for(tmp_path, f"{name}.json", scope, key)
    scopes.write_json(p, {"set_t": T - age, "until": None})
    return p


def test_prune_calls(tmp_path):
    old = _age(tmp_path, "barge", "call", "call:1", 2 * DAY)
    new = _age(tmp_path, "barge", "call", "call:2", 3600)
    dev = _age(tmp_path, "barge", "device", "b1", 2 * DAY)
    other = _age(tmp_path, "duck", "call", "call:1", 2 * DAY)
    bad = tmp_path / "scopes" / "barge" / "call--call-9.json"
    bad.write_text("{nope")
    host = tmp_path / "barge.json"
    host.write_text("{}")
    assert scopes.prune_calls(tmp_path, "barge.json", T) == 2
    assert not old.exists() and not bad.exists()
    assert new.exists() and dev.exists() and other.exists() and host.exists()
    assert scopes.prune_calls(tmp_path / "none", "barge.json", T) == 0


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_set_prunes_old_call_files(tmp_path, name, mod, kw, fn):
    old = _age(tmp_path, name, "call", "call:1", 2 * DAY)
    mod.set(tmp_path, now=T, scope="device", key="B1", **kw)
    assert not old.exists()


@pytest.mark.parametrize("name,mod,kw,fn", SWITCHES, ids=ids)
def test_no_scope_args_unchanged(tmp_path, name, mod, kw, fn):
    assert mod.path(tmp_path) == tmp_path / fn
    rec = mod.set(tmp_path, now=T, for_s=100, by="me", **kw)
    assert json.loads((tmp_path / fn).read_text()) == rec
    assert "scope" not in rec and "key" not in rec
    assert rec["until"] == T + 100 and rec["by"] == "me"
    assert mod.read(tmp_path) == rec
    assert mod.state(tmp_path, T + 99) == rec and mod.state(tmp_path, T + 100) is None
    if name != "duck":
        sh = mod.shown(tmp_path, T + 10)
        assert sh["remaining_s"] == 90 and "scope" not in sh and "until_call_ends" not in sh
        assert sh["by"] == "me"
    else:
        assert duckswitch.shown(tmp_path, T + 10) == {
            "on": False, "until": duckswitch._local(T + 100), "remaining_s": 90, "by": "me"}
    assert mod.reset(tmp_path) is True and mod.reset(tmp_path) is False
    assert mod.read(tmp_path) is None


def test_duck_cache_is_per_scope(tmp_path):
    duckswitch.set(tmp_path, on=True, now=T)
    duckswitch.set(tmp_path, on=False, now=T, scope="device", key="B1")
    assert duckswitch.read(tmp_path)["on"] is True
    assert duckswitch.read(tmp_path, scope="device", key="B1")["on"] is False
    assert duckswitch.read(tmp_path)["on"] is True


def test_flow_on_scoped(tmp_path):
    flowswitch.set(tmp_path, now=T, scope="device", key="B1")
    assert flowswitch.on(tmp_path, T + 1) is False
    assert flowswitch.on(tmp_path, T + 1, scope="device", key="B1") is True


def test_bad_scope_writes_nothing(tmp_path):
    with pytest.raises(ValueError):
        bargeswitch.set(tmp_path, words=2, scope="device")
    with pytest.raises(ValueError):
        flowswitch.set(tmp_path, scope="moon", key="x")
    assert list(tmp_path.iterdir()) == []
