"""Where a rendered line's stressed syllable falls: the estimate from the voice's
stamps, the onset from the audio, and the writer's ``*cue*``.

Synthetic stamps and audio only. Each check has its planted fault: stamps from
another render, a cue past the last word, a burst outside the window, the old window
that reached back to the syllable before.
"""

from __future__ import annotations

import numpy as np
import pytest

from mouth import stress

SR = 24000
P, S = stress.PRIMARY, stress.SECONDARY


def stamps(words_ph, durs, frame_s=0.025):
    """Stamps for words given as (text, phonemes); DURS has one frame count per phoneme
    symbol (spaces included), with the start and end tokens around them."""
    toks, i = [], 0
    for text, ph in words_ph:
        toks.append({"text": text, "phonemes": ph, "ps_index": i, "whitespace": True})
        i += len(ph) + 1
    phonemes = " ".join(ph for _, ph in words_ph)
    assert len(durs) == len(phonemes) + 2, (len(durs), len(phonemes))
    return {"phonemes": phonemes, "pred_dur": list(durs), "frame_s": frame_s, "tokens": toks}


# "and the LOVE boat": ænd ðə lˈʌv bˈOt
LINE = [("And", "ænd"), ("the", "ðə"), ("Love", "l" + P + "ʌv"), ("Boat", "b" + P + "Ot")]
DURS = [10] + [2] * len(" ".join(ph for _, ph in LINE)) + [5]


def test_the_cue_is_stripped_and_names_its_word():
    assert stress.parse_cue("And the *Love* Boat") == ("And the Love Boat", 2)
    assert stress.parse_cue("*Welcome* aboard") == ("Welcome aboard", 0)
    assert stress.parse_cue("It's a *beautiful* night") == ("It's a beautiful night", 2)
    assert stress.parse_cue("no cue here") == ("no cue here", None)


@pytest.mark.parametrize("text", ["2 * 3 * 4", "2*3*4", "a **bold** word", "x * y",
                                  "a* b *c", "one *\ntwo* three"])
def test_stars_that_hug_no_word_are_no_cue_and_stay(text):
    assert stress.parse_cue(text) == (text, None)


def test_a_cue_beside_arithmetic_is_still_found():
    assert stress.parse_cue("2 * 3 is *six*") == ("2 * 3 is six", 3)
    assert stress.parse_cue("the *Love Boat* sails") == ("the Love Boat sails", 1)
    # only the first cue counts; every pair of stars is stripped
    assert stress.parse_cue("the *one* and *two*") == ("the one and two", 1)


@pytest.mark.parametrize("text", ["2 * 3 * 4", "2*3*4", "a **bold** word", "x * y",
                                  "a* b *c", "one *\ntwo* three", "rm *.pyc and *.log",
                                  "use *args and **kwargs", "a*b*c"])
def test_stars_that_hug_no_word_are_no_cue_and_stay(text):
    assert stress.parse_cue(text) == (text, None)


def test_a_cue_beside_arithmetic_is_still_found():
    assert stress.parse_cue("2 * 3 is *six*") == ("2 * 3 is six", 3)
    assert stress.parse_cue("the *Love Boat* sails") == ("the Love Boat sails", 1)


def test_a_glob_that_ends_in_a_star_reads_as_a_cue_a_known_case():
    # stars hugging ".py" are a cue by the rule; rare in speech, so it stands (Wren, 26 Nov)
    assert stress.parse_cue("glob *.py*") == ("glob .py", 1)


def test_the_estimate_is_the_stress_marks_start_less_the_trimmed_lead():
    st = stamps(LINE, DURS)
    r = stress.estimate(st, "And the Love Boat")
    # the first primary stress is in "Love": its mark is symbol 7 + 1 = 8 of the phonemes;
    # symbol 8 starts after the start token (10 frames) and 8 symbols of 2 frames
    assert r["word"] == "love" and r["word_index"] == 2
    assert r["estimate_s"] == pytest.approx((10 + 8 * 2) * 0.025 - stress.LEAD_S)


def test_a_cue_moves_the_word_and_a_word_with_no_primary_takes_its_secondary():
    st = stamps(LINE, DURS)
    assert stress.estimate(st, "And the Love Boat", cue=3)["word"] == "boat"
    st2 = stamps([("So", "s" + S + "O"), ("go", "gO")], [4] + [2] * 6 + [3])
    r = stress.estimate(st2, "So go", cue=0)
    assert r["estimate_s"] == pytest.approx((4 + 1 * 2) * 0.025 - stress.LEAD_S)
    assert "secondary" in r["notes"][-1]
    r = stress.estimate(st2, "So go", cue=1)   # "go" starts at symbol 4: s, the mark, O, space
    assert r["estimate_s"] == pytest.approx((4 + 4 * 2) * 0.025 - stress.LEAD_S)
    assert "took its start" in r["notes"][-1]


