"""ears.lightengines, lightmodels and lightrun, with stand-ins for the libraries and the net.

The real pair is run by hand in a Linux box: it is 0.8 GB, and no test may fetch it.
"""
import hashlib
import http.client
import io
import os
import re
import socket
import subprocess
import sys
import urllib.error
from pathlib import Path

import numpy
import pytest

from ears import lightengines as le
from ears import lightmodels as lm
from ears import lightrun, services
from ears.lightspeech import RATE, NoVoice

REPO = Path(__file__).resolve().parents[1]
RATES = (8000, 16000, 48000)


# --- hearing --------------------------------------------------------------------------------

class Parakeet:
    """Says how long each piece was, or what it is told to say."""
    def __init__(self, *says):
        self.got, self.says = [], list(says)

    def recognize(self, samples, sample_rate):
        self.got.append((samples, sample_rate))
        return self.says.pop(0) if self.says else f" {len(samples)} "


def test_a_long_recording_is_cut_where_it_is_quiet_and_nothing_is_lost():
    sound = numpy.ones(1000 * 50, numpy.float32)
    sound[1000 * 15:1000 * 15 + 300] = 0        # a pause at 15 s, one at 33 s
    sound[1000 * 33:1000 * 33 + 300] = 0
    pieces = le.windows(sound, 1000)
    assert numpy.array_equal(numpy.concatenate(pieces), sound)
    ends = numpy.cumsum([len(p) for p in pieces]) / 1000
    assert len(pieces) == 3 and 15 <= ends[0] <= 15.3 and 33 <= ends[1] <= 33.3
    assert max(len(p) for p in pieces) <= le.WINDOW * 1000


def test_no_piece_is_longer_than_the_window_however_loud():
    sound = numpy.random.default_rng(1).normal(size=16000 * 130).astype(numpy.float32)
    pieces = le.windows(sound, 16000)
    assert sum(map(len, pieces)) == len(sound) and max(map(len, pieces)) <= le.WINDOW * 16000
    assert min(map(len, pieces[:-1])) >= (le.WINDOW - le.SEEK) * 16000
    assert len(le.windows(sound[:16000 * 20], 16000)) == 1


def test_the_pieces_words_are_one_text_without_the_models_own_sign():
    model = Parakeet(" One two.", "", "Three<unk> four. ")
    sound = numpy.ones(16000 * 40, numpy.float32)
    assert le.hearing(model, RATES)(sound, 16000) == "One two. Three four."


def test_a_scrap_of_sound_is_not_asked_about():
    model = Parakeet()
    hear = le.hearing(model, RATES)
    assert hear(numpy.ones(240, numpy.float32), 24000) == "" and hear(numpy.ones(1, numpy.float32), 8000) == ""
    assert model.got == []
    assert hear(numpy.ones(1600, numpy.float32), 16000) == "1600"


def test_a_rate_the_library_does_not_take_is_made_16000():
    model = Parakeet()
    hear = le.hearing(model, RATES)
    hear(numpy.linspace(-1, 1, 12345, dtype=numpy.float32), 12345)
    samples, rate = model.got[0]
    assert rate == 16000 and samples.dtype == numpy.float32
    assert abs(len(samples) - 16000) <= 1 and samples[0] == -1 and samples[-1] == 1
    hear(numpy.ones(48000, numpy.float32), 48000)
    assert model.got[1][1] == 48000 and len(model.got[1][0]) == 48000


# --- speaking -------------------------------------------------------------------------------

class Kokoro:
    rate = RATE

    def __init__(self):
        self.said = []

    def get_voices(self):
        return ["af_sky", "bf_emma", "ef_dora", "ff_siwis", "hf_alpha", "if_sara", "pf_dora", "jf_alpha", "zf_xiaobei"]

    def create(self, text, voice, speed, lang):
        self.said.append((text, voice, speed, lang))
        return numpy.full(100, 0.5, numpy.float32), self.rate


