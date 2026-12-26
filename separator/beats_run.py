"""beats_run.py - find one song's beats and downbeats with Beat This!, in the separator venv.

``mouth beats`` runs this script with the separator venv's python, never the mouth's own
(:mod:`mouth.beats`). It ships beside ``run.py`` as package data
(``mouth/_separator/beats_run.py``) and imports nothing from the mouth.

Beat This! is CPJKU's beat and downbeat tracker (Foscarin, Schlüter and Widmer, ISMIR 2024;
``beat-this`` on PyPI). It hears the full mix, which is what it was trained on: no split is
needed.

**The protocol.**

    python beats_run.py --model FILE --sha256 HEX [--threads N]

- **stdin:** the song as raw PCM, 32-bit float little-endian, 22050 Hz, mono
  (``ffmpeg ... -f f32le -ar 22050 -ac 1 -``), the rate the model hears. Read to the end.
- **FILE:** the checkpoint (``final0``, a ``.ckpt``), by path. Its SHA-256 must equal HEX,
  in full, or nothing is loaded. It is read with ``torch.load(weights_only=True)``. The
  runner never fetches anything.
- **stdout:** ONE JSON line. On success ``ok: true`` with ``beat_times`` and
  ``downbeat_times`` (seconds, to the ms, ascending), ``versions`` (beat_this, torch),
  ``device``, ``threads``, ``rate``, ``duration_s`` and ``run_s``. On failure ``ok: false``
  and ``detail``.
- **Exit:** 0 found; 2 refused before the model was loaded (bad arguments, no checkpoint, a
  checksum that does not match, no audio on stdin); 1 the model failed.

It runs on the CPU, with torch's threads set to ``--threads`` (default 4). On an M-series
Mac a five-minute song takes about 3 s; the GPU (MPS) gives the same beats but spends
about 3.6 s warming up on its first call, so a one-shot run gains nothing from it. The
beats come from Beat This!'s own peak picking (``dbn=False``), on its 50 frames a second:
a beat is on a 20 ms grid.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

RATE = 22050
SAMPLE_BYTES = 4                      # f32le
DEFAULT_THREADS = 4
EXIT_FAILED, EXIT_REFUSED = 1, 2


class Refused(Exception):
    """Refused before the model was loaded: exit 2."""


class Failed(Exception):
    """The model failed: exit 1."""


def read_pcm(stream) -> np.ndarray:
    """All of STREAM as mono float32; a trailing partial sample is dropped."""
    raw = stream.read()
    n = len(raw) // SAMPLE_BYTES
    return np.frombuffer(raw[:n * SAMPLE_BYTES], dtype="<f4").astype(np.float32)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_model(path: Path, sha256: str) -> None:
    """Refuse a checkpoint that is missing, of an unknown kind, or not the pinned bytes."""
    if path.suffix != ".ckpt":
        raise Refused(f"{path.name}: a Beat This! checkpoint is a .ckpt file")
    if not path.is_file():
        raise Refused(f"no checkpoint at {path}")
    got = sha256_of(path)
    if got != sha256.lower():
        raise Refused(f"{path.name}: sha256 {got} is not the pinned {sha256.lower()}")


def load_beat_this(path: Path, threads: int):
    """A callable ``(signal, rate) -> (beats, downbeats)`` from the checkpoint in PATH
    (already checked), and the beat_this and torch versions."""
    import torch
    from importlib.metadata import version
    from beat_this.inference import Audio2Beats
    torch.set_num_threads(threads)
    model = Audio2Beats(checkpoint_path=str(path), device="cpu", dbn=False)
    return model, {"beat_this": version("beat-this"), "torch": torch.__version__}


def times(x) -> list:
    return [round(float(t), 3) for t in sorted(np.asarray(x, dtype=np.float64).ravel())]


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused(message)


def parse(argv) -> argparse.Namespace:
    p = _Parser(prog="beats_run.py", add_help=False)
    p.add_argument("--model", required=True, type=Path)
    p.add_argument("--sha256", required=True)
    p.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    args = p.parse_args(argv)
    if args.threads < 1:
        raise Refused("--threads must be 1 or more")
    if len(args.sha256) != 64 or any(c not in "0123456789abcdefABCDEF" for c in args.sha256):
        raise Refused("--sha256 must be the checkpoint's full sha256, 64 hex digits")
    return args


def main(argv=None, stdin=None, stdout=None, loader=load_beat_this) -> int:
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout
    t0 = time.monotonic()
    try:
        args = parse(sys.argv[1:] if argv is None else argv)
        check_model(args.model, args.sha256)
        x = read_pcm(stdin)
        if not len(x):
            raise Refused("no audio on stdin")
        try:
            model, versions = loader(args.model, args.threads)
            beats, downs = model(x, RATE)
        except (Refused, Failed):
            raise
        except Exception as exc:                      # the model or torch
            raise Failed(f"{type(exc).__name__}: {exc}") from exc
    except Refused as exc:
        print(json.dumps({"ok": False, "detail": str(exc)}), file=stdout, flush=True)
        return EXIT_REFUSED
    except Failed as exc:
        print(json.dumps({"ok": False, "detail": str(exc)}), file=stdout, flush=True)
        return EXIT_FAILED
    line = {"ok": True, "beat_times": times(beats), "downbeat_times": times(downs),
            "versions": versions, "device": "cpu", "threads": args.threads, "rate": RATE,
            "duration_s": round(len(x) / RATE, 3), "run_s": round(time.monotonic() - t0, 3)}
    print(json.dumps(line), file=stdout, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
