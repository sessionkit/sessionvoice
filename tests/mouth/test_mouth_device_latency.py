"""The mouth's device stream asks for 0.2 s of buffer, not PortAudio's 15-25 ms
default, so a callback the host runs late still finds audio queued (a
crackle was heard).
$MOUTH_DEVICE_LATENCY_S sets it. What reads the latency afterwards (the duck's
lead, drain's wait) reads what the device GRANTED, the stream's own ``latency``.
No PortAudio here: a fake that records what it was asked for.
"""

from __future__ import annotations

import pytest
from test_mouth import FakeSd

from mouth import output


class AskedSd(FakeSd):
    """Records each OutputStream's ``latency``; its stream grants ``grant``
    (or what was asked, when ``grant`` is None) and never calls back."""

    def __init__(self, grant=None):
        self.asked = []
        self.grant = grant

    def OutputStream(self, *, device, samplerate, channels, dtype, callback, latency=None):
        self.asked.append(latency)
        granted = self.grant if self.grant is not None else latency

        class S:
            def __init__(s):
                s.latency = granted

            def start(s):
                pass

            def abort(s):
                pass

            def close(s):
                pass

        return S()


def opened(monkeypatch, sd):
    monkeypatch.setattr(output, "_sd", lambda: sd)
    out = output.DeviceOut("MacBook Pro Speakers", 24000)
    out.abort()
    return out


def test_the_stream_asks_for_a_fifth_of_a_second(monkeypatch):
    monkeypatch.delenv("MOUTH_DEVICE_LATENCY_S", raising=False)
    sd = AskedSd()
    out = opened(monkeypatch, sd)
    assert sd.asked == [0.2] and output.DeviceOut.latency_s == 0.2
    assert out.latency == pytest.approx(0.2) and out.duck.ahead_s == pytest.approx(0.2)


def test_the_setting_chooses_it(monkeypatch):
    monkeypatch.setenv("MOUTH_DEVICE_LATENCY_S", "0.05")
    sd = AskedSd()
    opened(monkeypatch, sd)
    assert sd.asked == [0.05]


def test_an_empty_setting_is_the_default(monkeypatch):
    monkeypatch.setenv("MOUTH_DEVICE_LATENCY_S", "")
    sd = AskedSd()
    opened(monkeypatch, sd)
    assert sd.asked == [0.2]


def test_what_follows_reads_what_the_device_granted(monkeypatch):
    """CoreAudio may round the ask; the duck and drain go by the stream's answer."""
    monkeypatch.delenv("MOUTH_DEVICE_LATENCY_S", raising=False)
    sd = AskedSd(grant=0.1876)
    out = opened(monkeypatch, sd)
    assert sd.asked == [0.2]
    assert out.latency == pytest.approx(0.1876) and out.duck.ahead_s == pytest.approx(0.1876)
