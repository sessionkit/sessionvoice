"""The beat map from Beat This!: a steady song's line, a drifting song's own beats, and
what reads them (flow's slot, the ticks, the check) through one Grid.

The fit runs on beat lists, no audio and no model: three songs' lists as Beat This! gave
them (tests/fixtures/beat_this/, from the whole song) and planted ones, each
refusal with a planted case that must trip it. ``make`` runs with the runner faked
(``beats.beat_this``) and the install faked (``separator.beat_model``)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import numpy as np
import pytest

from mouth import beats, flow, separator, sidecar

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "beat_this"


def fixture(name: str) -> tuple[np.ndarray, np.ndarray]:
    r = json.loads((FIX / f"{name}.json").read_text())
    return np.asarray(r["beat_times"]), np.asarray(r["downbeat_times"])


def steady(bpm: float, start: float, n: int, jitter_ms: float = 4.0, seed: int = 1):
    """N beats at BPM from START, a downbeat on every fourth, on a 20 ms-ish wobble."""
    rnd = np.random.default_rng(seed)
    b = start + np.arange(n) * 60.0 / bpm + rnd.normal(0, jitter_ms / 1000.0, n)
    return b, b[::4].copy()


def changing(seed: int = 1):
    """64 beats at 100 BPM, then 64 at 120: a downbeat on every fourth throughout."""
    rnd = np.random.default_rng(seed)
    a = 2.0 + np.arange(64) * 0.6
    b = np.concatenate([a, a[-1] + 0.5 + np.arange(64) * 0.5])
    b = b + rnd.normal(0, 0.003, len(b))
    return b, b[::4].copy()


# -- the fit ----------------------------------------------------------------------------------

def test_a_steady_songs_beats_make_todays_line_and_the_vote_names_the_one():
    b, d = fixture("kick-push")
    m = beats.place_one(beats.fit_beats(b, d))
    assert m["grid"] == "line" and m["bpm"] == pytest.approx(94.81, abs=0.01)
    assert m["fit"]["by"] == "beat_this" and m["fit"]["beats_used"] >= 390
    assert m["fit"]["drift_ms"] <= beats.MAX_DRIFT_MS and m["fit"]["one_votes"] >= 0.95
    assert m["one"]["by"] == "beat_this"
    # the one is on a downbeat Beat This! found
    assert np.min(np.abs(d - m["one"]["t"])) < 0.02
    for k in ("bpm", "beat_s", "bar_s", "bar1_s", "beats_per_bar", "one"):
        assert k in m                                        # the keys flow and the ticks read


def test_a_missed_beat_does_not_break_the_line():
    b, d = steady(96, 1.0, 200)
    m = beats.fit_beats(np.delete(b, [57, 130]), d)
    assert m["grid"] == "line" and m["bpm"] == pytest.approx(96, abs=0.02)
    assert m["fit"]["beats_used"] == 198


def test_a_stray_downbeat_does_not_move_the_one():
    b, d = steady(96, 1.0, 200)
    d = np.sort(np.append(d, b[[42, 91]]))                   # two downbeats off the bar
    m = beats.place_one(beats.fit_beats(b, d))
    assert m["one"]["t"] == pytest.approx(b[0], abs=0.01)


def test_a_waltz_is_not_a_four_beat_line():
    b, _ = steady(150, 1.0, 120)
    g = beats.fit_beats(b, b[::3])                         # a downbeat on every third beat
    assert g["grid"] == "beats" and g["beats_per_bar"] == 3
    assert "do not agree on a one in 4" in g["fit"]["line"]


def test_with_no_downbeats_the_line_holds_and_its_one_is_a_guess():
    b, _ = steady(120, 1.0, 120)
    m = beats.place_one(beats.fit_beats(b, []))
    assert m["grid"] == "line" and m["fit"]["one_voters"] == 0
    assert m["beat"]["one"] == "guess" and m["one"]["by"] == "guess"


def test_downbeats_split_between_two_beats_make_a_list_not_a_line():
    b, _ = steady(120, 1.0, 120)
    d = np.concatenate([b[0:60:4], b[62:120:4]])            # the one moves two beats midway
    g = beats.fit_beats(b, d)
    assert g["grid"] == "beats" and "do not agree on a one" in g["fit"]["line"]
    assert g["bar_times"][15] == pytest.approx(b[62], abs=1e-3)   # the bars follow it


def test_a_drifting_song_keeps_its_own_beats_as_a_list():
    b, d = fixture("walk-of-life")
    g = beats.fit_beats(b, d)
    assert g["grid"] == "beats" and "line" in g["fit"]      # why the line did not hold
    assert g["beats_per_bar"] == 4 and g["fit"]["bars_at_length"] >= beats.LIST_BARS
    assert g["fit"]["regular"] >= beats.LIST_REGULAR
    m = beats.place_list(g, b)
    assert m["one"]["by"] == "beat_this" and m["one"]["t"] == pytest.approx(m["bar_times"][0])
    assert set(m["bar_times"]) <= set(np.round(b, 3))       # every bar starts on a beat


def test_a_tempo_change_is_a_list_whose_bars_follow_it():
    b, d = changing()
    m = beats.place_list(beats.fit_beats(b, d), b)
    assert m["grid"] == "beats"
    g = beats.Grid(m)
    early, late = g.downbeats(2.0, 30.0), g.downbeats(45.0, 70.0)
    assert np.median(np.diff(early)) == pytest.approx(2.4, abs=0.02)
    assert np.median(np.diff(late)) == pytest.approx(2.0, abs=0.02)


def test_a_song_with_no_steady_beat_is_refused_with_both_reasons():
    b, d = fixture("forty-years-on")
    with pytest.raises(beats.Refused) as e:
        beats.fit_beats(b, d)
    assert "as one line" in str(e.value) and "as a beat list" in str(e.value)


@pytest.mark.parametrize("fault, why", [
    ("irregular", "come regularly"),
    ("bars", "beats long"),
    ("few", "a map needs"),
])
def test_each_list_refusal_trips_on_its_planted_case(fault, why):
    b, d = changing()
    if fault == "irregular":                                 # every third interval far off
        b = b + np.where(np.arange(len(b)) % 3 == 0, 0.15, 0.0)
    elif fault == "bars":                                    # the downbeats 3, 4 and 5 apart
        idx = np.cumsum(np.tile([3, 4, 5], 12))
        d = b[idx[idx < len(b)]]
    else:
        b, d = b[:10], d[:3]
    with pytest.raises(beats.Refused, match=why):
        beats.fit_beats(b, d)


def test_a_named_one_moves_every_bar_by_the_same_beats():
    b, d = changing()
    m = beats.place_list(beats.fit_beats(b, d), b, one_s=float(b[9]) + 0.01)
    assert m["one"]["by"] == "named" and m["one"]["t"] == pytest.approx(b[9], abs=1e-3)
    assert m["bar_times"][:3] == pytest.approx([b[1], b[5], b[9]], abs=1e-3)


# -- the grid ---------------------------------------------------------------------------------

LINE = {"bar_s": 2.4, "bar1_s": 0.7, "beat_s": 0.6, "beats_per_bar": 4}


def test_a_line_grid_is_the_arithmetic_flow_did_before():
    g = beats.Grid(LINE)
    rnd = np.random.default_rng(3)
    for t in rnd.uniform(0, 200, 200):
        k = int(np.ceil((t - 0.7) / 2.4 - 1e-9))
        assert g.first_at(t) == k and g.downbeat(k) == pytest.approx(0.7 + k * 2.4)
        assert g.bar_at(t) == int(round((t - 0.7) / 2.4)) + 1
    assert beats.downbeats(LINE, 0.0, 6.0) == pytest.approx([0.7, 3.1, 5.5])
    assert g.beats(0.6, 1.95) == [(pytest.approx(0.7), True), (pytest.approx(1.3), False),
                                  (pytest.approx(1.9), False)]


def test_a_list_grid_numbers_bar_1_from_0_s_and_goes_on_past_both_ends():
    b, d = changing()
    m = beats.place_list(beats.fit_beats(b, d), b)
    g = beats.Grid(m)
    first = m["bar_times"][0]                                # 2.0 s, after 0
    assert g.k0 == 0 and g.downbeat(0) == pytest.approx(first) and m["bar1_s"] == pytest.approx(first)
    assert g.downbeat(-1) == pytest.approx(first - 2.4, abs=0.02)   # before: the first bars' length
    last = m["bar_times"][-1]
    assert g.downbeat(len(m["bar_times"])) == pytest.approx(last + 2.0, abs=0.02)
    for k in range(-3, len(m["bar_times"]) + 3):
        t = g.downbeat(k)
        assert g.first_at(t) == k and g.first_at(t + 0.01) == k + 1 and g.bar_at(t + 0.3) == k + 1


def test_a_list_grid_ticks_its_own_beats_and_its_bars_as_ones():
    b, d = changing()
    m = {**beats.place_list(beats.fit_beats(b, d), b), "beat_times": list(np.round(b, 3))}
    marks = beats.Grid(m).beats(40.0, 48.0)
    ts = [t for t, _ in marks]
    assert ts == pytest.approx(list(np.round(b[(b >= 40) & (b < 48)], 3)))
    ones = [t for t, one in marks if one]
    assert all(np.min(np.abs(np.asarray(m["bar_times"]) - t)) < 1e-6 for t in ones)
    assert len(ones) == pytest.approx(len(ts) / 4, abs=1)


def test_flow_slots_a_line_on_a_drifting_songs_listed_downbeat():
    b, d = changing()
    m = beats.place_list(beats.fit_beats(b, d), b)
    sr = 24000
    music = flow.Music(None, None, "song", m, 0.0, sr)
    f, bar, t = flow.slot(music, int(50.0 * sr), 0)
    want = min(x for x in m["bar_times"] if x >= 50.0)
    assert t == pytest.approx(want) and f == int(round(want * sr))
    assert bar == m["bar_times"].index(want) + 1 and music.bar(t) == bar


def test_ticks_play_a_list_maps_beats():
    b, d = changing()
    m = {**beats.place_list(beats.fit_beats(b, d), b), "beat_times": list(np.round(b, 3))}
    sr = 8000
    tk = beats.Ticks(m, 10.0, sr)
    x = np.zeros(sr * 4, dtype=np.float32)
    tk.over(x, 0)
    assert tk.count == int(((b >= 10.0) & (b < 14.0)).sum())


# -- make, read, the CLI ------------------------------------------------------------------------

@pytest.fixture
def bt(tmp_path, monkeypatch):
    """A song file (no split), Beat This! installed, and its runner faked to answer
    rig["answer"] (or raise rig["fail"]); rig["runs"] counts the runs."""
    monkeypatch.setenv("MOUTH_DIR", str(tmp_path / "mouth"))
    song = tmp_path / "song.flac"
    song.write_bytes(b"not audio: the runner is faked")
    b, d = changing()
    rig = {"song": song, "runs": 0, "fail": None,
           "answer": {"ok": True, "beat_times": list(np.round(b, 3)),
                      "downbeat_times": list(np.round(d, 3)), "run_s": 3.1,
                      "versions": {"beat_this": "1.1.0", "torch": "2.14.1"}}}
    monkeypatch.setattr(separator, "beat_model",
                        lambda home=None: {"python": "/fake/py", "path": "/fake/beat_this-final0.ckpt",
                                           "sha256": "0" * 64})

    def run(path, bm, timeout=beats.BT_TIMEOUT_S):
        rig["runs"] += 1
        assert Path(path) == song.resolve()
        if rig["fail"]:
            raise beats.Failed(rig["fail"])
        return rig["answer"]
    monkeypatch.setattr(beats, "beat_this", run)
    return rig


def cli(path, **kw) -> tuple[int, dict, str]:
    out, err = io.StringIO(), io.StringIO()
    code = beats.main(str(path), out=out, err=err, **kw)
    return code, json.loads(out.getvalue()), err.getvalue()


def test_beat_this_maps_a_song_with_no_split_and_keeps_every_beat(bt):
    code, line, err = cli(bt["song"])
    assert code == 0 and line["state"] == "made" and line["grid"] == "beats" and not err
    rec = beats.read(bt["song"])
    assert rec["source_stat"] and "stem_stat" not in rec and rec["version"] == 1
    assert rec["beat_times"] == bt["answer"]["beat_times"]
    assert rec["downbeat_times"] == bt["answer"]["downbeat_times"]
    assert "Beat This! 1.1.0" in rec["method"] and rec["beat_this"]["run_s"] == 3.1
    code, line, _ = cli(bt["song"])
    assert (code, line["state"], bt["runs"]) == (0, "current", 1)


def test_a_changed_song_file_makes_its_map_stale(bt):
    assert cli(bt["song"])[0] == 0
    s = bt["song"]
    os.utime(s, ns=(s.stat().st_atime_ns, s.stat().st_mtime_ns + 10**9))
    assert beats.read(s) is None


def test_a_song_beat_this_refuses_is_refused_and_the_kicks_are_not_asked(bt, monkeypatch):
    bt["answer"] = {**bt["answer"], "beat_times": [1.0, 1.5, 2.0], "downbeat_times": [1.0]}
    monkeypatch.setattr(beats, "make_kicks", lambda *a, **k: pytest.fail("asked the kicks"))
    code, line, err = cli(bt["song"])
    assert code == 2 and line["state"] == "refused" and "Beat This! found 3 beats" in line["detail"]
    assert not (sidecar.canonical_dir(bt["song"].resolve()) / beats.BEATS).exists()


def test_when_beat_this_fails_the_kicks_are_asked_and_say_why(bt):
    bt["fail"] = "Beat This! failed: RuntimeError: boom"
    code, line, err = cli(bt["song"])
    assert code == 2 and "mouth split" in line["detail"] and "boom" in line["detail"]


def test_not_installed_falls_back_to_the_kicks_and_says_so(bt, monkeypatch):
    monkeypatch.setattr(separator, "beat_model", lambda home=None: None)
    code, line, err = cli(bt["song"])
    assert code == 2 and "Beat This! is not installed" in line["detail"]
    assert bt["runs"] == 0


@pytest.fixture
def stem_map(bt, monkeypatch):
    """A current map from the drum stem (read() faked to find it), and make_kicks faked:
    rig["kicked"] lists each call's (one_s, why)."""
    folder = sidecar.canonical_dir(bt["song"].resolve())
    folder.mkdir(parents=True)
    old = {"version": 1, "stem_stat": {"size": 1, "mtime_ns": 1}, "bpm": 99.0, "beat_s": 0.606,
           "bar_s": 2.424, "bar1_s": 0.1, "beats_per_bar": 4,
           "one": {"t": 0.1, "bar": 1, "by": "named"}}
    (folder / beats.BEATS).write_text(json.dumps(old))
    monkeypatch.setattr(beats, "read", lambda path, d=None: json.loads((folder / beats.BEATS).read_text()))
    bt["kicked"] = []

    def kicks(path, one_s=None, d=None, why=None):
        bt["kicked"].append((one_s, why))
        rec = {**old, "one": {"t": 0.1, "bar": 1, "by": "named" if one_s else "guess"}}
        (folder / beats.BEATS).write_text(json.dumps(rec))
        return rec
    monkeypatch.setattr(beats, "make_kicks", kicks)
    bt["folder"], bt["old"] = folder, old
    return bt


