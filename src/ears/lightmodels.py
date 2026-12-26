"""The light speech server's models, each pinned by its address, its size and its sha256, and
fetched into one folder. Stdlib only: `ears services install` runs this before there is a venv.

A file is fetched as NAME.part and gets its name only when its sum is right, so a file with the
right name is a whole one. A fetch that was cut off goes on from where it was.
"""
import hashlib
import http.client
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple

_PARAKEET = ("https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx/resolve/"
             "14bad591109f9512ad41f964d38c55b3c5d4a67e/")
_KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
PATIENCE = 30      # seconds without a byte
TRIES = 4          # in a row that bring nothing new
PAUSE = 1          # seconds after the first of them, then twice as long each time


class Model(NamedTuple):
    name: str      # under the models' folder
    url: str
    size: int
    sha256: str


MODELS = (
    Model("parakeet/config.json", _PARAKEET + "config.json", 221,
          "eaab520009b972fb278a2ecdadb80661031aac7d14cda8b23b6a89eefe1ddd1c"),
    Model("parakeet/vocab.txt", _PARAKEET + "vocab.txt", 93939,
          "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
    Model("parakeet/decoder_joint-model.int8.onnx", _PARAKEET + "decoder_joint-model.int8.onnx", 23543873,
          "4a4a463225c6fb65618ce2d26b4a38e825a372a170b7dcbc1cd23a3e6d6dc5b0"),
    Model("voices-v1.0.bin", _KOKORO + "voices-v1.0.bin", 28214398,
          "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
    Model("kokoro-v1.0.int8.onnx", _KOKORO + "kokoro-v1.0.int8.onnx", 92361271,
          "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb"),
    Model("parakeet/encoder-model.int8.onnx", _PARAKEET + "encoder-model.int8.onnx", 636386400,
          "9aae7296cc0207f48dab8f983a8a359ec21cf7bdc224d0e70af1a817681cc441"),
)
TOTAL = sum(m.size for m in MODELS)


class NotFetched(Exception):
    """One plain sentence: what is missing and why."""


def _sum(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _slow(f)


def _slow(f) -> str:       # python 3.10
    h = hashlib.sha256()
    while block := f.read(1 << 20):
        h.update(block)
    return h.hexdigest()


def there(folder: Path, model: Model) -> bool:
    """The file is there, whole: its size and its sum are the pinned ones."""
    path = Path(folder) / model.name
    return path.is_file() and path.stat().st_size == model.size and _sum(path) == model.sha256


def missing(folder: Path, models=MODELS) -> list[Model]:
    return [m for m in models if not there(folder, m)]


def _more(part: Path, model: Model, say) -> None:
    """Add to PART what the server still has of MODEL."""
    have = part.stat().st_size if part.exists() else 0
    asked = urllib.request.Request(model.url, headers={"User-Agent": "sessionkit", "Range": f"bytes={have}-"})
    with urllib.request.urlopen(asked, timeout=PATIENCE) as answer:
        on = answer.status == 206       # a server that knows no ranges sends the whole: begin again
        with open(part, "ab" if on else "wb") as out:
            have = have if on else 0
            while block := answer.read(1 << 20):
                have += len(block)
                if have > model.size:
                    raise NotFetched(f"{model.name}: more came than the {model.size} bytes it has")
                out.write(block)
                say(model, have)


def fetch_one(folder: Path, model: Model, say=lambda model, have: None) -> None:
    """MODEL into FOLDER, or NotFetched. What had come of it stays for the next time, unless
    it was wrong."""
    path = Path(folder) / model.name
    part = path.with_name(path.name + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    if part.exists() and part.stat().st_size > model.size:
        part.unlink()
    idle, why = 0, None
    while (have := part.stat().st_size if part.exists() else 0) < model.size:
        if idle == TRIES:
            raise NotFetched(f"{model.name}: {why or 'the server closed early'}, {have} of {model.size} bytes")
        try:
            _more(part, model, say)
            why = None
        except urllib.error.HTTPError as e:
            why = f"the server answered {e.code}"
        except OSError as e:            # a timeout, a reset, no network: URLError is one too
            why = str(getattr(e, "reason", None) or e) or type(e).__name__
        except http.client.HTTPException as e:      # no HTTP, as a proxy may send
            why = f"the answer was cut short or no HTTP ({type(e).__name__})"
        now = part.stat().st_size if part.exists() else 0
        idle = 0 if now > have else idle + 1
        if 0 < idle < TRIES:
            time.sleep(PAUSE * 2 ** (idle - 1))
    if _sum(part) != model.sha256:
        part.unlink()
        raise NotFetched(f"{model.name}: its sha256 is not the pinned one, so it was thrown away")
    os.replace(part, path)


def fetch(folder: Path, say=lambda model, have: None, models=MODELS) -> list[Model]:
    """Every model that is not there yet, into FOLDER. The ones fetched, or NotFetched."""
    want = missing(folder, models)
    for model in want:
        fetch_one(folder, model, say)
    return want
