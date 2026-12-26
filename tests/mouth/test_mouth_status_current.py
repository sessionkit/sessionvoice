"""Slice 4: `mouth status` barge.current says if his words cut a line on this output."""
from __future__ import annotations

import pytest

import mouth
from mouth import bargeswitch, coreaudio, hold
from tests import env_fence
from tests._anchor import ANCHOR

T0 = ANCHOR.timestamp()


@pytest.fixture
def d(tmp_path, monkeypatch):
    m = tmp_path / "mouth"
    m.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(m))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("MOUTH_SESSION_BIN", "")
    for k in ("MOUTH_SETTINGS", "MOUTH_BARGE_WORDS", "MOUTH_BARGE_DEVICES"):
        env_fence.delenv(monkeypatch, k)
    monkeypatch.setattr(bargeswitch, "clock", lambda: T0)
    return m


def out(monkeypatch, name):
    monkeypatch.setattr(coreaudio, "default_output_name", lambda: name)


def test_speakers_not_a_barge_device(d, monkeypatch):
    out(monkeypatch, "B1")
    c = hold.barge_current(d, T0)
    assert c["output"] == "B1" and c["gate"] is False and c["can_cut"] is False
    assert c["why"] == "no cut on B1: the output is not a barge device"


def test_airpods_with_two_words(d, monkeypatch):
    out(monkeypatch, "AirPods Pro")
    bargeswitch.set(d, words=2, for_s=600, now=T0)
    c = hold.barge_current(d, T0)
    assert c["can_cut"] is True and c["words"] == 2 and c["gate"] is True
    assert c["why"] == f"2 words cut a line on AirPods Pro ({c['words_scope']})"


def test_airpods_device_override_off(d, monkeypatch):
    out(monkeypatch, "AirPods Pro")
    bargeswitch.set(d, words=2, for_s=600, now=T0)
    bargeswitch.set(d, words="off", for_s=600, now=T0, scope="device", key="AirPods Pro")
    c = hold.barge_current(d, T0)
    assert c["can_cut"] is False and c["words"] is None and c["words_scope"] == "device"
    assert c["gate"] is True
    assert c["why"] == "no cut on AirPods Pro: barge-in off by device"


def test_no_output(d, monkeypatch):
    out(monkeypatch, None)
    c = hold.barge_current(d, T0)
    assert c["can_cut"] is False and c["output"] is None and c["why"] == "no current output"


def test_explicit_output_name_skips_coreaudio(d, monkeypatch):
    def boom():
        raise AssertionError("asked coreaudio")
    monkeypatch.setattr(coreaudio, "default_output_name", boom)
    assert hold.barge_current(d, T0, output_name="AirPods Pro")["can_cut"] is True


def test_status_carries_current(d, monkeypatch):
    out(monkeypatch, "AirPods Pro")
    st = mouth.status(d)["barge"]
    assert st["current"] == hold.barge_current(d)
    assert st["current"]["output"] == "AirPods Pro"
    assert "words" in st and "words_scope" in st   # host block unchanged
