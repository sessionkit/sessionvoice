"""The beat map: kicks and snares from a drum stem, one straight line at the
tempo the kicks pile up at, the beat named by the snare, kept in the sidecar.
``mouth beats FILE`` and the line a split adds.

Synthetic audio only: a kick is a decaying 55 Hz burst, a snare a decaying
2.5 kHz one. The fit's own numbers are checked against what was planted, and
every refusal has a planted case that must trip it.
"""

from __future__ import annotations

import io
import json
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from mouth import beats, sidecar, split

SR = beats.RATE


def kick(sr: int) -> np.ndarray:
    k = np.arange(int(0.25 * sr)) / sr
    return (0.8 * np.sin(2 * np.pi * 55 * k) * np.exp(-k / 0.08)).astype(np.float32)


def track(times, seconds: float, sr: int = SR, extra=()) -> np.ndarray:
    """Kicks at TIMES (s), and EXTRA (time, amp) bass hits, in SECONDS of silence."""
    y = np.zeros(int(seconds * sr), dtype=np.float32)
    kk = kick(sr)
    for t, amp in [(t, 1.0) for t in times] + list(extra):
        i = int(round(t * sr))
        j = min(len(y), i + len(kk))
        if 0 <= i < len(y):
            y[i:j] += amp * kk[:j - i]
    return y


def beat_times(bpm: float, start: float, n: int, jitter_ms: float = 0.0, seed: int = 1):
    rnd = np.random.default_rng(seed)
    return start + np.arange(n) * 60.0 / bpm + rnd.normal(0, jitter_ms / 1000.0, n)


def snare(sr: int) -> np.ndarray:
    k = np.arange(int(0.08 * sr)) / sr
    return (0.6 * np.sin(2 * np.pi * 2500 * k) * np.exp(-k / 0.02)).astype(np.float32)


def add(y: np.ndarray, times, sound: np.ndarray, sr: int) -> np.ndarray:
    for t in times:
        i = int(round(t * sr))
        j = min(len(y), i + len(sound))
        if 0 <= i < len(y):
            y[i:j] += sound[:j - i]
    return y


# A boom bap pattern, two bars of four, in beats: the kick is on 1 in the first bar only, on
# 3 in both, and on four "ands"; the snare is on 2 and 4. More kicks are on an "and" (four
# in the two bars) than on a beat (three), so a line through the kicks is the off-beat.
KICKS = (0, 2, 2.5, 3.5, 4.5, 6, 7.5)
SNARES = (1, 3, 5, 7)
GROOVE_BPM, GROOVE_START, LOOPS = 95.0, 4.0, 48
GROOVE_BEAT = 60.0 / GROOVE_BPM


def pattern(beats_in, loops: int = LOOPS, jitter_ms: float = 2.0, seed: int = 1) -> np.ndarray:
    rnd = np.random.default_rng(seed)
    t = np.sort(np.concatenate([GROOVE_START + (8 * i + np.array(beats_in, dtype=float))
                                * GROOVE_BEAT for i in range(loops)]))
    return t + rnd.normal(0, jitter_ms / 1000.0, len(t))


# -- the kicks and the fit --------------------------------------------------------

def test_kicks_are_found_where_they_were_planted():
    t = beat_times(120, 4.0, 60)
    got = beats.kick_times(track(t, 40))
    assert len(got) == len(t)
    # each within a few ms: the rise peaks just after the onset, on a 1 ms grid
    assert np.abs(got - t).max() < 0.012


def test_a_steady_drum_track_fits_its_tempo_and_guesses_the_one_at_the_first_kick():
    t = beat_times(120, 4.0, 120, jitter_ms=3.0)
    m = beats.place_one(beats.fit(beats.kick_times(track(t, 70))))
    assert m["bpm"] == pytest.approx(120.0, abs=0.02)
    assert m["fit"]["kicks_used"] == m["fit"]["kicks_found"] == 120
    assert m["fit"]["scatter_ms"] < 6
    assert m["one"]["by"] == "guess"
    assert m["one"]["t"] == pytest.approx(t[0], abs=0.012)
    # bar 1 is the first bar at or after 0 s: 4.0 s is two bars of 2 s in, so bar 3
    assert m["one"]["bar"] == 3 and m["bar1_s"] == pytest.approx(m["one"]["t"] - 4.0, abs=1e-3)