def test_stamps_from_another_line_or_a_cue_past_the_end_are_refused():
    st = stamps(LINE, DURS)
    with pytest.raises(stress.Mismatch, match="4 words, the line 5"):
        stress.estimate(st, "And the Love Boat sails")
    with pytest.raises(ValueError, match="word 5 of 4"):
        stress.estimate(st, "And the Love Boat", cue=4)


def burst(at_s, hz, seconds=1.2, sr=SR, dur_s=None, y=None, amp=0.5):
    """Quiet noise, then a tone that switches on at AT_S (a vowel's onset), for DUR_S
    (default: to the end), added into Y if given."""
    if y is None:
        y = 0.001 * np.random.default_rng(5).standard_normal(int(seconds * sr))
    i = int(at_s * sr)
    j = len(y) if dur_s is None else min(len(y), i + int(dur_s * sr))
    k = np.arange(j - i) / sr
    y[i:j] += amp * np.sin(2 * np.pi * hz * k) * (1 - np.exp(-k / 0.004))
    return y


def test_the_onset_is_the_vowel_bands_rise_near_the_estimate():
    y = burst(0.512, 600)
    t, how = stress.refine(y, SR, 0.47)
    assert how == "rise 300-3000 Hz" and t == pytest.approx(0.512, abs=0.008)


def test_a_close_vowel_below_the_band_falls_back_to_the_wide_band():
    """An open vowel just before it owns the 300-3000 Hz band, so the close vowel's
    rise there is under the floor; in the wide band it counts."""
    y = burst(0.15, 600, dur_s=0.2)
    y = burst(0.512, 150, y=y)
    t, how = stress.refine(y, SR, 0.47)
    assert how == "rise 80-3000 Hz (fallback)" and t == pytest.approx(0.512, abs=0.012)


def test_a_rise_outside_the_window_is_not_taken():
    y = burst(0.9, 600)
    assert stress.refine(y, SR, 0.47) == (None, None)


def test_a_louder_syllable_before_the_stress_does_not_take_the_beat(monkeypatch):
    """ "banana": the stamps start the stressed vowel ("NA") at EST; "ba", 85 ms before,
    is louder (measured: all seven Kokoro renders were picked 76-85 ms early). The
    planted fault is the old window, 100 ms either side: it takes "ba"."""
    est = 0.47
    y = burst(est - 0.085, 600, dur_s=0.07)            # "ba"
    y = burst(est + 0.02, 2300, y=y, amp=0.2)          # "NA": quieter, and the stress
    t, how = stress.refine(y, SR, est)
    assert how == "rise 300-3000 Hz" and t == pytest.approx(est + 0.02, abs=0.008)
    monkeypatch.setattr(stress, "BEFORE_S", 0.10)
    t, _ = stress.refine(y, SR, est)
    assert t == pytest.approx(est - 0.085, abs=0.008)


def test_a_rise_just_before_the_estimate_is_still_the_vowel():
    """A close vowel after a stop ("beautiful") rises 15-28 ms before the stamps' start
    of it (measured on six voices): inside the window. 45 ms before is not."""
    assert stress.refine(burst(0.47 - 0.02, 600), SR, 0.47)[0] == pytest.approx(0.45, abs=0.008)
    assert stress.refine(burst(0.47 - 0.045, 600), SR, 0.47) == (None, None)


def test_pick_keeps_the_estimate_when_nothing_rises_and_says_so():
    st = stamps(LINE, DURS)
    n = int(sum(DURS) * 0.025 * SR)
    r = stress.pick(st, "And the Love Boat", np.zeros(n), SR)
    assert (r["refined"], r["onset_from"]) == (False, "estimate")
    assert r["onset_s"] == pytest.approx(r["estimate_s"], abs=5e-4)
    assert "kept the estimate" in r["notes"][-1]


def test_pick_refuses_stamps_whose_durations_are_not_the_renders_length():
    """The planted fault: two frames more, or fewer, in the stamps than the render holds."""
    st = stamps(LINE, DURS)
    n, frame = int(sum(DURS) * 0.025 * SR), int(0.025 * SR)
    assert stress.pick(st, "And the Love Boat", np.zeros(n), SR)["stamps_off_ms"] == 0
    for render in (n - 2 * frame, n + 2 * frame):
        with pytest.raises(stress.Mismatch, match="total"):
            stress.pick(st, "And the Love Boat", np.zeros(render), SR)


def test_pick_lets_one_frame_through_and_says_so():
    """The stamps come from the mouth's Kokoro, the audio from the server's, and one
    duration can round the other way (27 Nov: stamps 2.000 s, render 1.975 s)."""
    st = stamps(LINE, DURS)
    n, frame = int(sum(DURS) * 0.025 * SR), int(0.025 * SR)
    assert stress.pick(st, "And the Love Boat", np.zeros(n - frame), SR)["stamps_off_ms"] == 25
    assert stress.pick(st, "And the Love Boat", np.zeros(n + frame), SR)["stamps_off_ms"] == -25


