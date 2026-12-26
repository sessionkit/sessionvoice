"""separator/beats_run.py, the Beat This! runner the separator venv runs for `mouth beats`.

Driven with a FAKE model, numpy only: the suite never imports torch or beat_this. The
protocol: mono f32le at 22050 Hz on stdin, the checkpoint by path and full SHA-256, one
JSON line out; exit 2 refused before the model loads, 1 when the model fails."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import numpy as np
import pytest

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "separator" / "beats_run.py"
HEAVY = ("torch", "beat_this", "torchaudio", "soxr")


def _load():
    before = set(sys.modules)
    spec = importlib.util.spec_from_file_location("beats_run_under_test", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, set(sys.modules) - before


run, IMPORTED = _load()


@pytest.fixture
def ckpt(tmp_path):
    f = tmp_path / "beat_this-final0.ckpt"
    f.write_bytes(b"a stand-in checkpoint")
    return f, hashlib.sha256(f.read_bytes()).hexdigest()


def pcm(seconds: float = 2.0) -> io.BytesIO:
    return io.BytesIO(np.zeros(int(seconds * run.RATE), dtype="<f4").tobytes())


def fake_loader(seen: list, beats=(0.5, 1.0, 1.5), downs=(0.5,), boom=None):
    def load(path, threads):
        seen.append((Path(path), threads))

        def model(x, rate):
            seen.append((len(x), rate))
            if boom:
                raise boom
            return np.array(beats), np.array(downs)
        return model, {"beat_this": "1.1.0", "torch": "2.14.1"}
    return load


def call(argv, stdin, loader):
    out = io.StringIO()
    code = run.main(argv, stdin=stdin, stdout=out, loader=loader)
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


def test_importing_the_runner_loads_no_model_library():
    assert not [m for m in IMPORTED if m.split(".")[0] in HEAVY]


def test_it_prints_the_beats_and_downbeats_in_one_line(ckpt):
    f, sha = ckpt
    seen = []
    code, line = call(["--model", str(f), "--sha256", sha], pcm(2.0),
                      fake_loader(seen, beats=(1.5, 0.5, 1.0004)))
    assert code == 0 and line["ok"] is True
    assert line["beat_times"] == [0.5, 1.0, 1.5] and line["downbeat_times"] == [0.5]
    assert line["versions"] == {"beat_this": "1.1.0", "torch": "2.14.1"}
    assert (line["device"], line["threads"], line["rate"]) == ("cpu", 4, 22050)
    assert line["duration_s"] == 2.0 and line["run_s"] >= 0
    assert seen == [(f, 4), (2 * 22050, 22050)]


@pytest.mark.parametrize("argv, why", [
    (["--sha256", "0" * 64], "--model"),
    (["--model", "{f}", "--sha256", "abc"], "64 hex digits"),
    (["--model", "{f}", "--sha256", "{sha}", "--threads", "0"], "--threads"),
    (["--model", "{f}", "--sha256", "1" * 64], "is not the pinned"),
    (["--model", "{missing}", "--sha256", "{sha}"], "no checkpoint at"),
])
def test_bad_arguments_and_a_wrong_checkpoint_are_refused_before_loading(ckpt, argv, why):
    f, sha = ckpt
    argv = [a.format(f=f, sha=sha, missing=f.with_name("gone.ckpt")) for a in argv]
    seen = []
    code, line = call(argv, pcm(), fake_loader(seen))
    assert code == 2 and line["ok"] is False and why in line["detail"] and seen == []


def test_a_checkpoint_of_another_kind_is_refused(tmp_path):
    f = tmp_path / "model.safetensors"
    f.write_bytes(b"x")
    code, line = call(["--model", str(f), "--sha256", hashlib.sha256(b"x").hexdigest()], pcm(),
                      fake_loader([]))
    assert code == 2 and ".ckpt" in line["detail"]


def test_no_audio_is_refused(ckpt):
    f, sha = ckpt
    code, line = call(["--model", str(f), "--sha256", sha], io.BytesIO(b""), fake_loader([]))
    assert code == 2 and "no audio" in line["detail"]


def test_a_model_that_fails_is_exit_1_in_words(ckpt):
    f, sha = ckpt
    code, line = call(["--model", str(f), "--sha256", sha], pcm(),
                      fake_loader([], boom=RuntimeError("out of memory")))
    assert code == 1 and line["detail"] == "RuntimeError: out of memory"
