"""The song clock: ``Bed.clock`` on a fake lane (song_s is the item's start plus the frames
played over the rate; held while not moving), and ``mouth status``'s ``now`` from a
``bed.json`` row whose song has a beat map. No audio, no player; tmp paths only."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import mouth
from mouth import bed, songmap

SR = 24000
GRID = {"version": 1, "grid": "line", "beat_s": 0.5, "bar_s": 2.0, "bar1_s": 1.0,
        "beats_per_bar": 4, "bpm": 120.0}


def _bed(start, out=None, started_t=None):
    b = object.__new__(bed.Bed)   # no thread, no device: only what clock() reads
    b.item = {"file": "/x/song.wav", "start": start}
    b._out, b._sr, b.started_t = out, (SR if out is not None else None), started_t
    return b


def test_song_s_is_the_start_plus_the_frames_played():
    lane = SimpleNamespace(frames_played=3 * SR, closed=False)
    c = _bed(31.5, lane, started_t=100.0).clock()
    assert c["song_s"] == pytest.approx(34.5) and c["held"] is False
    lane.frames_played = 4 * SR + SR // 2
    c2 = _bed(31.5, lane, started_t=100.0).clock()
    assert c2["song_s"] == pytest.approx(36.0) and c2["held"] is False   # it moves
    assert c2["song_s_t"] >= c["song_s_t"]


def test_held_before_it_starts_and_once_closed():
    assert _bed(5.0).clock()["held"] is True                     # no lane yet
    lane = SimpleNamespace(frames_played=0, closed=False)
    c = _bed(5.0, lane, started_t=None).clock()                   # its lane, not begun
    assert c["held"] is True and c["song_s"] is None
    lane.closed = True
    lane.frames_played = 2 * SR
    c = _bed(5.0, lane, started_t=100.0).clock()
    assert c["held"] is True and c["song_s"] == pytest.approx(7.0)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    d = tmp_path / "mouth"
    d.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(d))
    return d


def test_status_now_names_the_bar_and_beat_now_of_gives(home, monkeypatch):
    monkeypatch.setattr(mouth.beats, "read", lambda path, d=None: GRID)
    row = {"utt": "m1", "device": "dev", "key": "dev", "file": "/x/song.wav",
           "started_t": 1.0, "song_s": 7.6, "song_s_t": 1.0, "held": True}
    (home / "bed.json").write_text(json.dumps({"dev": row}))
    rows = mouth._music(home)
    assert len(rows) == 1
    r = rows[0]
    assert r["now"] == songmap.now_of(GRID, 7.6) == {"bar": 4, "beat": 2, "song_s": 7.6}
    assert (r["song_s"], r["held"]) == (7.6, True)


def test_status_has_no_now_without_a_beat_map(home, monkeypatch):
    monkeypatch.setattr(mouth.beats, "read", lambda path, d=None: None)
    row = {"utt": "m1", "device": "dev", "file": "/x/song.wav", "song_s": 7.6,
           "song_s_t": 1.0, "held": True}
    (home / "bed.json").write_text(json.dumps({"dev": row}))
    assert "now" not in mouth._music(home)[0]
