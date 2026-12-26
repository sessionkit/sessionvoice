"""mouth map: build and render a song's map, now before bar 1, the levels line, exit codes.
Small hand-made grids, no audio; every path is under tmp_path."""

from __future__ import annotations

import io
import json

import pytest

from mouth import songmap

GRID = {"version": 1, "grid": "line", "beat_s": 0.5, "bar_s": 2.0, "bar1_s": 1.0,
        "beats_per_bar": 4, "bpm": 120.0, "fit": {"by": "beat_this", "span_s": [1.0, 181.0]}}


def test_build_names_tempo_bars_length_and_now():
    m = songmap.build(GRID, 7.6, {"title": "Song", "duration_s": 181.0})
    assert m["meter"] == "4/4" and m["bpm"] == 120.0
    assert m["bars"] == 90                      # bars 1..90 start before 181 s
    assert m["now"] == {"bar": 4, "beat": 2, "song_s": 7.6}   # bar 4 at 7.0, beat 2 at 7.5
    assert m["levels"] == {"grid": "beat_this", "sections": None, "words": None}


def test_render_text_form():
    m = songmap.build(GRID, 7.6, {"title": "Song", "duration_s": 181.0})
    lines = songmap.render(m).splitlines()
    assert lines[0] == "Song   4/4   120 bpm   90 bars   3:01"
    assert lines[1] == "now    bar 4.2"
    assert lines[-1] == "levels: grid by beat_this; sections none; words none"


def test_before_bar_one_is_never_bar_zero():
    now = songmap.now_of(GRID, 0.4)
    assert now == {"bar": None, "before_bar1": True, "song_s": 0.4}
    m = songmap.build(GRID, 0.4, {"title": "Song", "duration_s": 181.0})
    assert songmap.render(m).splitlines()[1] == "now    before bar 1"
    assert songmap.now_of(GRID, 1.0)["bar"] == 1     # on the downbeat: bar 1, beat 1
    assert songmap.now_of(GRID, 1.0)["beat"] == 1


def test_a_file_has_no_now_line_and_a_kick_map_names_its_maker():
    g = {**GRID, "fit": {"by": "kicks", "span_s": [1.0, 60.0]}}
    m = songmap.build(g, None, {"title": "Song", "duration_s": None})
    text = songmap.render(m).splitlines()
    assert len(text) == 2 and not text[1].startswith("now")
    assert text[-1] == "levels: grid by kicks; sections none; words none"


def test_now_advances_by_wall_time_unless_held():
    row = {"song_s": 10.0, "song_s_t": 100.0, "held": False}
    assert songmap.now_s(row, 102.5) == pytest.approx(12.5)
    assert songmap.now_s({**row, "held": True}, 102.5) == 10.0
    assert songmap.now_s({"song_s": None}, 1.0) is None


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    d = tmp_path / "mouth"
    d.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(d))
    return tmp_path


def test_no_song_playing_and_no_file_exits_1(home):
    err = io.StringIO()
    assert songmap.main(None, d=home / "mouth", out=io.StringIO(), err=err) == 1
    assert "no song is playing" in err.getvalue()


def test_a_file_with_no_grid_exits_1(home, monkeypatch):
    monkeypatch.setattr(songmap._beats, "read", lambda path, d=None: None)
    f = home / "song.wav"
    f.write_bytes(b"")
    err = io.StringIO()
    assert songmap.main(str(f), out=io.StringIO(), err=err) == 1
    assert "no beat map" in err.getvalue()


def test_a_file_with_a_grid_shows_its_map(home, monkeypatch):
    monkeypatch.setattr(songmap._beats, "read", lambda path, d=None: GRID)
    f = home / "tune.wav"
    f.write_bytes(b"")
    out = io.StringIO()
    assert songmap.main(str(f), as_json=True, out=out, err=io.StringIO()) == 0
    m = json.loads(out.getvalue())
    assert m["title"] == "tune" and m["now"] is None and m["bars"] == 90


def test_the_song_playing_shows_now(home, monkeypatch):
    row = {"file": str(home / "tune.wav"), "song_s": 7.6, "song_s_t": 0.0, "held": True}
    monkeypatch.setattr(songmap, "playing", lambda d, device=None: row)
    monkeypatch.setattr(songmap._beats, "read", lambda path, d=None: GRID)
    out = io.StringIO()
    assert songmap.main(None, d=home / "mouth", out=out, err=io.StringIO()) == 0
    assert out.getvalue().splitlines()[1] == "now    bar 4.2"