@pytest.mark.parametrize("voice,lang", [
    ("af_sky", "en-us"), ("bf_emma", "en-gb"), ("ef_dora", "es"), ("ff_siwis", "fr-fr"),
    ("hf_alpha", "hi"), ("if_sara", "it"), ("pf_dora", "pt-br"),
])
def test_the_voices_letter_is_its_language_and_a_pause_ends_it(voice, lang):
    kokoro = Kokoro()
    samples = le.speaking(kokoro)("Hi.", voice, 1.5)
    assert kokoro.said == [("Hi.", voice, 1.5, lang)]
    assert samples[:100].tolist() == [0.5] * 100 and not samples[100:].any()
    assert len(samples) == 100 + le.PAUSE * RATE and samples.dtype == numpy.float32


@pytest.mark.parametrize("voice,says", [("jf_alpha", "Japanese"), ("zf_xiaobei", "Chinese"), ("af_nobody", "af_nobody")])
def test_a_voice_it_cannot_speak_in_is_said_in_words(voice, says):
    kokoro = Kokoro()
    with pytest.raises(NoVoice, match=says):
        le.speaking(kokoro)("Hi.", voice, 1.0)
    assert kokoro.said == []


@pytest.mark.parametrize("text", ["...", "\U0001F600", "?!"])
def test_a_text_without_a_word_is_silence_and_no_fault(text):
    kokoro = Kokoro()
    assert len(le.speaking(kokoro)(text, "af_sky", 1.0)) == 0 and kokoro.said == []


def test_another_rate_is_a_fault_and_never_the_wrong_pitch():
    kokoro = Kokoro()
    kokoro.rate = 22050
    with pytest.raises(RuntimeError, match="22050"):
        le.speaking(kokoro)("Hi.", "af_sky", 1.0)


@pytest.mark.needs_localhost
def test_the_server_tells_a_caller_which_voice_there_is():
    import json
    import threading
    import urllib.request

    from ears import lightspeech as ls
    server = ls.make_server(le.hearing(Parakeet(), RATES), le.speaking(Kokoro()), port=0)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        for fmt in ("wav", "pcm"):
            ask = json.dumps({"input": "Hi.", "voice": "af_nobody", "response_format": fmt}).encode()
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/v1/audio/speech", ask, 10)
            assert e.value.code == 400 and "af_nobody" in json.load(e.value)["error"]["message"]
    finally:
        server.shutdown()
        server.server_close()


# --- the models -----------------------------------------------------------------------------

DATA = bytes(range(256)) * 40
ONE = lm.Model("sub/one.bin", "https://example.org/one.bin", len(DATA), hashlib.sha256(DATA).hexdigest())


class Net:
    """urlopen over DATA. Each step: how many bytes come before the line breaks, or an error."""
    def __init__(self, *steps, ranges=True, data=DATA):
        self.steps, self.ranges, self.data, self.asked = list(steps), ranges, data, []

    def __call__(self, request, timeout):
        assert timeout == lm.PATIENCE
        start = int(re.fullmatch(r"bytes=(\d+)-", request.get_header("Range"))[1])
        self.asked.append(start)
        step = self.steps.pop(0) if self.steps else None
        if isinstance(step, Exception):
            raise step
        rest = self.data[start if self.ranges else 0:]
        answer = io.BytesIO(rest if step is None else rest[:step])
        answer.status = 206 if self.ranges else 200
        return answer


@pytest.fixture
def net(monkeypatch):
    naps = []
    monkeypatch.setattr(lm.time, "sleep", naps.append)

    def use(*steps, **how):
        naps.clear()
        monkeypatch.setattr(lm.urllib.request, "urlopen", it := Net(*steps, **how))
        it.naps = naps
        return it
    return use


