"""The two engines behind lightspeech.py: Parakeet hears and Kokoro speaks, both by onnxruntime
on the processor alone, so a Linux computer needs no graphics card and no Mac.

Only the speech venv holds these libraries (speech/requirements-linux.lock), so load() imports
them and the top of this file does not. Every model is read from the folder given: nothing is
fetched here (lightmodels.py does that).
"""
import os
from pathlib import Path

import numpy

from .lightspeech import RATE, NoVoice

THREADS = 4       # at most: more cores make neither engine faster, and a call needs some too
WINDOW = 20.0     # seconds heard in one go: the memory Parakeet takes grows with them
LEAST = 0.1       # less sound than this holds no word, and Parakeet answers noise to it
SEEK = 8.0        # a longer recording is cut at the quietest place in a window's last seconds
PAUSE = 0.25      # seconds of quiet after a sentence: Kokoro's own is cut off, to start sooner
# A Kokoro voice's first letter is its language. Japanese (j) and Chinese (z) are not here: Kokoro
# learnt them from other sound signs than the ones this pair makes of a text.
LANGS = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it", "p": "pt-br"}


def windows(samples: numpy.ndarray, rate: int, window: float = WINDOW, seek: float = SEEK) -> list:
    """The samples in pieces of at most WINDOW seconds, each cut where the last SEEK seconds of
    it are quietest, so that no word is cut in two. Nothing is lost and nothing comes twice."""
    pieces, most, frame = [], int(window * rate), max(1, int(0.1 * rate))
    while len(samples) > most:
        tail = samples[most - int(seek * rate):most]
        frames = tail[:len(tail) // frame * frame].reshape(-1, frame)
        quiet = int(numpy.square(frames).mean(axis=1).argmin())
        cut = most - len(tail) + quiet * frame + frame // 2
        pieces.append(samples[:cut])
        samples = samples[cut:]
    return pieces + [samples]


def hearing(model, rates):
    """hear(samples, rate) -> str over an onnx-asr MODEL that takes these sample RATES."""
    def hear(samples, rate):
        if len(samples) < LEAST * rate:
            return ""
        if rate not in rates:
            count = max(1, round(len(samples) * 16000 / rate))
            samples = numpy.interp(numpy.linspace(0, len(samples) - 1, count),
                                   numpy.arange(len(samples)), samples).astype(numpy.float32)
            rate = 16000
        said = (model.recognize(piece, sample_rate=rate) for piece in windows(samples, rate))
        words = " ".join(said).replace("<unk>", " ")      # its sign for a sound it has no letters for
        return " ".join(words.split())
    return hear


def speaking(kokoro):
    """speak(text, voice, speed) -> samples at RATE over a kokoro-onnx KOKORO."""
    known = set(kokoro.get_voices())

    def speak(text, voice, speed):
        if voice[0] not in LANGS:
            raise NoVoice("This server cannot speak Japanese or Chinese.")
        if voice not in known:
            raise NoVoice(f"There is no voice {voice}; af_sky is one.")
        if not any(c.isalnum() for c in text):     # "..." or a smile: nothing to say, no fault
            return numpy.zeros(0, numpy.float32)
        samples, rate = kokoro.create(text, voice=voice, speed=speed, lang=LANGS[voice[0]])
        if rate != RATE:
            raise RuntimeError(f"Kokoro spoke at {rate}")
        return numpy.concatenate([samples, numpy.zeros(int(PAUSE * RATE), samples.dtype)])
    return speak


def load(models: Path):
    """(hear, speak) over the files in MODELS, both used once, so the first caller waits for
    neither."""
    from typing import get_args

    import onnx_asr
    import onnxruntime
    from kokoro_onnx import Kokoro
    from onnx_asr.utils import SampleRates

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = min(THREADS, len(os.sched_getaffinity(0))
                                       if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1)
    # onnxruntime keeps for itself the most memory it ever used: 2.3 GB after two minutes of talk.
    # Without its pool it stays at 1.1 GB, a short line comes as soon, and a long one a third later.
    options.enable_cpu_mem_arena = options.enable_mem_pattern = False
    cpu = ["CPUExecutionProvider"]
    parakeet = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", Path(models) / "parakeet",
                                   quantization="int8", sess_options=options, providers=cpu)
    session = onnxruntime.InferenceSession(str(Path(models) / "kokoro-v1.0.int8.onnx"), options, providers=cpu)
    hear = hearing(parakeet, get_args(SampleRates))
    speak = speaking(Kokoro.from_session(session, str(Path(models) / "voices-v1.0.bin")))
    hear(speak("Ready.", "af_sky", 1.0), RATE)
    return hear, speak
