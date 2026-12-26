"""The stamps helper: one child, JSON lines, and words for every way it can fail.

The child here is ``tests/fixtures/fake_stamps.py`` (``$MOUTH_STAMPS``): no model, no
network. The real child's own code (mlx-audio, misaki) is not run by any test.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from mouth import kokoro_stamps as ks

FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_stamps.py"


@pytest.fixture
def helper(monkeypatch):
    made = []

    def make(mode: str, **kw) -> ks.Helper:
        monkeypatch.setenv(ks.ENV, f"{sys.executable} {FAKE} {mode}")
        h = ks.Helper(**kw)
        made.append(h)
        return h
    yield make
    for h in made:
        h.close()


def test_one_child_answers_every_line_and_is_kept(helper):
    h = helper("ok")
    a = h.ask("And the Love Boat", "af_sky")
    assert (a["text"], a["voice"], a["speed"]) == ("And the Love Boat", "af_sky", 1.0)
    pid = h._p.pid
    assert h.ask("again", "af_sky", speed=1.1)["speed"] == 1.1
    assert h._p.pid == pid and h.ready["model"] == "fake"


def test_a_child_that_cannot_load_is_unavailable_in_its_own_words(helper):
    with pytest.raises(ks.Unavailable, match="no model here"):
        helper("not-ready").ask("x", "af_sky")


def test_a_child_that_never_says_ready_is_unavailable_after_the_start_timeout(helper):
    h = helper("silent", start_timeout=0.3)
    t0 = time.monotonic()
    with pytest.raises(ks.Unavailable, match="no answer in 0.3 s"):
        h.ask("x", "af_sky")
    assert time.monotonic() - t0 < 3 and h._p is None       # killed, not left waiting


def test_a_line_that_gets_no_answer_fails_and_the_next_ask_starts_a_new_child(helper, monkeypatch):
    h = helper("hang", start_timeout=0.3)   # a child's first line gets the start timeout
    with pytest.raises(ks.Failed, match="no answer in 0.3 s"):
        h.ask("x", "af_sky", timeout=0.1)
    assert h._p is None
    monkeypatch.setenv(ks.ENV, f"{sys.executable} {FAKE} ok")
    assert h.ask("y", "af_sky")["text"] == "y"


def test_a_childs_first_line_may_take_the_start_timeout_and_later_ones_a_lines(helper):
    h = helper("ok", start_timeout=5.0)
    assert not h._warm
    h.ask("x", "af_sky", timeout=0.001)        # the first: the start timeout, so it passes
    assert h._warm


def test_a_child_that_dies_mid_line_fails_that_line(helper):
    with pytest.raises(ks.Failed, match="exited"):
        helper("die").ask("x", "af_sky", timeout=3)


def test_a_refused_line_fails_in_the_childs_words_and_the_child_lives(helper):
    h = helper("refuse")
    with pytest.raises(ks.Failed, match="2 segments"):
        h.ask("a very long line", "af_sky")
    pid = h._p.pid
    with pytest.raises(ks.Failed):
        h.ask("another", "af_sky")
    assert h._p.pid == pid


def test_a_command_that_is_not_there_is_unavailable(monkeypatch):
    monkeypatch.setenv(ks.ENV, "/no/such/stamps-helper")
    with pytest.raises(ks.Unavailable, match="cannot start"):
        ks.Helper().ask("x", "af_sky")


def test_without_the_flow_parts_nothing_is_started_and_the_error_names_them(monkeypatch):
    monkeypatch.delenv(ks.ENV, raising=False)
    monkeypatch.setattr(ks, "missing", lambda: ["misaki", ks.SPACY_MODEL])
    monkeypatch.setattr(ks.subprocess, "Popen", lambda *a, **k: pytest.fail("started a child"))
    with pytest.raises(ks.Unavailable) as e:
        ks.Helper().ask("x", "af_sky")
    assert "misaki" in str(e.value) and "`flow` extra" in str(e.value) and ks.SPACY_MODEL in str(e.value)


def test_missing_lists_absent_modules_then_the_spacy_model(monkeypatch):
    present = {"mlx_audio", "spacy"}
    monkeypatch.setattr(ks.importlib.util, "find_spec",
                        lambda name: object() if name in present else None)
    assert ks.missing() == ["misaki", "num2words", "phonemizer", "espeakng_loader", ks.SPACY_MODEL]
    present.update(ks.MODULES)
    present.add(ks.SPACY_MODEL)
    assert ks.missing() == []


# -- a clone's line: carry ------------------------------------------------------------------------

def test_a_clones_render_reaches_the_child_whole_and_its_line_up_comes_back(helper):
    import numpy as np

    y = (np.random.default_rng(1).uniform(-0.5, 0.5, 24000 * 3)).astype(np.float32)
    y[40000] = -0.95
    c = helper("ok").carry("Timbuktu is far", y, 24000, speed=1.0, cue=0)
    q = (np.clip(y, -1, 1) * 32767).astype("<i2")
    assert (c["n"], c["sum"]) == (len(y), int(q.astype(np.int64).sum()))
    assert c["voices"] == list(ks.REFERENCES) and c["cue"] == 0 and c["text"] == "Timbuktu is far"
    assert c["estimate_s"] == 40000 / 24000


def test_pcm_carries_a_render_to_within_one_step():
    import numpy as np

    y = np.linspace(-1.0, 1.0, 1001, dtype=np.float32)
    back, sr = ks.unpcm(ks.pcm(y, 22050))
    assert sr == 22050 and back.dtype == np.float32 and np.max(np.abs(back - y)) < 1 / 16384


def _stamps_for(words: list) -> dict:
    """Stamps for words given as (text, phonemes): every symbol 4 frames long."""
    toks, i = [], 0
    for text, ph in words:
        toks.append({"text": text, "phonemes": ph, "ps_index": i, "whitespace": True})
        i += len(ph) + 1
    toks[-1]["whitespace"] = False
    phonemes = " ".join(ph for _, ph in words)
    return {"phonemes": phonemes, "pred_dur": [4] * (len(phonemes) + 2), "frame_s": 0.025,
            "tokens": toks}


def test_carry_takes_one_word_in_every_reference_and_leaves_out_one_that_differs(monkeypatch):
    import numpy as np

    from mouth import align

    said = {"af_heart": [("Tim", "tˈɪm"), ("buk", "bˈʌk"), ("tu", "tˈu")],
            "am_michael": [("Timbuktu", "tˌɪmbʌktˈu")],                # one word, not three
            "bm_george": [("Tim", "tɪm"), ("buk", "bˈʌk"), ("tu", "tˈu")]}
    monkeypatch.setattr(ks, "_render", lambda model, mid, text, v, speed:
                        (np.zeros(10, dtype=np.float32), _stamps_for(said[v])))
    got = {}

    def carry(refs, y, sr):
        got["refs"] = [t for _, _, t in refs]
        return {"estimate_s": 0.5, "spread_s": 0.0, "gap_s": 0.0, "how": "limited", "refs": len(refs)}
    monkeypatch.setattr(align, "carry", carry)
    req = {"text": "Tim buk tu", "speed": 1.0, "cue": 1, "voices": list(ks.REFERENCES),
           **ks.pcm(np.zeros(2400, dtype=np.float32), 24000)}
    c = ks._carry(None, "fake", req)
    assert c["word"] == "buk" and c["word_index"] == 1
    # "buk"'s mark follows the start token and "tˈɪm b" (7 symbols of 4 frames) in
    # af_heart, and "tɪm b" (6) in bm_george; less the start the render trims
    assert got["refs"] == [pytest.approx(7 * 0.1 - 0.075), pytest.approx(6 * 0.1 - 0.075)]
    assert any(n.startswith("am_michael:") for n in c["notes"])