def test_kicks_that_scatter_are_refused_not_stored_as_a_grid():
    """The planted fault for the scatter rule: 25 ms of jitter on every kick."""
    t = beat_times(120, 2.0, 120, jitter_ms=25.0)
    with pytest.raises(beats.Refused, match="scatter"):
        beats.fit(beats.kick_times(track(t, 65)))


def test_a_full_mix_with_bass_off_the_beat_is_refused():
    """The bass and other parts make kicks of their own: a full mix keeps few on the line."""
    rnd = np.random.default_rng(3)
    t = beat_times(120, 2.0, 100)
    bass = [(float(x), 1.2) for x in rnd.uniform(2.0, 52.0, 140)]
    with pytest.raises(beats.Refused, match="keeps"):
        beats.fit(beats.kick_times(track(t, 55, extra=bass)))


def test_too_few_kicks_is_refused():
    with pytest.raises(beats.Refused, match="kicks found"):
        beats.fit(beats.kick_times(track(beat_times(120, 1.0, 8), 6)))
    assert len(beats.kick_times(np.zeros(SR * 3, dtype=np.float32))) == 0


def test_a_named_one_snaps_to_the_nearest_beat_and_numbers_the_bars():
    m = {"beat_s": 0.5, "c": 0.04, "beats_per_bar": 4, "fit": {"span_s": [36.04, 200.0]}}
    g = beats.place_one(m, one_s=37.10)          # nearest beat: 0.04 + 74 * 0.5 = 37.04
    assert g["one"] == {"t": 37.04, "bar": 19, "by": "named", "named_s": 37.10}
    assert g["bar1_s"] == pytest.approx(1.04)
    assert np.allclose(beats.downbeats(g, 0.0, 9.0), [1.04, 3.04, 5.04, 7.04])


# -- a syncopated song: the tempo without numbering, the beat from the snare --------

