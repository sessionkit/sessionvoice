"""A cut preview of a line still being spoken says so, with no pointer.

Over its budget, a heard line is cut and ends with a pointer to the whole
line: "(+N chars; whole line: seq S in FILE)". For a PARTIAL preview, S was
the last partial's seq, one chunk of a line that exists nowhere yet; a
seat that followed it read the log three times and searched mail twice,
and the finished turn reached it by itself 5 s after the speaker stopped.

- A cut partial preview ends "(+N chars; still speaking; the whole line
  follows when they stop)", and names no seq.
- A cut finished turn keeps its pointer.
"""
from __future__ import annotations

from ears import heard

LONG = "word " * 400


def _cut(item: heard._Item) -> str:
    text, _ = heard.render([item], budget_tokens=60)
    return text


def test_a_cut_partial_preview_says_still_speaking_and_names_no_seq():
    text = _cut(heard._Item(f"[heard mic1 12:58:01 partial] {LONG}…", 10, 42, partial=True))
    assert text.endswith(f"chars; {heard.STILL_SPEAKING})"), text[-120:]
    assert "seq" not in text and "whole line:" not in text


def test_a_cut_finished_turn_keeps_its_pointer():
    text = _cut(heard._Item(f"[heard mic1 12:59:05] {LONG}", 43, 43))
    assert text.endswith("whole line: seq 43 in the heard log)"), text[-120:]


def test_an_uncut_partial_preview_is_unchanged():
    line = "[heard mic1 12:58:01 partial] and the next …"
    assert heard.render([heard._Item(line, 1, 2, partial=True)])[0] == line


def test_collapse_marks_a_pending_run_of_partials_as_a_preview(tmp_path, monkeypatch):
    """The flag comes from `collapse`, the one place a pending run of
    partials becomes a preview; a finished turn's item is not one."""
    monkeypatch.setenv("SESSIONVOICE_HOME", str(tmp_path / "home"))
    start = heard.last_seq()
    heard.partial("one", device="mic1")
    heard.turn("one two", device="mic1", detector="silence")
    heard.partial("hello", device="mic1")
    heard.partial("there", device="mic1")
    recs, _ = heard.read_after(start or 0)
    items = [it for it in heard.collapse(recs) if it.text]
    previews = [it for it in items if "partial]" in it.text]
    turns = [it for it in items if "one two" in it.text]
    assert len(previews) == 1 and previews[0].partial, [i.text for i in items]
    assert len(turns) == 1 and not turns[0].partial