def test_the_pins_are_whole():
    assert len({m.name for m in lm.MODELS}) == len(lm.MODELS) == 6
    for m in lm.MODELS:
        assert re.fullmatch(r"[0-9a-f]{64}", m.sha256) and m.size > 0 and m.url.startswith("https://")
        assert m.url.endswith("/" + m.name.split("/")[-1])
        assert "huggingface" not in m.url or re.search(r"/resolve/[0-9a-f]{40}/", m.url)
    assert lm.TOTAL == sum(m.size for m in lm.MODELS)


def test_a_file_comes_once_and_is_not_asked_for_again(tmp_path, net):
    n = net()
    assert lm.fetch(tmp_path, models=[ONE]) == [ONE] and (tmp_path / ONE.name).read_bytes() == DATA
    assert lm.fetch(tmp_path, models=[ONE]) == [] and n.asked == [0]
    assert os.listdir(tmp_path / "sub") == ["one.bin"]


def test_a_cut_goes_on_from_where_it_was(tmp_path, net):
    n = net(1000, 2000)
    lm.fetch_one(tmp_path, ONE)
    assert n.asked == [0, 1000, 3000] and (tmp_path / ONE.name).read_bytes() == DATA


def test_what_came_stays_for_the_next_time(tmp_path, net):
    net(1000, *[urllib.error.URLError("no network")] * lm.TRIES)
    with pytest.raises(lm.NotFetched, match=f"no network, 1000 of {len(DATA)} bytes"):
        lm.fetch_one(tmp_path, ONE)
    assert not lm.there(tmp_path, ONE)
    n = net()
    lm.fetch_one(tmp_path, ONE)
    assert n.asked == [1000] and lm.there(tmp_path, ONE)


def test_a_server_without_ranges_begins_again(tmp_path, net):
    net(1000, None, ranges=False)
    lm.fetch_one(tmp_path, ONE)
    assert (tmp_path / ONE.name).read_bytes() == DATA


@pytest.mark.parametrize("data", [DATA[:-1] + b"x", DATA + b"x"])
def test_other_bytes_never_get_the_name(tmp_path, net, data):
    net(data=data)
    with pytest.raises(lm.NotFetched):
        lm.fetch_one(tmp_path, ONE)
    assert not (tmp_path / ONE.name).exists()


def test_a_server_that_sends_too_much_is_stopped_before_it_is_written(tmp_path, net):
    net(data=DATA * 3)
    with pytest.raises(lm.NotFetched, match="more came"):
        lm.fetch_one(tmp_path, ONE)
    assert (tmp_path / (ONE.name + ".part")).stat().st_size <= ONE.size


def test_wrong_bytes_are_thrown_away_so_the_next_time_can_be_right(tmp_path, net):
    net(data=DATA[:-1] + b"x")
    with pytest.raises(lm.NotFetched, match="sha256"):
        lm.fetch_one(tmp_path, ONE)
    net()
    lm.fetch_one(tmp_path, ONE)
    assert lm.there(tmp_path, ONE)


def test_a_file_that_was_changed_is_fetched_again(tmp_path, net):
    (tmp_path / "sub").mkdir()
    (tmp_path / ONE.name).write_bytes(DATA[:-1] + b"x")
    assert lm.missing(tmp_path, [ONE]) == [ONE]
    net()
    assert lm.fetch(tmp_path, models=[ONE]) == [ONE] and lm.missing(tmp_path, [ONE]) == []


def test_a_busy_server_is_given_time_and_a_cut_is_not(tmp_path, net):
    """Four askings in no time at all would end 780 MB for a second of Wi-Fi."""
    busy = [urllib.error.HTTPError(ONE.url, 503, "Busy", {}, None) for _ in range(3)]
    n = net(1000, *busy, 2000, busy[0])
    lm.fetch_one(tmp_path, ONE)
    assert n.asked == [0, 1000, 1000, 1000, 1000, 3000, 3000] and n.naps == [1, 2, 4, 1]
    n = net(*[urllib.error.URLError("no network")] * lm.TRIES)
    with pytest.raises(lm.NotFetched):
        lm.fetch_one(tmp_path / "other", ONE)
    assert n.naps == [1, 2, 4]          # none after the last: nobody asks again


