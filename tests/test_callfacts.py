"""ears.callfacts: Ears-Rule and the Ears-Said headers for a call's line, for the bridge."""

import json
from datetime import datetime

import pytest

from ears import callfacts, heard

SID = "5e1d2c3b-4a59-4f68-8a7b-9c0d1e2f3a4b"
START = datetime(2030, 6, 9, 13, 0, 0).timestamp()      # local midday: one day's log


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "home").mkdir()
    (tmp_path / "tmp").mkdir()
    monkeypatch.delenv("EARS_WAKE", raising=False)
    monkeypatch.setenv("EARS_MAIL_DOMAIN", "D")
    callfacts._RULES.clear()
    return tmp_path


@pytest.fixture
def wake(tmp_path):
    p = tmp_path / "wake.json"
    p.write_text(json.dumps({"seats": {"tess": {}, "ivy": {}}}))
    return p


def iso(t):
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")


def said(t, **kw):
    return {"kind": "said", "utt": "u1", "agent": "ivy", "ts": iso(t), "session": SID,
            "played_s": 1.0, "requested_ts": iso(t - 5), "mail_id": "<l1@hub>", **kw}


def write_log(tmp_path, rows, raw=None):
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    p = heard.log_path(datetime.fromtimestamp(START).date(), logs)
    p.write_text(raw if raw is not None else "".join(json.dumps(r) + "\n" for r in rows))
    return logs


def test_a_call_by_name_gives_ears_rule(tmp_path, wake):
    f = callfacts.facts("hey Tess, are you there", START, wake_file=wake,
                        log_dir=tmp_path / "none")
    assert f == {"Ears-Rule": "tess@D=call"}


def test_a_standby_gives_standby(tmp_path, wake):
    f = callfacts.facts("Tess, stand by", START, wake_file=wake, log_dir=tmp_path / "none")
    assert f["Ears-Rule"] == "tess@D=standby"


def test_a_line_100s_before_gives_the_three_said_headers(tmp_path, wake):
    logs = write_log(tmp_path, [said(START - 100)])
    f = callfacts.facts("so what now", START, wake_file=wake, log_dir=logs)
    assert f["Ears-Said"] == f"{SID}@D={iso(START - 100)}"
    assert f["Ears-Said-Asked"] == f"{SID}@D={iso(START - 105)}"
    assert f["Ears-Said-Id"] == f"{SID}@D=<l1@hub>"
    assert "Ears-Rule" not in f


@pytest.mark.parametrize("row", [said(START - 700), said(START + 3), said(START - 100, lane="file")],
                         ids=["700s-before", "ended-after-start", "bed"])
def test_rows_that_do_not_count_give_no_said(tmp_path, wake, row):
    logs = write_log(tmp_path, [row])
    assert callfacts.facts("so what now", START, wake_file=wake, log_dir=logs) == {}


def test_no_wake_file_gives_no_rule_and_still_said(tmp_path):
    logs = write_log(tmp_path, [said(START - 100)])
    f = callfacts.facts("hey Tess", START, wake_file=tmp_path / "missing.json", log_dir=logs)
    assert "Ears-Rule" not in f
    assert set(f) == {"Ears-Said", "Ears-Said-Asked", "Ears-Said-Id"}


def test_a_bad_wake_file_gives_no_rule(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert callfacts.facts("hey Tess", START, wake_file=bad, log_dir=tmp_path / "x") == {}


def test_a_log_that_is_not_json_gives_nothing_and_no_exception(tmp_path):
    logs = write_log(tmp_path, [], raw="this is not json\n{{{\n\x00\x01\n")
    assert callfacts.facts("so", START, wake_file=tmp_path / "missing.json", log_dir=logs) == {}


def test_the_keeper_is_loaded_once_over_two_calls(tmp_path, wake, monkeypatch):
    import importlib.util
    calls = []
    real = importlib.util.spec_from_file_location

    def counting(name, *a, **kw):
        calls.append(name)
        return real(name, *a, **kw)

    monkeypatch.setattr(callfacts, "_KEEPER", None)
    monkeypatch.setattr(importlib.util, "spec_from_file_location", counting)
    callfacts.facts("hey Tess", START, wake_file=wake, log_dir=tmp_path / "x")
    callfacts.facts("hey Ivy", START, wake_file=wake, log_dir=tmp_path / "x")
    assert calls.count("ears._callfacts_keeper") == 1


def test_the_rules_reload_when_the_wake_file_changes(tmp_path, wake):
    import os
    assert callfacts.facts("hey Vera", START, wake_file=wake, log_dir=tmp_path / "x") == {}
    wake.write_text(json.dumps({"seats": {"vera": {}}}))
    st = os.stat(wake)
    os.utime(wake, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    f = callfacts.facts("hey Vera", START, wake_file=wake, log_dir=tmp_path / "x")
    assert f == {"Ears-Rule": "vera@D=call"}
