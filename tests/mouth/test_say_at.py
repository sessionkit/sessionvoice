"""mouth say --at: the spot parsed, slot_at on the asked bar and beat, +N from now's bar,
a past spot refused (exit 2), a missed spot not spoken (missed_at), queue order kept, and
no grid refused. Small hand-made grids; the player cases use test_mouth_flow's rig (a fake
voice, a recording output, tmp paths only)."""

from __future__ import annotations

import pytest

import mouth
from mouth import __main__ as cli
from mouth import flow, songmap

from test_mouth_bed import env  # noqa: F401 - fixture
from test_mouth_flow import BAR1_S, BAR_S, GRID, SR, by_ear, rig, wait_for  # noqa: F401


def test_spots_parse():
    assert songmap.parse_spot("12") == ("bar", 12, 1)
    assert songmap.parse_spot("12.3") == ("bar", 12, 3)
    assert songmap.parse_spot("+2") == ("ahead", 2, 1)
    for bad in ("0", "1.0", "+0", "+", "x", "1.2.3", "-3", ""):
        with pytest.raises(ValueError):
            songmap.parse_spot(bad)


def test_slot_at_lands_on_the_asked_bar_and_beat_and_slot_is_unchanged():
    m = flow.Music(None, None, "song", GRID, 0.0, SR)
    f, bar, t = flow.slot_at(m, 0, 500, 5, 3)
    assert bar == 5 and t == pytest.approx(BAR1_S + 4 * BAR_S + 2 * BAR_S / 4)
    assert f == int(round(t * SR)) - 500
    assert flow.slot(m, 1000, 500) == (3288 - 500, 1, BAR1_S)   # the first downbeat, as before
    with pytest.raises(flow.Missed):
        flow.slot_at(m, f + 1, 500, 5, 3)                      # never a later bar instead


def test_plus_n_counts_from_now_bars_downbeat():
    g = {"grid": "line", "beat_s": 0.5, "bar_s": 2.0, "bar1_s": 1.0, "beats_per_bar": 4}
    assert songmap.resolve_spot(g, 7.6, "+1") == (5, 1)          # now bar 4.2
    assert songmap.resolve_spot(g, 7.6, "+3") == (7, 1)
    assert songmap.resolve_spot(g, 0.2, "+1") == (1, 1)          # before bar 1: bar 0 + 1
    assert songmap.resolve_spot(g, 7.6, "4.3") == (4, 3)         # later in this bar


def test_a_past_spot_is_refused_naming_where_the_song_is():
    g = {"grid": "line", "beat_s": 0.5, "bar_s": 2.0, "bar1_s": 1.0, "beats_per_bar": 4}
    with pytest.raises(songmap.Past, match=r"now bar 4\.2"):
        songmap.resolve_spot(g, 7.6, "4.2")
    with pytest.raises(songmap.Past):
        songmap.resolve_spot(g, 7.6, "2")


@pytest.fixture
def cli_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("MOUTH_DIR", str(tmp_path / "mouth"))
    (tmp_path / "mouth").mkdir()
    said = []
    monkeypatch.setattr(cli, "say", lambda *a, **k: said.append((a, k)) or {"utt": "u1"})
    monkeypatch.setattr(cli, "_can_play", lambda device: True)
    return said


def test_cli_refuses_a_past_spot_with_exit_2(cli_home, monkeypatch, capsys):
    g = {"grid": "line", "beat_s": 0.5, "bar_s": 2.0, "bar1_s": 1.0, "beats_per_bar": 4}
    row = {"file": "/x/song.wav", "song_s": 7.6, "song_s_t": 0.0, "held": True}
    monkeypatch.setattr(songmap, "playing", lambda d, device=None: row)
    monkeypatch.setattr(songmap._beats, "read", lambda p, d=None: g)
    assert cli.main(["say", "--at", "3", "hi"]) == 2
    assert "now bar 4.2" in capsys.readouterr().err and not cli_home
    assert cli.main(["say", "--at", "+2", "hi"]) == 0
    assert cli_home[-1][1]["extra"] == {"at": "6.1"}


def test_cli_refuses_no_music_and_no_grid_with_exit_2(cli_home, monkeypatch, capsys):
    monkeypatch.setattr(songmap, "playing", lambda d, device=None: None)
    assert cli.main(["say", "--at", "3", "hi"]) == 2
    assert "music playing" in capsys.readouterr().err
    row = {"file": "/x/song.wav", "song_s": 7.6, "song_s_t": 0.0, "held": True}
    monkeypatch.setattr(songmap, "playing", lambda d, device=None: row)
    monkeypatch.setattr(songmap._beats, "read", lambda p, d=None: None)
    assert cli.main(["say", "--at", "3", "hi"]) == 2
    assert "beat map" in capsys.readouterr().err and not cli_home