def test_a_plain_call_reads_a_current_stem_map_and_writes_nothing(stem_map):
    before = (stem_map["folder"] / beats.BEATS).read_bytes()
    code, line, _ = cli(stem_map["song"])
    assert (code, line["state"], line["grid"]) == (0, "current", "line")
    assert line["one"]["by"] == "named" and line["bpm"] == 99.0
    assert stem_map["runs"] == 0 and stem_map["kicked"] == []
    assert (stem_map["folder"] / beats.BEATS).read_bytes() == before


def test_beat_this_remakes_a_stem_map_only_when_asked(stem_map):
    code, line, _ = cli(stem_map["song"], by="beat_this")
    assert (line["state"], line["grid"], stem_map["runs"]) == ("made", "beats", 1)
    code, line, _ = cli(stem_map["song"], by="beat_this")          # now its own: read back
    assert (line["state"], stem_map["runs"]) == ("current", 1)


def test_kicks_remakes_a_beat_this_map_only_when_asked(bt, monkeypatch):
    assert cli(bt["song"])[1]["grid"] == "beats"
    kicked = []
    monkeypatch.setattr(beats, "make_kicks", lambda path, one_s=None, d=None, why=None:
                        kicked.append(why) or {"bpm": 99.0, "grid": "line"})
    assert cli(bt["song"])[1]["state"] == "current" and kicked == []
    cli(bt["song"], by="kicks")
    assert kicked == [beats.KICKS_WHY] and bt["runs"] == 1