def test_snares_are_found_where_they_were_planted_and_kicks_are_not_snares():
    sr = beats.SNARE_RATE
    t = beat_times(100, 3.0, 40)
    y = add(track(t - 0.3, 30, sr), t, snare(sr), sr)      # a kick 300 ms before each snare
    got = beats.snare_times(y, sr)
    assert len(got) == len(t) and np.abs(got - t).max() < 0.012
    assert len(beats.kick_times(y[::2], sr // 2)) == len(t)


def test_a_syncopated_song_keeps_its_tempo_and_the_snare_names_the_beat():
    k, s = pattern(KICKS), pattern(SNARES, seed=2)
    m = beats.place_one(beats.fit(k, s))
    assert m["bpm"] == pytest.approx(GROOVE_BPM, abs=0.01)
    # the line is through the four "and" kicks of each two bars, and holds them all
    assert (m["fit"]["kicks_found"], m["fit"]["kicks_used"]) == (7 * LOOPS, 4 * LOOPS)
    assert m["fit"]["scatter_ms"] < 4 and m["fit"]["drift_ms"] < 4
    # the snare moved the beat half a beat off that line, and is on the odd beats
    assert m["beat"]["by"] == "snare" and m["beat"]["snare"]["shift"] == "half"
    assert m["beat"]["snare"]["share"] == 1.0 and m["beat"]["snare"]["share_3"] < 0.4
    # the one: the first kick on a beat the snare is not on, the song's first kick here
    assert m["one"] == {"t": pytest.approx(GROOVE_START, abs=0.01), "bar": 2, "by": "guess"}
    assert m["bar1_s"] == pytest.approx(GROOVE_START - 4 * GROOVE_BEAT, abs=0.01)


def test_the_first_kick_on_a_snare_beat_is_not_the_one():
    k = beat_times(120, 4.0, 160, jitter_ms=3.0)
    on_2_and_4 = beats.place_one(beats.fit(k, k[1::2] - 0.015))    # a clap leads the kick
    assert on_2_and_4["beat"]["snare"]["shift"] == "none"
    assert on_2_and_4["one"]["t"] == pytest.approx(k[0], abs=0.012)
    on_1_and_3 = beats.place_one(beats.fit(k, k[0::2] + 0.002))
    assert on_1_and_3["one"]["t"] == pytest.approx(k[1], abs=0.012)
    # a snare on every beat cannot say which beats are 2 and 4: the first kick, as before
    every = beats.fit(k, k + 0.002)
    assert every["beat"]["by"] == "snare" and every["beat"]["snare"]["parity"] is None
    assert beats.place_one(every)["one"]["t"] == pytest.approx(k[0], abs=0.012)


def test_a_syncopated_song_with_no_snare_to_vouch_for_it_is_refused():
    """The planted fault for the rule a line keeps without a witness: 4 kicks in 7."""
    with pytest.raises(beats.Refused, match="keeps 192 of 336 .* no snare band was read"):
        beats.fit(pattern(KICKS))
    with pytest.raises(beats.Refused, match="0 snare-band onsets; it takes 16"):
        beats.fit(pattern(KICKS), np.zeros(0))


def _spliced(t: np.ndarray) -> np.ndarray:
    t = t.copy()
    t[t > GROOVE_START + (LOOPS // 2) * 8 * GROOVE_BEAT - 0.1] += GROOVE_BEAT / 2
    return t


@pytest.mark.parametrize("fault, why", [
    ("anywhere", "holds .* onsets .under 40%"),
    ("late", "sits 80 ms off the line's eighths"),
    ("spliced", "moves 316 ms between quarters of the song"),
])
def test_a_snare_that_does_not_fit_the_line_does_not_vouch_for_it(fault, why):
    """The planted faults for the witness, each the passing song with one thing wrong:
    snares anywhere; every snare 80 ms late; the song jumping half a beat at its middle,
    which would otherwise put every line of its second half on the off-beat."""
    k, s = pattern(KICKS), pattern(SNARES, seed=2)
    assert beats.fit(k, s)["beat"]["by"] == "snare"
    if fault == "anywhere":
        s = np.sort(np.random.default_rng(9).uniform(s[0], s[-1], len(s)))
    elif fault == "late":
        s = s + 0.08
    else:
        k, s = _spliced(k), _spliced(s)
    with pytest.raises(beats.Refused, match="no snare vouches for it: .*" + why):
        beats.fit(k, s)


def test_a_tempo_three_halves_of_the_songs_is_refused_by_its_snare():
    """Kicks on every beat, a swung one after every other and one on some "ands": their
    median interval points at 142.5 BPM, and at that tempo they still sit on a tight
    line. The snare, every two beats of the true 95, comes every three of those."""
    rnd = np.random.default_rng(4)
    g = GROOVE_START + np.arange(380) * GROOVE_BEAT
    k = np.sort(np.r_[g, g[::2] + 0.35 * GROOVE_BEAT, g[1::4] + 0.5 * GROOVE_BEAT])
    k = k + rnd.normal(0, 0.002, len(k))
    with pytest.raises(beats.Refused, match="every three beats of this tempo.*142.5"):
        beats.fit(k, g[1::2] + rnd.normal(0, 0.002, 190))
    # the witness alone, asked about a line three halves too fast, and about the true one
    s = GROOVE_START + GROOVE_BEAT + 2 * GROOVE_BEAT * np.arange(96)
    fast = beats.witness(s, GROOVE_BEAT * 2 / 3, GROOVE_START)
    assert not fast["ok"] and (fast["share"], fast["share_3"]) == (0.5, 1.0)
    assert beats.witness(s, GROOVE_BEAT, GROOVE_START)["ok"]


def test_a_stretch_that_runs_late_is_refused_though_the_kicks_scatter_little():
    """The planted fault for the drift rule: 16 beats of 200 come 40 ms late. The line
    keeps every kick and their scatter stays under the limit; one window is off."""
    t = beat_times(120, 2.0, 200)
    assert beats.fit(t)["fit"]["drift_ms"] < 1
    t[64:80] += 0.04
    with pytest.raises(beats.Refused, match="off the kicks in one stretch") as e:
        beats.fit(t)
    assert "scatter" not in str(e.value) and "keeps" not in str(e.value)


# -- the sidecar and the verb -------------------------------------------------------

def write_wav(path: Path, y: np.ndarray, sr: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())


def split_song(tmp_path, monkeypatch, mix: np.ndarray, sr: int, seconds: float):
    """A song file and a current split of it whose drum stem is ``mix``."""
    monkeypatch.setenv("MOUTH_DIR", str(tmp_path / "mouth"))
    f = tmp_path / "song.wav"
    write_wav(f, mix, sr)
    folder = sidecar.canonical_dir(f.resolve())
    (folder / "stems").mkdir(parents=True)
    (folder / "mixes").mkdir()
    outputs = {}
    for name in ("vocals", "drums", "bass", "other"):
        write_wav(folder / "stems" / f"{name}.wav", mix if name == "drums" else mix * 0, sr)
        outputs[name] = f"stems/{name}.wav"
    write_wav(folder / "mixes" / "instrumental.wav", mix, sr)
    outputs["instrumental"] = "mixes/instrumental.wav"
    st = f.stat()
    (folder / "split.json").write_text(json.dumps({
        "version": 1, "outputs": outputs,
        "source": {"name": f.name, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                   "duration_s": seconds}}))
    assert split.current(f.resolve()) is not None
    return f, folder


@pytest.fixture
def song(tmp_path, monkeypatch):
    """A song with a current split whose drum stem holds steady kicks at 120 BPM."""
    t = beat_times(120, 3.0, 50, jitter_ms=2.0)
    f, folder = split_song(tmp_path, monkeypatch, track(t, 30, 44100), 44100, 30.0)
    return f, folder, t


@pytest.fixture
def groove(tmp_path, monkeypatch):
    """A song with a current split whose drum stem is twelve loops of the boom bap
    pattern: kicks mostly on the "and", snares on 2 and 4."""
    sr, seconds = 44100, 66.0
    k, s = pattern(KICKS, loops=12), pattern(SNARES, loops=12, seed=2)
    mix = add(track(k, seconds, sr), s, snare(sr), sr)
    return split_song(tmp_path, monkeypatch, mix, sr, seconds)


def run(argv_file, **kw) -> tuple[int, dict, str]:
    out, err = io.StringIO(), io.StringIO()
    code = beats.main(str(argv_file), out=out, err=err, **kw)
    return code, json.loads(out.getvalue()), err.getvalue()


@pytest.mark.needs_ffmpeg
def test_mouth_beats_makes_the_map_in_the_sidecar_then_reads_it_back(song):
    f, folder, t = song
    code, line, err = run(f)
    assert code == 0 and line["state"] == "made" and not err
    assert line["bpm"] == pytest.approx(120.0, abs=0.05)
    assert line["one"]["t"] == pytest.approx(t[0], abs=0.012) and line["one"]["by"] == "guess"
    rec = json.loads((folder / beats.BEATS).read_text())
    assert rec["stem"] == "stems/drums.wav" and rec["version"] == 1 and "c" not in rec
    code, line, _ = run(f)
    assert (code, line["state"]) == (0, "current")


@pytest.mark.needs_ffmpeg
def test_mouth_beats_maps_a_syncopated_song_from_its_stem_as_a_version_1_map(groove):
    f, folder = groove
    code, line, err = run(f)
    assert code == 0 and line["state"] == "made" and not err
    assert line["bpm"] == pytest.approx(GROOVE_BPM, abs=0.05)
    assert line["beat"]["by"] == "snare" and line["beat"]["snare"]["shift"] == "half"
    assert line["one"]["t"] == pytest.approx(GROOVE_START, abs=0.012)
    # the map a mouth that knows nothing of snares reads: one line, the same keys
    rec = beats.read(f)
    assert rec["version"] == 1 and rec["bar_s"] == pytest.approx(4 * GROOVE_BEAT, abs=1e-3)
    assert rec["bar1_s"] == pytest.approx(GROOVE_START - 4 * GROOVE_BEAT, abs=0.012)
    ticks = beats.downbeats(rec, 0.0, 12.0)
    assert ticks == pytest.approx(GROOVE_START + 4 * GROOVE_BEAT * np.arange(-1, 4), abs=0.012)


@pytest.mark.needs_ffmpeg
def test_a_map_made_before_the_snare_was_read_is_still_current_and_prints(song):
    f, folder, t = song
    assert run(f)[1]["state"] == "made"
    rec = json.loads((folder / beats.BEATS).read_text())
    del rec["beat"]
    (folder / beats.BEATS).write_text(json.dumps(rec))
    code, line, err = run(f)
    assert (code, line["state"]) == (0, "current") and "beat" not in line and not err
    assert line["one"]["t"] == pytest.approx(t[0], abs=0.012)


@pytest.mark.needs_ffmpeg
def test_a_named_one_is_kept_and_a_new_drum_stem_makes_the_map_stale(song):
    f, folder, t = song
    code, line, _ = run(f, one_s=float(t[1]) + 0.01)
    assert code == 0 and line["one"]["by"] == "named"
    assert line["one"]["t"] == pytest.approx(t[1], abs=0.012)
    assert beats.read(f)["one"]["by"] == "named"
    drums = folder / "stems" / "drums.wav"
    os.utime(drums, ns=(drums.stat().st_atime_ns, drums.stat().st_mtime_ns + 10**9))
    assert beats.read(f) is None


@pytest.mark.needs_ffmpeg
def test_the_check_renders_the_song_with_a_tick_on_each_downbeat(song, tmp_path):
    f, folder, t = song
    out = tmp_path / "check.wav"
    code, line, _ = run(f, check_out=str(out), at_s=2.5, seconds=8.0)
    assert code == 0 and out.is_file()
    assert line["ticks"] == 4 and line["first_tick_s"] == pytest.approx(t[0], abs=0.012)
    with wave.open(str(out)) as w:
        assert (w.getnchannels(), w.getframerate()) == (2, beats.CHECK_RATE)
        assert w.getnframes() == pytest.approx(8.0 * beats.CHECK_RATE, abs=2)


@pytest.mark.needs_ffmpeg
def test_a_check_that_cannot_be_written_fails_in_words_not_a_traceback(song, tmp_path):
    f, folder, t = song
    code, line, err = run(f, check_out=str(tmp_path / "no-such-dir" / "c.wav"))
    assert code == 1 and line["state"] == "failed" and "cannot write the check" in line["detail"]
    assert "FAILED" in err


def test_no_split_is_refused_with_the_command_to_run(tmp_path, monkeypatch):
    monkeypatch.setenv("MOUTH_DIR", str(tmp_path / "mouth"))
    f = tmp_path / "song.wav"
    write_wav(f, np.zeros(4410, dtype=np.float32), 44100)
    code, line, err = run(f)
    assert code == 2 and line["state"] == "refused" and "mouth split" in line["detail"]
    assert "REFUSED" in err
    assert not sidecar.canonical_dir(f.resolve()).exists()


# -- the line a split adds ------------------------------------------------------------

@pytest.mark.parametrize("how, want", [("made", "made"), ("refused", "refused"),
                                       ("boom", "failed")])
def test_a_made_split_adds_the_beat_map_and_never_fails_for_it(monkeypatch, how, want):
    monkeypatch.setattr(split, "split_file", lambda f, force=False: (0, {"file": f, "state": "made"}))

    def make(path, one_s=None, d=None):
        if how == "refused":
            raise beats.Refused("no steady beat to hold to")
        if how == "boom":
            raise RuntimeError("boom")
        return {"bpm": 120.0}
    monkeypatch.setattr(beats, "make", make)
    out, err = io.StringIO(), io.StringIO()
    assert split.main(["x.wav"], out=out, err=err) == 0
    line = json.loads(out.getvalue())
    assert line["beats"] == want
    assert (line.get("bpm") == 120.0) if want == "made" else ("beats_detail" in line)


def test_a_split_that_made_nothing_fits_no_map(monkeypatch):
    monkeypatch.setattr(split, "split_file",
                        lambda f, force=False: (0, {"file": f, "state": "present"}))
    monkeypatch.setattr(beats, "make", lambda *a, **k: pytest.fail("fitted a map"))
    out = io.StringIO()
    assert split.main(["x.wav"], out=out, err=io.StringIO()) == 0
    assert "beats" not in json.loads(out.getvalue())
