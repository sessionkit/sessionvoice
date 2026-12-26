"""A flow line is handed to its lane whole (flow bars, step 4, part 1).

The lane takes every block of the render at once and is sealed (``MixLane.write_whole``),
so its last frame is known before it begins. The player then feeds nothing: it watches
the line play out for a stop or a barge-in, and reads where the line is from what the
mixer has taken, not from what was written. Nothing heard changes.

The rig is test_mouth_flow.py's: a mapped song of clicks on a recording output, and a
fake Kokoro whose render carries its stress as one negative sample.
"""
from __future__ import annotations

import pytest

import mouth
from mouth import flow, hold, output

from test_mouth_bed import env, wait_for  # noqa: F401 - fixture
from test_mouth_flow import SR, off_the_beat, rig  # noqa: F401 - fixture


@pytest.fixture
def lanes(monkeypatch):
    """How each speech lane was fed: ``whole`` (frames per write_whole), ``blocks``
    (write calls on a speech lane)."""
    got = {"whole": [], "blocks": 0}
    real_whole, real_write = output.MixLane.write_whole, output.MixLane.write

    def whole(self, blocks):
        blocks = list(blocks)
        got["whole"].append(sum(len(b) for b in blocks))
        return real_whole(self, blocks)

    def write(self, block):
        if self.kind == "speech":
            got["blocks"] += 1
        return real_write(self, block)
    monkeypatch.setattr(output.MixLane, "write_whole", whole)
    monkeypatch.setattr(output.MixLane, "write", write)
    return got


def test_a_flow_line_is_handed_whole_and_lands_as_before(rig, lanes):
    m = rig.music()
    u = rig.line("line 700 6000")
    w = rig.end(m)
    r = rig.said()[u]
    assert r["flow"]["hold"] == flow.HOLD and r["reason"] == "done" and not r["cut"]
    assert lanes["whole"] == [700 + 6000] and lanes["blocks"] == 0
    assert off_the_beat(w, m) == [0]
    assert r["played_s"] == pytest.approx((700 + 6000) / SR, abs=0.01)


def test_a_stop_still_cuts_a_line_handed_whole(rig, lanes):
    """With nothing left to write, the player watches: a stop in the middle of a 3 s line
    cuts it there, not at its end."""
    m = rig.music()
    u = rig.line("line 500 72000", wait=False)
    assert wait_for(lambda: any(r.get("utt") == u for r in _saying(rig)), 8.0)
    mouth.stop(d=rig.env.d)
    assert wait_for(lambda: u in rig.said(), 8.0)
    rig.end(m)
    r = rig.said()[u]
    assert r["cut"] is True and r["played_s"] < 2.0, r


def _saying(rig) -> list:
    from test_mouth_bed import rows
    return [r for r in rows(rig.env) if r["kind"] == "saying"]


def test_the_barge_window_follows_what_played_not_what_was_written(rig, lanes, monkeypatch):
    """The echo window (hold.near) is placed from the lane's frames played. Was: from
    frames written, which for a line handed whole is its end from the first poll."""
    monkeypatch.setattr(hold, "barge_device", lambda name, **_: True)
    at: list = []
    real_near = hold.near

    def near(text, played_s, est):
        at.append(played_s)
        return real_near(text, played_s, est)
    monkeypatch.setattr(hold, "near", near)
    m = rig.music()
    u = rig.line("line 500 48000")                             # 2 s
    rig.end(m)
    assert rig.said()[u]["flow"]["hold"] == flow.HOLD
    assert at and at[0] < 0.5, at[:5]                           # not the line's end at once
    assert at == sorted(at) and at[-1] > 1.0, at[-5:]           # and it moves with the line
