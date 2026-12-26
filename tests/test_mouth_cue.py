"""mouth cue and the clipboard hook (mouth.cues).

A cue is a short WAV queued as a LINE: it waits behind the line queued
before it, unlike `mouth play`, whose file is a bed that mixes at once. The user
heard a played file and its line out of step on the audition. The clipboard
hook cues clip-write after an agent's pbcopy and clip-read after its pbpaste
(his ask).

Nothing plays: a temp mouth dir whose player.lock the test holds (so no player
starts), the null device, the silence backend and a refusing sendmail.
"""
from __future__ import annotations

import fcntl
import json
import os
import shlex
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

import mouth
from mouth import bed, level, notice, voices
from mouth import box as _box
from mouth import cues as _cue
from tests import env_fence

ROOT = Path(__file__).resolve().parents[1]
REFUSE = ROOT / "tests" / "fixtures" / "refuse_sendmail.py"


@pytest.fixture
def rig(tmp_path, monkeypatch, fake_message_on_path):
    d = tmp_path / "mouth"
    (tmp_path / "home").mkdir()
    d.mkdir()
    env = {
        "HOME": tmp_path / "home", "VOICEMODE_BASE_DIR": tmp_path / "base", "MOUTH_DIR": d,
        "MOUTH_MAILBOX": d / "box", "MOUTH_AUDIO_DIR": tmp_path / "audio",
        "MOUTH_LOG_DIR": tmp_path / "mouth-logs", "MOUTH_SETTINGS": tmp_path / "mouth.json",
        "VOICEMODE_VOICES_DIR": tmp_path / "voices", "MOUTH_DEVICE": "null",
        "MOUTH_BACKEND": "silence", "MOUTH_SESSION_BIN": "",
        "MOUTH_SENDMAIL": shlex.join([sys.executable, str(REFUSE)]),
        "VOICEMODE_AGENT": "vera", "VOICEMODE_SESSION_ID": "s-vera-1",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    for k in ("EARS_MOUTH", "MOUTH_KEEP_AUDIO", "MOUTH_NOTICE", "MOUTH_MAIL_LOG"):
        env_fence.delenv(monkeypatch, k)
    lock = os.open(str(d / "player.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)              # "a player holds its lock": none starts
    try:
        yield SimpleNamespace(d=d, tmp=tmp_path)
    finally:
        os.close(lock)


def queued(rig):
    return [_box.public(x) for x in _box.Queue(rig.d).lines()]


# -- the sounds ----------------------------------------------------------

@pytest.mark.parametrize("name", ["clip-write", "clip-read"])
def test_the_clipboard_cues_ship_short_and_quiet(name):
    """Each ships as a WAV under 400 ms that never peaks over -6 dBFS."""
    with wave.open(str(_cue.SOUNDS / f"{name}.wav")) as w:
        frames, rate = w.readframes(w.getnframes()), w.getframerate()
        assert w.getnchannels() == 1 and w.getsampwidth() == 2
    assert len(frames) / 2 / rate < 0.4
    peak = max(abs(int.from_bytes(frames[i:i + 2], "little", signed=True))
               for i in range(0, len(frames), 2))
    assert peak <= 32767 * 0.5 + 1


def test_resolve_takes_a_name_or_a_wav_and_refuses_the_rest(tmp_path):
    assert _cue.resolve("clip-write") == ("clip-write", _cue.SOUNDS / "clip-write.wav")
    w = tmp_path / "ding.wav"
    w.write_bytes((_cue.SOUNDS / "clip-read.wav").read_bytes())
    assert _cue.resolve(str(w)) == ("ding", w.resolve())
    for bad in ("clip-nope", str(tmp_path / "absent.wav"), "../sounds/clip-write"):
        with pytest.raises(ValueError, match="no cue"):
            _cue.resolve(bad)


# -- a cue is a line, not a bed --------------------------------------------

def test_a_cue_waits_behind_the_line_queued_before_it(rig):
    """The point of a cue: line, then ding, in the order they were queued."""
    line = mouth.say("I'll put that on your clipboard.", spawn=False)
    ding = mouth.cue("clip-write", spawn=False)
    order = [x["utt"] for x in queued(rig)]
    assert order == [line["utt"], ding["utt"]]


def test_a_cue_is_a_line_with_a_file_never_a_bed(rig):
    item = mouth.cue("clip-read", spawn=False)
    got = next(x for x in queued(rig) if x["utt"] == item["utt"])
    assert got["cue"] == "clip-read" and got["file"] == str(_cue.SOUNDS / "clip-read.wav")
    assert got["text"] == "[cue clip-read]"
    assert not voices.played_file(got)            # the speech lane: never a bed
    assert not bed.is_file(got)
    assert got["lead_s"] == 0                     # no lead before a ding
    assert got["expires_s"] == _cue.EXPIRES_S     # a late ding says nothing
    for k in ("duck", "instrumental", "split_wait"):   # a played file's keys: none ride
        assert k not in got, k


def test_a_played_file_is_still_a_bed(rig):
    """Control: mouth play is unchanged."""
    item = mouth.play(str(_cue.SOUNDS / "clip-write.wav"), spawn=False, instrumental=False)
    got = next(x for x in queued(rig) if x["utt"] == item["utt"])
    assert voices.played_file(got) and bed.is_file(got)


def test_a_cue_takes_a_line_volume_not_play_volume(rig):
    Path(os.environ["MOUTH_SETTINGS"]).write_text(json.dumps({"volume": 70, "play_volume": 20}))
    got = mouth.cue("clip-write", spawn=False)
    assert got.get("volume", 70) == 70


def test_a_cue_is_never_levelled_and_never_mailed():
    item = {"utt": "abc", "file": "/x.wav", "cue": "clip-write", "voice": "af_sky",
            "backend": "file", "session": "s-vera-1"}
    assert level.for_line(item, "file", 48000) == (None, None)
    assert notice._decide(item, {"reason": "barge-in", "cut": True}) == (None, notice.CUE_QUIET)


# -- the hook --------------------------------------------------------------

@pytest.mark.parametrize("cmd,kind", [
    ("printf 'x' | pbcopy", "write"),
    ("pbpaste", "read"),
    ("pbpaste | sed 's/a/b/' | pbcopy", "write"),         # both: the clipboard changed
    ("nice -n 15 pbcopy < f", "write"),
    ("LANG=C /usr/bin/pbpaste | wc -l", "read"),
    ("cd x && pbcopy < f", "write"),
    ("if true; then pbcopy < f; fi", "write"),
    ("x=$(pbpaste)", "read"),
    ("echo pbcopy", None),                                 # an argument
    ("echo 'a | pbcopy'", None),                           # in quotes
    ('git commit -m "use pbcopy"', None),
    ("echo then pbcopy", None),                            # a keyword only counts first
    ("grep pbcopy f # | pbcopy", None),                    # a comment
    ("cat > f <<'EOF'\npbcopy\nEOF\necho done", None),     # a heredoc body is data
    ("cat > f <<EOF\nx | pbcopy\nEOF\npbpaste > y", "read"),
    ("echo 'unclosed", None),
    ("", None),
    # a command substitution runs inside double quotes too
    ('x="$(pbpaste)"', "read"),
    ('echo "$(pbpaste)"', "read"),
    ('echo "`pbpaste`"', "read"),
    ("x=`pbpaste`", "read"),
    ('echo "$(echo "$(pbpaste)")"', "read"),
    ("echo '$(pbpaste)'", None),                           # single quotes are data
    ("echo $((1+2)) | wc", None),                          # arithmetic, not a command
    # a heredoc ends only at its word alone; <<- lets tabs lead it
    ("cat <<'EOF'\n  EOF\npbcopy\nEOF\necho ok", None),
    ("cat <<-EOF\n\tpbcopy\n\tEOF\necho ok", None),
    # a here-string, or a << in quotes, has no body to strip
    ("tr a b <<<hello\npbcopy < f", "write"),
    ('echo "a <<EOF"\npbcopy < f', "write"),
    # wrappers with an argument
    ("sudo -u x pbcopy < f", "write"),
    ("timeout 5 pbpaste", "read"),
    ("timeout 2.5s pbpaste", "read"),
])
def test_clip_kind_reads_only_commands(cmd, kind):
    assert _cue.clip_kind(cmd) == kind


def payload(cmd, **resp):
    return {"hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": cmd}, "tool_response": {"stdout": "", **resp}}


def test_hook_cue_names_the_sound_for_a_finished_bash_call():
    assert _cue.hook_cue(payload("pbcopy < f")) == "clip-write"
    assert _cue.hook_cue(payload("pbpaste")) == "clip-read"
    assert _cue.hook_cue(payload("ls")) is None


@pytest.mark.parametrize("p", [
    payload("pbcopy < f", interrupted=True),
    payload("pbcopy < f", exit_code=1),
    payload("pbcopy < f", is_error=True),
    {**payload("pbcopy < f"), "tool_name": "Read"},
    {**payload("pbcopy < f"), "hook_event_name": "PreToolUse"},
    {"tool_name": "Bash", "tool_input": {}},
])
def test_hook_cue_is_silent_for_a_failed_or_other_call(p):
    assert _cue.hook_cue(p) is None


def test_hook_queues_once_and_never_raises():
    got = []
    assert _cue.hook(json.dumps(payload("pbpaste | tr a b | pbcopy")), queue=got.append) == "clip-write"
    assert got == ["clip-write"]
    assert _cue.hook("not json", queue=got.append) is None

    def boom(_name):
        raise OSError("the box is gone")
    assert _cue.hook(json.dumps(payload("pbcopy < f")), queue=boom) is None


def test_hook_queues_nothing_with_no_player(tmp_path, monkeypatch):
    """No mouth running: silence, and no player is started for a ding."""
    d = tmp_path / "mouth"
    d.mkdir()
    monkeypatch.setenv("MOUTH_DIR", str(d))
    monkeypatch.setattr(mouth, "cue", lambda *a, **k: pytest.fail("queued with no player"))
    assert _cue.hook(json.dumps(payload("pbcopy < f"))) is None


def test_the_hook_verb_exits_0_on_anything(rig, monkeypatch, capsys):
    from mouth.__main__ import main

    for text in ("", "{", json.dumps(payload("pbcopy < f"))):
        monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(text))
        assert main(["hook", "clipboard"]) == 0
    assert [x.get("cue") for x in queued(rig)] == ["clip-write"]
    assert capsys.readouterr().out == ""


# -- the machinery's droplet stays quiet for a cue (keeper/mouth-sounds.py) --

def test_no_droplet_plays_over_a_cue(tmp_path):
    """mouth-sounds plays a droplet for every line that lands; a cue is a sound of its
    own, so a droplet over it would blur the two. A plain line still drops."""
    pytest.importorskip("numpy")
    import time

    from tests.test_mouth_sounds_wake import Keeper

    k = Keeper(tmp_path, backstop="0.05")
    try:
        new = tmp_path / "md/new"
        for utt, extra in (("cueutt1", {"cue": "clip-write", "file": "/x.wav"}), ("lineutt1", None)):
            tmp = new.parent / f"{utt}.tmp"
            hdr = f"X-Mouth-Utt: {utt}\n" + (f"X-Mouth-Extra: {json.dumps(extra)}\n" if extra else "")
            tmp.write_text(hdr + "\nhi\n")
            os.rename(tmp, new / f"1.{utt}.host")
            time.sleep(0.2)
        k.wait_for(1, "drop", within=3)
        time.sleep(0.3)
        assert [r["utt"] for r in k.lines("drop")] == ["lineutt1"]
    finally:
        k.close()
