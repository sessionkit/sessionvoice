"""kokoro_stamps - what Kokoro knows about a line before it speaks it.

For a line and a Kokoro voice: the phonemes, with their stress marks, and how many
frames the model holds each phoneme symbol. :mod:`mouth.stress` turns those into the
moment of the line that goes on a beat. The speech server returns audio only, so the
mouth asks Kokoro itself: the same G2P (misaki) and the same duration model, which are
deterministic, so they give the durations the server's render has.

**A helper process, never the player's own.** The player's pacing threads must not
wait on a model. :class:`Helper` starts one child (``python -m mouth.kokoro_stamps
--serve``) the first time a line asks, keeps it, and talks JSON lines over its pipes::

    child, once      {"ready": true, "model": ..., "load_s": ...}
                     {"ready": false, "error": ...}            and it exits
    parent           {"text": ..., "voice": ..., "speed": 1.0}
    child            {"ok": true, "stamps": {...}}  |  {"ok": false, "error": ...}
    parent           {"carry": {"text": ..., "speed": 1.0, "cue": null, "voices": [...],
                                "sr": 24000, "pcm": base64 of s16le mono}}
    child            {"ok": true, "carry": {...}}   |  {"ok": false, "error": ...}

A child that does not answer in time is killed, and the next ask starts another. A
child's first line also loads the voice and warms the model, so it is given the start
timeout, not a line's.
``$MOUTH_STAMPS`` names a command that speaks this protocol instead (split as a shell
would), as ``$MOUTH_SEPARATOR`` does for the separator.

**A clone's line** (``carry``, :meth:`Helper.carry`). A clone render has no stamps, so
the child renders the line in the Kokoro voices :data:`REFERENCES` (it keeps the audio
this time), finds the stressed vowel in each from its stamps (:func:`mouth.stress.estimate`:
the cued word, else the first reference's first stressed word, in every reference), and
carries that moment into the clone's render (:func:`mouth.align.carry`). It answers
with the carry's record, the word, and what the references and the warps took
(``refs_s``, ``warps_s``). A reference whose words do not match the line is left out.

**What it needs** (:func:`missing`): the ``flow`` extra (mlx-audio, misaki and its
English parts) and spaCy's ``en_core_web_sm`` model, which is not on PyPI and is
installed on its own. The child never fetches anything: it runs with
``HF_HUB_OFFLINE=1``, so the Kokoro model must already be in the Hugging Face cache (the
speech server put it there), and it checks for the spaCy model before misaki can try to
download it.

**The stamps**: ``text``, ``voice``, ``speed``, ``model``, ``phonemes``, ``pred_dur``
(frames: the start token, one per phoneme symbol, the end token), ``frame_s``,
``pred_total_s``, ``audio_s``, ``infer_s`` and ``tokens`` (each word's ``text``,
``phonemes``, ``ps_index`` where its phonemes start, and ``whitespace``).
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import shlex
import subprocess
import sys
import threading
import time
from typing import Optional

#: The model the stamps are made with: the one the speech server renders a Kokoro voice with.
MODEL = "mlx-community/Kokoro-82M-bf16"
SPACY_MODEL = "en_core_web_sm"
FRAME_S = 0.025
RATE = 24000
ENV = "MOUTH_STAMPS"
#: The child's cap on MLX's buffer cache, in bytes (``$MOUTH_STAMPS_CACHE_LIMIT``). mlx-audio
#: never caps or clears it, and every render of a new length leaves buffers of a new size
#: behind: uncapped, the child reached a 24 GB footprint in 30 minutes of flow (a clone
#: line's line-up renders three references). The speech server's wrapper caps the same
#: cache at the same 512 MiB (MLX_AUDIO_CACHE_LIMIT), measured enough on its own.
CACHE_LIMIT_ENV = "MOUTH_STAMPS_CACHE_LIMIT"
CACHE_LIMIT = 512 * 1024 * 1024
START_TIMEOUT_S = 120.0     # the first load: the model from disk, spaCy, the voice
ASK_TIMEOUT_S = 10.0
#: The Kokoro voices a clone's line is lined up against (:mod:`mouth.align`). Three
#: score as five on the bench (140 clone renders): the gate passes 115 of 140 either way.
REFERENCES = ("af_heart", "am_michael", "bm_george")
#: What the ``flow`` extra installs, by import name.
MODULES = ("mlx_audio", "misaki", "spacy", "num2words", "phonemizer", "espeakng_loader")


class Unavailable(RuntimeError):
    """Flow's parts are not installed, or the helper cannot start."""


