"""speakers/speaker-sidecar2.py, a reference set per mic: refs/SLUG/NAME.wav replaces NAME
for lines from the device with that slug (the keeper's device_slug). A device with no folder
is named against the room set, as before; a set that fails its check falls back to the room
set with one line, and the side-car still starts; a row says which set named it.

Why: on his AirPods the room references (made on another mic) called two thirds of his
speech "other"; a clip of him from the AirPods named most of it. A reference fits one mic.

The stub diarizer labels a frame by its pitch (test_speakers.STUB): 200 Hz is label 0,
400 label 1, 800 label 3. So a clip at 800 Hz in refs/airpods/ makes a voice the room set
calls "other" a name, on the AirPods only."""
import ast, json, os, re, subprocess, sys
from pathlib import Path

import pytest

from test_speakers import T0, _wav, stub_diarizer
from test_speakers_follow import SC

KEEPER_MAIL = Path(__file__).resolve().parent.parent / "keeper" / "ears-mail.py"
AIRPODS = "Luke's AirPods Pro"
LAPTOP = "MacBook Air Microphone"


def lay(tmp_path, lines, device_clips=None):
    """Room refs luke (200 Hz) and tom (400 Hz) in refs/; DEVICE_CLIPS {slug: {name: hz}} in
    refs/SLUG/ (hz None: a file that is not a wav); LINES [(seq, hz, device)] laid out for
    --relabel (hz 0: a line with no audio)."""
    stub_diarizer(tmp_path)
    refs = tmp_path / "refs"; refs.mkdir()
    _wav(refs / "luke.wav", 200, 3); _wav(refs / "tom.wav", 400, 3)
    for slug, clips in (device_clips or {}).items():
        (refs / slug).mkdir()
        for name, hz in clips.items():
            if hz is None:
                (refs / slug / f"{name}.wav").write_bytes(b"not a wav")
            else:
                _wav(refs / slug / f"{name}.wav", hz, 3)
    rec = tmp_path / "rec"; rec.mkdir(); (tmp_path / "logs").mkdir()
    for seq, hz, device in lines:
        _wav(rec / f"{seq}.wav", hz or 800, 2 if hz else 0)
        (rec / f"{seq}.json").write_text(json.dumps(
            {"seq": seq, "kind": "turn", "t0": 0, "t1": 2, "text": "x", "ts": T0, "device": device}))


def run(tmp_path, *extra):
    """The side-car's --relabel over rec/: (proc, rows by seq)."""
    refs, logs = tmp_path / "refs", tmp_path / "logs"
    args = [sys.executable, str(SC), "--enroll-s", "3", "--relabel", str(tmp_path / "rec"),
            "--logdir", str(logs), "--enroll", f"tom={refs / 'tom.wav'}",
            "--enroll", f"luke={refs / 'luke.wav'}", *extra]
    env = dict(os.environ, PYTHONPATH=str(tmp_path / "stub"), STUB_LAST="4")
    p = subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)
    out = logs / "speakers_2030-06-09.jsonl"
    rows = {r["seq"]: r for r in map(json.loads, out.open())} if out.exists() else {}
    return p, rows


def rig(tmp_path, lines, device_clips=None, extra=()):
    lay(tmp_path, lines, device_clips)
    return run(tmp_path, *extra)


def test_an_airpods_line_is_named_by_the_airpods_set_and_a_laptop_line_by_the_room_set(tmp_path):
    p, rows = rig(tmp_path, [(1, 800, AIRPODS), (2, 800, LAPTOP), (3, 400, AIRPODS)],
                  {"airpods": {"luke": 800}})
    assert p.returncode == 0, p.stderr
    assert (rows[1]["speaker"], rows[1]["refset"]) == ("luke", "airpods")
    assert (rows[2]["speaker"], rows[2]["refset"]) == ("other", "room")
    # tom is not replaced on the AirPods: his room clip still names him there
    assert (rows[3]["speaker"], rows[3]["refset"]) == ("tom", "airpods")
    assert "device airpods: its own luke; the rest from the room set" in p.stdout


def test_no_device_folder_no_change(tmp_path):
    p, rows = rig(tmp_path, [(1, 200, AIRPODS), (2, 800, AIRPODS)])
    assert p.returncode == 0, p.stderr
    assert [(r["speaker"], r["refset"]) for r in rows.values()] == [("luke", "room"), ("other", "room")]
    assert "device " not in p.stdout


def test_device_refs_off_uses_the_room_set_for_every_mic(tmp_path):
    p, rows = rig(tmp_path, [(1, 800, AIRPODS)], {"airpods": {"luke": 800}},
                  extra=("--device-refs", "off"))
    assert p.returncode == 0, p.stderr
    assert (rows[1]["speaker"], rows[1]["refset"]) == ("other", "room")


@pytest.mark.parametrize("clips,why", [
    ({"luke": 400}, "failed its check"),       # luke's AirPods clip lands on tom's label
    ({"luke": None}, "could not be read"),     # not a wav
])
def test_a_set_that_fails_falls_back_to_the_room_set_and_the_side_car_starts(tmp_path, clips, why):
    p, rows = rig(tmp_path, [(1, 200, AIRPODS), (2, 800, AIRPODS)], {"airpods": clips})
    assert p.returncode == 0, p.stderr
    assert f"device airpods: its set {why}" in p.stdout and "its lines use the room set" in p.stdout
    assert [(r["speaker"], r["refset"]) for r in rows.values()] == [("luke", "room"), ("other", "room")]


def test_a_clip_for_a_name_the_room_set_lacks_is_left_out_and_said(tmp_path):
    p, rows = rig(tmp_path, [(1, 800, AIRPODS)], {"airpods": {"tars": 800}})
    assert p.returncode == 0, p.stderr
    assert "device airpods: tars not in the room set - left out" in p.stdout
    assert (rows[1]["speaker"], rows[1]["refset"]) == ("other", "room")


def test_a_line_with_no_audio_names_no_set(tmp_path):
    """No audio, no naming: its row is unheard and carries no refset."""
    p, rows = rig(tmp_path, [(1, 800, AIRPODS), (2, 0, AIRPODS)], {"airpods": {"luke": 800}})
    assert p.returncode == 0, p.stderr
    assert rows[1]["refset"] == "airpods"
    assert rows[2]["speaker"] == "unheard" and "refset" not in rows[2]


def _keeper_device_slug():
    src = KEEPER_MAIL.read_text()
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "device_slug")
    ns = {"re": re}
    exec(compile(ast.Module([node], []), "keeper", "exec"), ns)
    return ns["device_slug"]


def _sidecar_device_slug():
    src = SC.read_text()
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "device_slug")
    ns = {"re": re}
    exec(compile(ast.Module([node], []), "sidecar", "exec"), ns)
    return ns["device_slug"]


@pytest.mark.parametrize("name", [
    AIRPODS, "AirPods", LAPTOP, "MacBook Pro Microphone", "BlackHole 2ch", "", None,
    "Jabra Evolve2 65", "B1 (USB)", "  ", "Ünïcode Mic",
])
def test_the_side_car_copy_of_device_slug_equals_the_keepers(name):
    """The side-car's venv imports nothing from ears, so it carries its own device_slug():
    it must give what keeper/ears-mail.py gives, or a set would key on another slug."""
    assert _sidecar_device_slug()(name) == _keeper_device_slug()(name)