def test_pick_finds_the_onset_a_let_through_frame_early():
    """The stamps run a frame long, the extra frame before the stressed word: the estimate
    is 25 ms late, and the onset is looked for from BEFORE_S before it. The planted fault
    is a BEFORE_S under a frame: the vowel is missed and the late estimate kept."""
    st = stamps(LINE, DURS)
    n, frame = int(sum(DURS) * 0.025 * SR), int(0.025 * SR)
    est = (10 + 8 * 2) * 0.025 - stress.LEAD_S
    y = burst(est - 0.025, 700, seconds=(n - frame) / SR)
    r = stress.pick(st, "And the Love Boat", y, SR)
    assert r["stamps_off_ms"] == 25 and r["estimate_s"] == pytest.approx(est, abs=5e-4)
    assert r["refined"] and r["onset_s"] == pytest.approx(est - 0.025, abs=0.008)
    assert stress.BEFORE_S > stress.TOTAL_TOL_S
    with pytest.MonkeyPatch.context() as m:
        m.setattr(stress, "BEFORE_S", 0.02)
        assert stress.pick(st, "And the Love Boat", y, SR)["onset_from"] == "estimate"


def test_pick_finds_the_burst_the_stamps_point_at():
    st = stamps(LINE, DURS)
    n = int(sum(DURS) * 0.025 * SR)
    est = (10 + 8 * 2) * 0.025 - stress.LEAD_S
    y = burst(est + 0.03, 700, seconds=n / SR)
    r = stress.pick(st, "And the Love Boat", y, SR)
    assert r["refined"] and r["onset_s"] == pytest.approx(est + 0.03, abs=0.008)


# -- the line's words and the stamps' words, counted two ways (seen: "the stamps
#    have 23 words, the line 24" for "ninety-eight") ----------------------------------------

NINETY = [("The", "ðə"), ("map's", "m" + P + "æps"), ("ninety-eight", "n" + P + "Inti" + S + "At"),
          ("BPM", "b" + S + "ipi" + P + "Em")]
NINETY_DURS = [10] + [2] * len(" ".join(ph for _, ph in NINETY)) + [5]


def test_a_word_kokoro_keeps_whole_is_lined_up_not_refused():
    """Kokoro's G2P keeps "ninety-eight" one word; stress.words splits it in two."""
    st = stamps(NINETY, NINETY_DURS)
    line = "The map's ninety-eight BPM"
    assert stress.words(line) == ["the", "map's", "ninety", "eight", "bpm"]
    r = stress.estimate(st, line)
    assert r["word"] == "map's" and r["word_index"] == 1
    # a cue on either half of the hyphenated word names the stamps' one word
    assert stress.estimate(st, line, cue=2)["word"] == "ninety-eight"
    assert stress.estimate(st, line, cue=3)["word"] == "ninety-eight"
    assert stress.estimate(st, line, cue=4)["word"] == "bpm"


@pytest.mark.parametrize("kept, line", [("3.5", "It's 3.5"), ("9:30", "It's 9:30"), ("AC/DC", "It's AC/DC"),
                                        ("U.S.", "It's U.S."), ("R&B", "It's R&B"),
                                        ("2030-06-04", "It's 2030-06-04")])
def test_each_word_kokoro_keeps_whole_lines_up(kept, line):
    """The words misaki keeps whole and stress.words splits, each measured on misaki."""
    st = stamps([("It's", "P" + "Its"), (kept, "w" + P + "Ord")], [4] + [2] * 10 + [3])
    assert stress.estimate(st, line)["word"] == kept.lower()


def test_stamps_of_another_line_with_as_many_words_are_refused():
    """The count used to be the whole check: four other words passed it."""
    st = stamps(LINE, DURS)
    with pytest.raises(stress.Mismatch, match="letters differ"):
        stress.estimate(st, "And the Lone Boat")


def test_align_maps_each_line_word_to_its_stamps_word():
    ws = [{"text": t} for t in ("The", "ninety-eight", "BPM")]
    assert stress.align(["the", "ninety", "eight", "bpm"], ws) == [0, 1, 1, 2]
    assert stress.align([], []) == []


def test_the_line_index_given_back_as_a_cue_names_the_same_word():
    """kokoro_stamps._carry hands the first reference's word to the next ones as a cue:
    a LINE index. word_index counts the stamps' words, so it would name another word
    once a word kept whole comes first (Wren's repro: bpm, then ninety-eight)."""
    st = stamps([("ninety-eight", "n" + S + "Inti" + "At"), ("BPM", "b" + S + "ipi" + P + "Em"),
                 ("loud", "lWd")], [4] + [2] * len("nˌIntiAt bˌipiˈEm lWd") + [3])
    line = "ninety-eight BPM loud"
    first = stress.estimate(st, line)
    assert (first["word"], first["word_index"], first["line_index"]) == ("bpm", 1, 2)
    again = stress.estimate(st, line, first["line_index"])
    assert again["word_index"] == first["word_index"] and again["word"] == "bpm"
    for cue in range(4):
        r = stress.estimate(st, line, cue)
        assert stress.estimate(st, line, r["line_index"])["word_index"] == r["word_index"]