class Failed(RuntimeError):
    """The helper did not give stamps for this line."""


def missing() -> list[str]:
    """What flow needs that is not installed here: module names, then the spaCy model."""
    out = [m for m in MODULES if importlib.util.find_spec(m) is None]
    if "spacy" not in out and importlib.util.find_spec(SPACY_MODEL) is None:
        out.append(SPACY_MODEL)
    return out


def how_to_install(miss: list[str]) -> str:
    parts = []
    if [m for m in miss if m != SPACY_MODEL]:
        parts.append("install sessionvoice's `flow` extra")
    if SPACY_MODEL in miss:
        parts.append(f"install spaCy's {SPACY_MODEL} model (docs/mouth.md)")
    return "flow needs " + ", ".join(miss) + ": " + " and ".join(parts)


# ---- the child ------------------------------------------------------------------------------

def _render(model, model_id: str, text: str, voice: str, speed: float) -> tuple:
    """``(audio, stamps)``: one Kokoro render of ``text`` and what it knows about it."""
    import numpy as np

    pipe = model._get_pipeline(voice[0])    # 'a' American, 'b' British: the voice's first letter
    t0 = time.time()
    res = list(pipe(text, voice=voice, speed=speed))
    infer_s = time.time() - t0
    if len(res) != 1:
        raise ValueError(f"the line came back in {len(res)} segments, not one")
    r = res[0]
    pd = [int(x) for x in np.array(r.pred_dur).reshape(-1)]
    toks, i = [], 0
    for t in r.tokens:
        ph = t.phonemes or ""
        toks.append({"text": t.text, "phonemes": ph, "ps_index": i,
                     "whitespace": bool(t.whitespace)})
        i += len(ph) + (1 if t.whitespace else 0)
    rebuilt = "".join(t["phonemes"] + (" " if t["whitespace"] else "") for t in toks).strip()
    if rebuilt != r.phonemes.strip() or len(pd) != len(r.phonemes) + 2:
        raise ValueError("the words do not rebuild the phonemes, or the durations do not "
                         "number them")
    audio = np.array(r.audio, dtype=np.float32).reshape(-1)
    return audio, {"text": text, "voice": voice, "speed": speed, "model": model_id,
                   "phonemes": r.phonemes, "pred_dur": pd, "frame_s": FRAME_S,
                   "pred_total_s": sum(pd) * FRAME_S, "audio_s": len(audio) / RATE,
                   "infer_s": round(infer_s, 3), "tokens": toks}


def _stamps(model, model_id: str, text: str, voice: str, speed: float) -> dict:
    return _render(model, model_id, text, voice, speed)[1]


def pcm(y, sr: int) -> dict:
    """A render as a ``carry`` request carries it: ``{"sr", "pcm"}``, s16le, base64."""
    import base64

    import numpy as np

    x = np.clip(np.asarray(y, dtype=np.float32).reshape(-1), -1.0, 1.0)
    return {"sr": int(sr), "pcm": base64.b64encode((x * 32767).astype("<i2").tobytes()).decode()}


def unpcm(req: dict):
    """:func:`pcm`'s render back: ``(float32 samples, sr)``."""
    import base64

    import numpy as np

    x = np.frombuffer(base64.b64decode(req["pcm"]), dtype="<i2").astype(np.float32) / 32768.0
    return x, int(req["sr"])