def test_an_answer_that_is_no_http_is_a_sentence_too(tmp_path, net):
    net(*[http.client.BadStatusLine("<html>")] * lm.TRIES)
    with pytest.raises(lm.NotFetched, match=r"no HTTP \(BadStatusLine\), 0 of"):
        lm.fetch_one(tmp_path, ONE)


def test_a_refusal_names_its_number(tmp_path, net):
    net(*[urllib.error.HTTPError(ONE.url, 404, "Not Found", {}, None) for _ in range(lm.TRIES)])
    with pytest.raises(lm.NotFetched, match="answered 404"):
        lm.fetch_one(tmp_path, ONE)


# --- the runner and what ships ----------------------------------------------------------------

@pytest.mark.needs_localhost
def test_run_by_its_path_it_finds_the_package_and_nothing_beside_it(tmp_path):
    """-I and a bare python, as the unit runs it. A module beside `ears` must not be found."""
    kit = tmp_path / "site"
    kit.mkdir()
    (kit / "ears").symlink_to(REPO / "src" / "ears")
    (kit / "onnxruntime.py").write_text("raise SystemExit('the wrong onnxruntime')")
    (kit / "onnx_asr.py").write_text("raise SystemExit('the wrong onnx_asr')")
    r = subprocess.run([sys.executable, "-I", str(kit / "ears" / "lightrun.py"), "--models", str(tmp_path), "--port", "0"],
                       capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert r.returncode == 1 and "not started: " in r.stderr
    assert "wrong" not in r.stderr and "Traceback" not in r.stderr


@pytest.mark.needs_localhost
def test_a_pair_that_does_not_load_never_opens_the_port(monkeypatch, capsys):
    from ears import lightspeech
    monkeypatch.setattr(le, "load", lambda models: (_ for _ in ()).throw(FileNotFoundError("encoder")))
    monkeypatch.setattr(lightspeech, "make_server", lambda *a, **k: pytest.fail("the port was opened"))
    assert lightrun.main(["--models", "x", "--port", "0"]) == 1
    assert "not started: FileNotFoundError: encoder" in capsys.readouterr().err


@pytest.mark.needs_localhost
def test_a_taken_port_is_seen_before_the_pair_is_loaded(monkeypatch, capsys):
    """The unit starts it again every 5 s for as long as another program has the port."""
    monkeypatch.setattr(le, "load", lambda models: pytest.fail("the models were loaded"))
    with socket.create_server(("127.0.0.1", 0)) as another:
        assert lightrun.main(["--models", "x", "--port", str(another.getsockname()[1])]) == 1
    assert "not started: OSError: " in capsys.readouterr().err


@pytest.mark.needs_localhost
def test_the_look_at_the_port_leaves_it_free():
    from ears import lightspeech
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    lightspeech.look_at(port)
    server = lightspeech.make_server(lambda *a: "", lambda *a: [], port=port)
    server.server_close()


def test_the_lock_ships_and_pins_every_package_by_its_sums():
    lock = services._speech_file("requirements-linux.lock").read_text()
    assert (REPO / "src" / "ears" / "_speech" / "requirements-linux.lock").read_text() == lock
    pins = re.split(r"\n(?=[a-z0-9])", "\n".join(l for l in lock.splitlines() if not l.startswith("#")))
    names = {re.match(r"([a-z0-9-]+)==\S+ \\", p)[1] for p in pins if p.strip()}
    assert {"onnx-asr", "kokoro-onnx", "onnxruntime", "numpy"} <= names and len(names) == len(pins)
    assert all("--hash=sha256:" in p for p in pins)
    asked = (REPO / "speech" / "requirements-linux.in").read_text()
    for line in (l for l in asked.splitlines() if l and not l.startswith("#")):
        assert re.sub(r"\[.*?\]", "", line) + " \\" in lock