def test_help_names_queue_order_and_plus_n(capsys):
    with pytest.raises(SystemExit):
        cli.main(["say", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "never jumps ahead" in text and "N bars after now's bar" in text


# -- the player: the line lands on its spot, or is filed missed -------------------------------

def test_an_at_line_lands_its_stress_on_the_asked_bar_and_beat(rig):
    m = rig.music()
    u = rig.line("line 700 600", extra={"at": "8.3"})
    rig.end(m)
    r = rig.said()[u]
    f = r["flow"]
    assert r["reason"] == "done" and f["bar"] == 8 and f["beat"] == 3, f
    t = BAR1_S + 7 * BAR_S + 2 * BAR_S / 4
    assert f["stress_frame"] == int(round(t * SR))


def test_a_spot_missed_by_the_time_the_line_is_ready_is_not_spoken(rig):
    m = rig.music()
    u = rig.line("line 700 600", extra={"at": "1"})   # bar 1 is 0.137 s in: long gone
    rig.end(m)
    r = rig.said()[u]
    assert r["reason"] == "missed" and r["missed_at"] == "1", r
    assert r["played_s"] == 0.0


def test_an_at_line_keeps_its_place_in_the_queue(rig):
    m = rig.music()
    a = rig.line("line 700 600", wait=False, extra={"at": "14"})
    b = rig.line("line 500 600", wait=False)
    assert wait_for(lambda: {a, b} <= set(rig.said()), 12.0)
    rig.end(m)
    fa, fb = rig.said()[a]["flow"], rig.said()[b]["flow"]
    assert fa["bar"] == 14
    assert fb["start_frame"] > fa["stress_frame"], "the plain line jumped ahead of the --at line"


# -- an --at line that cannot land is filed missed, never spoken at once ------------------

def _nothing_played(rig, u) -> None:
    """The line's stress is in no output the device opened (the mix, or one of its own)."""
    import numpy as np
    from test_mouth_flow import DEV, stresses

    for out in rig.env.outs.get(DEV, []):
        blocks = [np.asarray(b) for b in out.blocks]
        w = np.concatenate(blocks) if blocks else np.zeros(0)
        assert stresses(w) == [], f"{u} sounded: its stress is in an output"


def test_an_at_line_with_no_beat_map_at_its_turn_is_missed_not_spoken(rig):
    m = rig.music(mapped=False)
    u = rig.line("line 700 600", extra={"at": "8.3"})
    rig.end(m)
    r = rig.said()[u]
    assert r["reason"] == "missed" and r["missed_at"] == "8.3", r
    assert r["played_s"] == 0.0 and r["detail"], r
    _nothing_played(rig, u)


def test_an_at_line_whose_song_ends_before_its_spot_is_missed_not_spoken(rig):
    m = rig.music(seconds=4.0)
    u = rig.line("line 700 600", extra={"at": "40"})   # bar 40 is 15.7 s in: past the end
    assert wait_for(lambda: not m.th.is_alive() or u in rig.said(), 5.0)
    rig.end(m)
    r = rig.said()[u]
    assert r["reason"] == "missed" and r["missed_at"] == "40", r
    assert r["played_s"] == 0.0, r
    _nothing_played(rig, u)


# -- a line queued BEFORE an --at line ------------------------------------------------------

def _first_line_playing(rig, text):
    """Queue ``text`` and wait until it sounds: its flow record, from its saying row."""
    from test_mouth_bed import kind

    a = rig.line(text, wait=False)
    assert wait_for(lambda: a in kind(rig.env, "saying"), 8.0)
    return a, kind(rig.env, "saying")[a]["flow"]


def _bar_at_or_after(frame: int) -> int:
    """The first bar whose downbeat frame is at or after ``frame``."""
    k = 0
    while int(round((BAR1_S + k * BAR_S) * SR)) < frame:
        k += 1
    return k + 1


def test_an_at_spot_that_falls_while_the_line_before_plays_is_missed(rig):
    import numpy as np
    from test_mouth_flow import stresses

    m = rig.music()
    a, fa = _first_line_playing(rig, "line 500 72000")       # 3 s of sound
    a_last = fa["start_frame"] + 500 + 72000
    bar = _bar_at_or_after(fa["start_frame"] + 36000)        # mid-way through the first line
    assert int(round((BAR1_S + (bar - 1) * BAR_S) * SR)) < a_last - 9600
    b = rig.line("line 700 600", wait=False, extra={"at": str(bar)})
    assert wait_for(lambda: {a, b} <= set(rig.said()), 12.0)
    w = rig.end(m)
    ra, rb = rig.said()[a], rig.said()[b]
    assert ra["reason"] == "done", ra
    assert rb["reason"] == "missed" and rb["missed_at"] == str(bar), rb
    assert stresses(w) == [fa["stress_frame"]], "the --at line sounded over the first"
    assert isinstance(w, np.ndarray)


def test_an_at_spot_after_the_line_before_ends_lands_there(rig):
    m = rig.music()
    a, fa = _first_line_playing(rig, "line 500 48000")       # 2 s of sound
    a_last = fa["start_frame"] + 500 + 48000
    bar = _bar_at_or_after(a_last + 700 + 2 * 9600)
    b = rig.line("line 700 600", wait=False, extra={"at": str(bar)})
    assert wait_for(lambda: {a, b} <= set(rig.said()), 12.0)
    rig.end(m)
    rb = rig.said()[b]
    fb = rb["flow"]
    assert rb["reason"] == "done" and fb["bar"] == bar and fb["beat"] == 1, rb
    assert fb["stress_frame"] == int(round((BAR1_S + (bar - 1) * BAR_S) * SR))
    assert fb["start_frame"] > a_last


def test_place_after_never_opens_a_lane_inside_the_line_before(monkeypatch):
    """The earliest frame an --at line may take is the frame after the line before ends,
    not the mixer's head: a spot inside that line is missed, and no lane is asked for."""
    import numpy as np
    from types import SimpleNamespace

    from mouth import output, player

    asked = []
    monkeypatch.setattr(output, "open_output", lambda *a, **k: asked.append(k) or SimpleNamespace(
        write_whole=lambda subs: None, abort=lambda: None))
    mix = SimpleNamespace(head=lambda: 0)
    music = flow.Music(mix, None, "song.wav", GRID, 0.0, SR)
    synth = SimpleNamespace(located=SimpleNamespace(loc={"onset_s": 700 / SR}, s=0.1),
                            sample_rate=SR)
    shaped = ([np.zeros(2400, dtype=np.float32)], None, None)
    after = SimpleNamespace(last_frame=int(round((BAR1_S + 9 * BAR_S) * SR)))   # bar 10's downbeat
    item = {"utt": "u2", "text": "line 700 600", "device": "dev-flow", "at": "6"}
    assert player._place_after(item, synth, after, music, None, shaped=shaped) is None
    assert asked == [], "a lane was asked for inside the line before"
    item = {**item, "at": "12"}
    p = player._place_after(item, synth, after, music, None, shaped=shaped)
    assert p is not None and p.rec["bar"] == 12
    assert asked[-1]["start_frame"] > after.last_frame


# -- --at judges the line's own device's song -----------------------------------------------

def test_at_never_judges_another_devices_song(tmp_path, monkeypatch, capsys):
    import json

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    d = tmp_path / "mouth"
    d.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(d))
    monkeypatch.delenv("MOUTH_DEVICE", raising=False)
    said = []
    monkeypatch.setattr(cli, "say", lambda *a, **k: said.append(k) or {"utt": "u1"})
    monkeypatch.setattr(cli, "_can_play", lambda device: True)
    monkeypatch.setattr(mouth, "_player_running", lambda d: True)
    g = {"grid": "line", "beat_s": 0.5, "bar_s": 2.0, "bar1_s": 1.0, "beats_per_bar": 4}
    monkeypatch.setattr(songmap._beats, "read", lambda p, d=None: g)
    row = {"utt": "m1", "device": "Headphones", "key": "headphones", "file": "/x/song.wav",
           "song_s": 3.0, "song_s_t": 0.0, "held": True}
    (d / "bed.json").write_text(json.dumps({"headphones": row}))
    assert cli.main(["say", "--device", "speakers", "--at", "12", "hi"]) == 2
    assert "music playing" in capsys.readouterr().err and not said
    assert songmap.playing(d, "speakers") is None
    assert songmap.playing(d, "headphones")["utt"] == "m1"
    assert songmap.playing(d)["utt"] == "m1"          # mouth map, no FILE: the one row there is
    assert cli.main(["say", "--device", "Headphones", "--at", "12", "hi"]) == 0
    assert said[-1]["extra"] == {"at": "12.1"}