def _carry(model, model_id: str, req: dict) -> dict:
    """The child's ``carry``: the references, then :func:`mouth.align.carry`."""
    from . import align, stress

    text, speed = str(req["text"]), float(req.get("speed") or 1.0)
    cue = req.get("cue")
    y, sr = unpcm(req)
    voices = [str(v) for v in (req.get("voices") or REFERENCES)]
    t0 = time.time()
    refs, first, left = [], None, []
    for v in voices:
        audio, st = _render(model, model_id, text, v, speed)
        try:
            # the first reference's word, as a cue: a LINE index (word_index counts the
            # stamps' words, which keep "ninety-eight" whole)
            e = stress.estimate(st, text, cue if first is None else first["line_index"])
        except stress.Mismatch as m:
            left.append(f"{v}: {m}")
            continue
        if first is not None and e["word"] != first["word"]:
            # a voice that keeps other words whole ("Timbuktu" for "Tim buk tu") lines up
            # by its letters, but its stress is that whole word's: align.carry wants every
            # reference on the one word, so it is left out, as a Mismatch is
            left.append(f"{v}: its word is {e['word']!r}, not {first['word']!r}")
            continue
        first = first or e
        refs.append((audio, RATE, e["estimate_s"]))
    if first is None:
        raise ValueError("no reference matches the line: " + "; ".join(left))
    t1 = time.time()
    c = align.carry(refs, y, sr)
    return {**c, "word": first["word"], "word_index": first["word_index"],
            "phonemes": first["phonemes"], "notes": first["notes"] + left,
            "voices": voices, "refs_s": round(t1 - t0, 3), "warps_s": round(time.time() - t1, 3)}


