"""A clone line cued on its first word, stressed on that word's first vowel, skips the
line-up: its onset is the steepest rise just after the render's first sound
(flow.FRONT_BEFORE_S, flow.FRONT_AFTER_S).

No model: the stamps helper's line-up and the words check are stubbed to fail the test
if they are called; the render is built by hand.
"""
from __future__ import annotations

import numpy as np
import pytest

from mouth import flow, stress

SR = 24000


def tone(seconds: float, amp: float, hz: float = 1000.0) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def render(quiet_from: float = 0.2, loud_at: float = 0.29, end: float = 0.8) -> np.ndarray:
    """Silence, a quiet tone from ``quiet_from`` (the first sound), then a loud one from
    ``loud_at`` (the stressed vowel's rise)."""
    return np.concatenate([np.zeros(int(quiet_from * SR), dtype=np.float32),
                           tone(loud_at - quiet_from, 0.05), tone(end - loud_at, 0.5)])


class Called(Exception):
    pass


@pytest.fixture
def no_line_up(monkeypatch):
    """The line-up and the words check raise Called if anything asks for them."""
    class Stamps:
        def carry(self, *a, **k):
            raise Called("carry")
    monkeypatch.setattr(flow, "stamps", lambda: Stamps())

    def heard_later(y, sr):
        raise Called("heard")
    monkeypatch.setattr(flow, "_heard_later", heard_later)


def test_first_sound_finds_the_tone_after_silence_and_none_in_silence():
    y = np.concatenate([np.zeros(int(0.2 * SR), dtype=np.float32), tone(0.5, 0.3)])
    assert stress.first_sound(y, SR) == pytest.approx(0.2, abs=0.02)
    assert stress.first_sound(np.zeros(SR, dtype=np.float32), SR) is None


def test_syllables_from_the_lexicon_and_a_made_up_word_falls_back():
    assert stress.syllables("flowing") == 2
    assert stress.syllables("one") == 1
    assert stress.syllables("timbuktu") == 3
    assert stress.syllables("zorbleflax") == stress._vowel_groups("zorbleflax")


@pytest.mark.skipif(not stress._lexicons(), reason="misaki's lexicons are not installed")
def test_a_star_on_word_one_stressed_first_is_taken(no_line_up):
    loc = flow.locate(render(), SR, "*Found* it there, my friend", "pip", 1.0, backend="clone")
    assert loc["clone"]["how"] == "front"
    assert loc["clone"]["first_sound_s"] == pytest.approx(0.2, abs=0.02)
    lo, hi = loc["clone"]["window_s"]
    assert lo == pytest.approx(loc["clone"]["first_sound_s"] - 0.01, abs=1e-3)
    assert hi == pytest.approx(loc["clone"]["first_sound_s"] + 0.16, abs=1e-3)
    assert loc["onset_s"] == pytest.approx(0.29, abs=0.02)
    assert loc["onset_from"].startswith("rise") and loc["word"] == "Found"
    assert "estimate_s" not in loc["clone"]


@pytest.mark.parametrize("text", [
    "*Again* please",              # stressed on its second syllable
    "*Hello* there",               # so is hello (həlˈO): a vowel before its stress
    "*Zorbleflax* now",            # not in the lexicons
    "Okay *now* we go",            # the star on word 2
    "In 2026 *we* go",             # a number before the star
    "GPT *is* here",               # an initialism before the star
    "Hello there, my friend",      # no star
])
def test_any_other_line_runs_the_line_up(no_line_up, text):
    with pytest.raises(Called):
        flow.locate(render(), SR, text, "pip", 1.0, backend="clone")


def test_a_rise_only_well_after_the_first_sound_runs_the_line_up(no_line_up):
    """The only rise is 0.25 s after the first sound, past FRONT_AFTER_S: the line-up."""
    with pytest.raises(Called):
        flow.locate(render(quiet_from=0.2, loud_at=0.45), SR, "*Found* it", "pip", 1.0,
                    backend="clone")