def test_a_named_one_keeps_the_method_that_made_the_map(stem_map):
    code, line, _ = cli(stem_map["song"], one_s=0.7)
    assert stem_map["kicked"] == [(0.7, beats.KICKS_WHY)] and stem_map["runs"] == 0


def test_beat_this_asked_for_and_not_installed_is_refused_and_touches_nothing(stem_map, monkeypatch):
    monkeypatch.setattr(separator, "beat_model", lambda home=None: None)
    before = (stem_map["folder"] / beats.BEATS).read_bytes()
    code, line, _ = cli(stem_map["song"], by="beat_this")
    assert code == 2 and "asked for Beat This!" in line["detail"] and "not installed" in line["detail"]
    assert stem_map["kicked"] == [] and (stem_map["folder"] / beats.BEATS).read_bytes() == before


def test_beat_this_asked_for_and_failing_is_not_sent_to_the_kicks(stem_map):
    stem_map["fail"] = "Beat This! failed: RuntimeError: boom"
    code, line, _ = cli(stem_map["song"], by="beat_this")
    assert code == 1 and "boom" in line["detail"] and stem_map["kicked"] == []


def test_a_new_split_keeps_a_current_beat_this_map(bt, monkeypatch):
    assert cli(bt["song"])[0] == 0
    monkeypatch.setattr(beats, "make", lambda *a, **k: pytest.fail("made again"))
    got = beats.after_split(bt["song"])
    assert got["beats"] == "current" and got["grid"] == "beats"


def test_the_check_ticks_a_list_maps_downbeats(bt, monkeypatch):
    assert cli(bt["song"])[0] == 0
    sr = beats.CHECK_RATE
    monkeypatch.setattr(beats, "decode", lambda *a, **k: np.zeros((sr * 8, 2), dtype=np.float32))
    out = bt["song"].parent / "check.wav"
    got = beats.check(bt["song"], out, at_s=50.0, seconds=8.0)
    rec = beats.read(bt["song"])
    want = [x for x in rec["bar_times"] if 50.0 <= x < 58.0]
    assert got["ticks"] == len(want) and got["first_tick_s"] == pytest.approx(want[0], abs=1e-4)