def _cap_cache() -> Optional[int]:
    """Cap MLX's buffer cache (:data:`CACHE_LIMIT`, or ``$MOUTH_STAMPS_CACHE_LIMIT``):
    the limit set, or None when it could not be (a warning on stderr; the child goes on)."""
    try:
        limit = int(os.environ.get(CACHE_LIMIT_ENV, CACHE_LIMIT))
        import mlx.core as mx

        mx.set_cache_limit(limit)
        return limit
    except Exception as e:  # noqa: BLE001 - an uncapped cache is today's child, never a lost one
        print(f"kokoro_stamps: the MLX cache could not be capped: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
        return None


def serve(model_id: str = MODEL) -> int:
    """The child: load once, then one reply per request line until stdin closes."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    proto = os.fdopen(os.dup(1), "w")   # stdout is the protocol; a library's prints go to stderr
    os.dup2(2, 1)

    def say(obj: dict) -> None:
        print(json.dumps(obj, ensure_ascii=False), file=proto, flush=True)

    try:
        miss = missing()
        if miss:
            raise Unavailable(how_to_install(miss))
        cache_limit = _cap_cache()
        from mlx_audio.tts.utils import load_model

        t0 = time.time()
        model = load_model(model_id)
        model._get_pipeline("a")    # the G2P and spaCy load here, not inside the first line
    except Exception as e:  # noqa: BLE001 - the parent is told, in words
        say({"ready": False, "error": f"{type(e).__name__}: {e}"[:400]})
        return 2
    say({"ready": True, "model": model_id, "load_s": round(time.time() - t0, 3),
         "cache_limit": cache_limit})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            if "carry" in req:
                say({"ok": True, "carry": _carry(model, model_id, req["carry"])})
                continue
            st = _stamps(model, model_id, str(req["text"]), str(req["voice"]),
                         float(req.get("speed") or 1.0))
            say({"ok": True, "stamps": st})
        except Exception as e:  # noqa: BLE001 - one bad line never ends the helper
            say({"ok": False, "error": f"{type(e).__name__}: {e}"[:400]})
    return 0


# ---- the parent -----------------------------------------------------------------------------

class Helper:
    """The one stamps child, started at the first ask and kept."""

    def __init__(self, model: str = MODEL, start_timeout: float = START_TIMEOUT_S) -> None:
        self.model, self.start_timeout = model, start_timeout
        self.ready: Optional[dict] = None      # the child's first line
        self._warm = False                     # this child has answered a line
        self._p: Optional[subprocess.Popen] = None
        self._q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()

    def argv(self) -> list[str]:
        cmd = os.environ.get(ENV)
        if cmd:
            return shlex.split(cmd)
        return [sys.executable, "-m", "mouth.kokoro_stamps", "--serve", "--model", self.model]

    def _read(self, p: subprocess.Popen, q: queue.Queue) -> None:
        for line in p.stdout:   # type: ignore[union-attr]
            q.put(line)
        q.put(None)             # the child closed its end

    def _line(self, timeout: float) -> dict:
        try:
            line = self._q.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise Failed(f"the stamps helper gave no answer in {timeout:g} s") from None
        if line is None:
            self.close()
            raise Failed("the stamps helper exited")
        try:
            return json.loads(line)
        except ValueError:
            self.close()
            raise Failed(f"the stamps helper answered with no JSON: {line[:120]!r}") from None

    def _start(self) -> None:
        if os.environ.get(ENV) is None:
            miss = missing()
            if miss:
                raise Unavailable(how_to_install(miss))
        self._q = queue.Queue()
        try:
            self._p = subprocess.Popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError as e:
            raise Unavailable(f"the stamps helper cannot start: {e}") from e
        threading.Thread(target=self._read, args=(self._p, self._q), daemon=True,
                         name="stamps-reader").start()
        try:
            first = self._line(self.start_timeout)
        except Failed as e:
            raise Unavailable(str(e)) from None
        if not first.get("ready"):
            self.close()
            raise Unavailable(str(first.get("error") or "the stamps helper is not ready"))
        self.ready, self._warm = first, False

    @property
    def running(self) -> bool:
        """A child is up (it may still be loading: :meth:`start` returns once it is ready)."""
        return self._p is not None and self._p.poll() is None

    def start(self) -> None:
        """Start the child now, as the first ask would, and return once it is ready.
        :class:`Unavailable` if it cannot run here."""
        with self._lock:
            if not self.running:
                self._start()

    def ask(self, text: str, voice: str, speed: float = 1.0,
            timeout: float = ASK_TIMEOUT_S) -> dict:
        """The stamps for one line. :class:`Unavailable` if the helper cannot run here;
        :class:`Failed` if it gave none for this line (it is restarted at the next ask
        when it died or hung)."""
        return self._ask({"text": text, "voice": voice, "speed": speed}, "stamps", timeout)

    def carry(self, text: str, y, sr: int, speed: float = 1.0, cue: Optional[int] = None,
              voices: Optional[list] = None, timeout: float = ASK_TIMEOUT_S) -> dict:
        """Where a clone's render ``y`` of ``text`` puts its stressed vowel, lined up
        against Kokoro references: :func:`mouth.align.carry`'s record, with ``word``,
        ``word_index``, ``refs_s`` and ``warps_s``. Fails as :meth:`ask` does."""
        req = {"text": text, "speed": speed, "cue": cue,
               "voices": list(voices or REFERENCES), **pcm(y, sr)}
        return self._ask({"carry": req}, "carry", timeout)

    def _ask(self, req: dict, key: str, timeout: float) -> dict:
        with self._lock:
            if self._p is None or self._p.poll() is not None:
                self._start()
            try:
                self._p.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")   # type: ignore[union-attr]
                self._p.stdin.flush()                                            # type: ignore[union-attr]
            except (OSError, ValueError):
                self.close()
                raise Failed("the stamps helper exited") from None
            r = self._line(timeout if self._warm else max(timeout, self.start_timeout))
            self._warm = True
            if not r.get("ok"):
                raise Failed(str(r.get("error") or f"no {key}"))
            return r[key]

    def close(self) -> None:
        p, self._p = self._p, None
        if p is None:
            return
        try:
            p.kill()
            p.wait(2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for f in (p.stdin, p.stdout):
            try:
                f.close()   # type: ignore[union-attr]
            except OSError:
                pass


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m mouth.kokoro_stamps")
    ap.add_argument("--serve", action="store_true", help="the helper: JSON lines on stdin and stdout")
    ap.add_argument("--model", default=MODEL)
    a = ap.parse_args(argv)
    if not a.serve:
        miss = missing()
        print(json.dumps({"available": not miss, "missing": miss, "model": a.model}))
        return 0 if not miss else 2
    return serve(a.model)


if __name__ == "__main__":
    sys.exit(main())
