"""ears.lightspeech, the small speech server, over real HTTP on a free port with stand-in engines."""
import http.client
import importlib
import inspect
import json
import socket
import struct
import threading
import time

import numpy
import pytest

from ears import lightspeech as ls
from ears import serve

SPEECH, HEAR = "/v1/audio/speech", "/v1/audio/transcriptions"
PCM = json.dumps({"input": "One. Second.", "response_format": "pcm"}).encode()


@pytest.fixture(autouse=True)
def own_folders(tmp_path, monkeypatch):
    for name in ("HOME", "TMPDIR"):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(name, str(tmp_path / name))


class Engines:
    def __init__(self):
        self.heard, self.said = [], []
        self.on_hear = lambda: None
        self.on_speak = lambda text: None

    def hear(self, samples, rate):
        self.heard.append((samples, rate))
        self.on_hear()
        return "secret words"

    def speak(self, text, voice, speed):
        self.said.append((text, voice, speed))
        self.on_speak(text)
        return numpy.full(len(text) * 10, 0.5, numpy.float32)


@pytest.fixture
def engines():
    return Engines()


@pytest.fixture
def port(engines):
    server = ls.make_server(engines.hear, engines.speak, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join(5)


# --- helpers ------------------------------------------------------------------------------

def request(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        c.close()


def speech(port, **ask):
    return request(port, "POST", SPEECH, json.dumps(ask), {"Content-Type": "application/json"})


def form(file=None, **fields):
    out = b""
    for name, value in fields.items():
        out += f'--XX\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    if file is not None:
        out += (b'--XX\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
                b"Content-Type: audio/wav\r\n\r\n" + file + b"\r\n")
    return out + b"--XX--\r\n"


def hear(port, file=None, **fields):
    return request(port, "POST", HEAR, form(file, **fields),
                   {"Content-Type": "multipart/form-data; boundary=XX"})


def make_wav(body, *, tag=1, channels=1, rate=16000, bits=16, size=None, extensible=False):
    block = channels * bits // 8
    fmt = struct.pack("<HHIIHH", 0xFFFE if extensible else tag, channels, rate, rate * block, block, bits)
    if extensible:
        fmt += struct.pack("<HHIH14x", 22, bits, 0, tag)
    size = len(body) if size is None else size
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", size) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


def i24(*values):
    return b"".join(int(v).to_bytes(3, "little", signed=True) for v in values)


def message(body):
    answer = json.loads(body)
    assert list(answer) == ["error"] and list(answer["error"]) == ["message"]
    return answer["error"]["message"]


def raw(port, data):
    """Send bytes, read until the server closes."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(data)
        out = b""
        while True:
            got = s.recv(65536)
            if not got:
                return out
            out += got


def post_head(path, *headers, version="1.1"):
    lines = [f"POST {path} HTTP/{version}", "Host: localhost", *headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def logged(capsys, lines=1):
    """stderr once it holds that many log lines (a line is written after its answer)."""
    err, end = "", time.monotonic() + 10
    while err.count("\n") < lines and time.monotonic() < end:
        err += capsys.readouterr().err
        time.sleep(0.01)
    return err


def together(*calls):
    out = [None] * len(calls)

    def run(i):
        out[i] = calls[i]()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    return out


# --- names, sound and text ----------------------------------------------------------------

def test_the_names():
    assert ls.HEAR_MODEL == "mlx-community/parakeet-tdt-0.6b-v3"
    assert ls.SPEAK_MODEL == "mlx-community/Kokoro-82M-bf16"
    assert (ls.WELCOME, ls.PORT, ls.MAX_BODY, ls.MAX_TEXT, ls.RATE) == (
        "Session Kit speech", 8890, 25 * 1024 * 1024, 5000, 24000)
    args = inspect.signature(ls.make_server).parameters
    assert (args["host"].default, args["port"].default) == ("127.0.0.1", 8890)
    assert ls.silent_wav is serve.silent_wav


@pytest.mark.parametrize("bits,tag,body", [
    (16, 1, struct.pack("<3h", -32768, 0, 16384)),
    (24, 1, i24(-2 ** 23, 0, 2 ** 22)),
    (32, 1, struct.pack("<3i", -2 ** 31, 0, 2 ** 30)),
    (32, 3, struct.pack("<3f", -1.0, 0.0, 0.5)),
])
@pytest.mark.parametrize("extensible", [False, True])
def test_read_wav_widths(bits, tag, body, extensible):
    samples, rate = ls.read_wav(make_wav(body, bits=bits, tag=tag, extensible=extensible))
    assert samples.dtype == numpy.float32 and rate == 16000
    assert samples.tolist() == [-1.0, 0.0, 0.5]


def test_read_wav_averages_two_channels_and_keeps_float_in_range():
    samples, _ = ls.read_wav(make_wav(i24(2 ** 22, 0, -2 ** 22, -2 ** 22), bits=24, channels=2))
    assert samples.tolist() == [0.25, -0.5]
    samples, _ = ls.read_wav(make_wav(struct.pack("<2f", 3.0, -3.0), bits=32, tag=3))
    assert samples.tolist() == [1.0, -1.0]


@pytest.mark.parametrize("size", [0, 0xFFFFFFFF])
def test_read_wav_reads_a_stream_to_the_end(size):
    samples, _ = ls.read_wav(make_wav(struct.pack("<2h", 16384, -16384), size=size))
    assert samples.tolist() == [0.5, -0.5]


@pytest.mark.parametrize("data", [
    b"", b"ID3 an mp3", b"RIFF\0\0\0\0WAVE", make_wav(b"\0" * 8, bits=8), make_wav(b"\0" * 8, bits=64, tag=3),
    make_wav(b"\0" * 12, channels=3), make_wav(b"\0" * 4, tag=6), make_wav(b"\0" * 4, rate=0),
])
def test_read_wav_refuses_the_rest_in_one_sentence(data):
    with pytest.raises(ValueError) as e:
        ls.read_wav(data)
    said = str(e.value)
    assert said.endswith(".") and "\n" not in said and ". " not in said


def test_wav_is_s16_mono_and_clips():
    data = ls.wav(numpy.array([2.0, -2.0, 0.5, 0.0]), 8000)
    assert struct.unpack("<HHIIHH", data[20:36]) == (1, 1, 8000, 16000, 2, 16)
    assert struct.unpack("<I", data[40:44]) == (8,)
    assert struct.unpack("<4h", data[44:]) == (32767, -32767, 16384, 0)


@pytest.mark.parametrize("text,pieces", [
    ("One. Two! Three? Four", ["One.", "Two!", "Three?", "Four"]),
    ("a line\nanother\r\n\n  \nlast", ["a line", "another", "last"]),
    ("Pi is 3.14 today.", ["Pi is 3.14 today."]),
    ("Ask Dr. Smith now. Go.", ["Ask Dr. Smith now.", "Go."]),
    ("Take e.g. this one. (E.g. that.)", ["Take e.g. this one.", "(E.g. that.)"]),
    ('He said "Stop." Then... nothing?!', ['He said "Stop."', "Then...", "nothing?!"]),
    ("  \n ", []),
])
def test_sentences(text, pieces):
    assert ls.sentences(text) == pieces
    assert "".join("".join(pieces).split()) == "".join(text.split())


@pytest.mark.parametrize("text,lengths", [
    ("word " * 60, [299]),                                        # just short enough: whole
    ("a" * 300, [300]),
    ("a" * 301, [300, 1]),                                        # no space at all: in the word
    ("word " * 130, [299, 299, 49]),
    ("word " * 40 + "end, " + "word " * 40, [204, 199]),          # at the comma, not later
    ("one, " + "word " * 80, [299, 104]),                         # a comma too early: the space
    ("word " * 35 + "a, " + "word " * 10 + "b, " + "word " * 40, [230, 199]),   # the last of two commas
    ("word " * 59 + "word, then", [300, 4]),                      # the comma is the last letter let in
    ("word " * 70 + "stop. Go.", [299, 55, 3]),
])
def test_a_sentence_without_end_is_cut(text, lengths):
    pieces = ls.sentences(text)
    assert [len(p) for p in pieces] == lengths
    assert "".join("".join(pieces).split()) == "".join(text.split())
    if " " in text:
        assert " ".join(pieces).split() == text.split()           # no word is cut in two


@pytest.mark.needs_localhost
def test_binds_only_when_made_and_only_with_both_engines(monkeypatch, engines):
    bound = []
    real = socket.socket.bind
    monkeypatch.setattr(socket.socket, "bind", lambda self, a: (bound.append(a), real(self, a))[1])
    importlib.reload(ls)
    for pair in ((None, engines.speak), (engines.hear, None)):
        with pytest.raises(TypeError):
            ls.make_server(*pair, port=0)
    assert bound == []
    server = ls.make_server(engines.hear, engines.speak, port=0)
    server.server_close()
    assert server.allow_reuse_port is False
    assert bound == [("127.0.0.1", 0)]


# --- the GETs and the doors ---------------------------------------------------------------

@pytest.mark.needs_localhost
def test_gets(port):
    assert json.loads(request(port, "GET", "/")[2]) == {"message": ls.WELCOME}
    assert json.loads(request(port, "GET", "/health")[2]) == {"status": "ok"}
    assert json.loads(request(port, "GET", "/v1/models?x=1")[2]) == {"object": "list", "data": [
        {"id": ls.HEAR_MODEL, "object": "model"}, {"id": ls.SPEAK_MODEL, "object": "model"}]}


@pytest.mark.needs_localhost
@pytest.mark.parametrize("method,path,status", [
    ("GET", "/nope", 404), ("GET", SPEECH, 404), ("POST", "/health", 404), ("POST", SPEECH + "x", 404),
    ("PUT", "/", 404), ("OPTIONS", SPEECH, 404), ("BREW", "/", 501),
])
def test_elsewhere_is_refused_in_json(port, method, path, status):
    got, _, body = request(port, method, path, b"{}" if method == "POST" else None)
    assert got == status and message(body)


@pytest.mark.needs_localhost
@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:1", "localhost", "LocalHost:8890", "::1", "[::1]:8890"])
def test_loopback_hosts_are_let_in(port, host):
    assert request(port, "GET", "/health", headers={"Host": host})[0] == 200


@pytest.mark.needs_localhost
@pytest.mark.parametrize("headers", [
    {"Host": "example.com"}, {"Host": "127.0.0.1.example.com"}, {"Host": "localhost@example.com"},
    {"Host": "192.168.1.2:8890"}, {"Origin": "http://localhost:8890"}, {"Origin": "null"}, {"Origin": ""},
])
def test_other_hosts_and_web_pages_are_403(port, engines, headers):
    for method, path in (("GET", "/health"), ("POST", SPEECH), ("OPTIONS", SPEECH)):
        body = json.dumps({"input": "Hi."}) if method == "POST" else None
        got, _, answer = request(port, method, path, body, headers)
        assert got == 403 and message(answer)
    assert engines.said == []


@pytest.mark.needs_localhost
def test_no_host_is_403(port):
    assert raw(port, b"GET /health HTTP/1.0\r\n\r\n").split()[1] == b"403"


@pytest.mark.needs_localhost
@pytest.mark.parametrize("path", [HEAR, SPEECH])
def test_too_big_is_413_before_the_body(port, path):
    answer = raw_head_only(port, post_head(path, f"Content-Length: {ls.MAX_BODY + 1}"))
    assert answer[0] == 413 and message(answer[1])


def raw_head_only(port, head):
    """Send headers and no body; the answer must come all the same."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(head)
        r = http.client.HTTPResponse(s)
        r.begin()
        return r.status, r.read()


@pytest.mark.needs_localhost
def test_expect_100_is_refused_without_asking_for_the_body(port):
    head = post_head(SPEECH, f"Content-Length: {ls.MAX_BODY + 1}", "Expect: 100-continue")
    assert raw_head_only(port, head)[0] == 413
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(head)
        assert s.recv(100).startswith(b"HTTP/1.1 413")


@pytest.mark.needs_localhost
def test_a_body_of_just_the_limit_is_read(port):
    got, _, body = request(port, "POST", SPEECH, b" " * ls.MAX_BODY)
    assert got == 400 and "JSON" in message(body)


@pytest.mark.needs_localhost
@pytest.mark.parametrize("headers", [(), ("Transfer-Encoding: chunked",)])
def test_no_length_is_411(port, headers):
    status, body = raw_head_only(port, post_head(SPEECH, *headers))
    assert status == 411 and message(body)


# --- hearing ------------------------------------------------------------------------------

@pytest.mark.needs_localhost
def test_hears_a_24_bit_stereo_wav(port, engines):
    pairs = [2 ** 22, 0, -2 ** 22, -2 ** 22] * 4000
    got, _, body = hear(port, make_wav(i24(*pairs), bits=24, channels=2, rate=44100))
    assert got == 200 and json.loads(body) == {"text": "secret words"}
    samples, rate = engines.heard[0]
    assert rate == 44100 and samples.dtype == numpy.float32
    assert samples.tolist() == [0.25, -0.5] * 4000


@pytest.mark.needs_localhost
def test_hearing_formats(port):
    sound = make_wav(b"\x01\x00" * 8000)
    assert json.loads(hear(port, sound, model=ls.HEAR_MODEL, response_format="json")[2]) == {"text": "secret words"}
    got, headers, body = hear(port, sound, response_format="text")
    assert headers["Content-Type"].startswith("text/plain") and body == b"secret words\n"
    assert json.loads(hear(port, sound, response_format="verbose_json")[2]) == {
        "text": "secret words", "duration": 0.5}


@pytest.mark.needs_localhost
@pytest.mark.parametrize("sound", [make_wav(b""), b"RIFF\x04\0\0\0WAVE"])
def test_a_wav_without_samples_is_not_heard(port, engines, sound):
    got, _, body = hear(port, sound)
    assert got == 200 and json.loads(body) == {"text": ""}
    assert engines.heard == []


@pytest.mark.needs_localhost
def test_a_stream_of_length_0_with_samples_is_heard(port, engines):
    assert json.loads(hear(port, make_wav(b"\x01\x00" * 4, size=0))[2]) == {"text": "secret words"}


@pytest.mark.needs_localhost
@pytest.mark.parametrize("file,fields,says", [
    (None, {}, "no file"),
    (b"ID3 an mp3", {}, "not a wav"),
    (make_wav(b"\0\0", bits=8), {}, "16, 24 or 32"),
    (make_wav(b"\0\0"), {"response_format": "srt"}, "response_format"),
])
def test_hearing_400s(port, engines, file, fields, says):
    got, _, body = hear(port, file, **fields)
    assert got == 400 and says in message(body)
    assert engines.heard == []


@pytest.mark.needs_localhost
def test_a_body_that_is_no_form_has_no_file(port):
    got, _, body = request(port, "POST", HEAR, b"hello", {"Content-Type": "text/plain"})
    assert got == 400 and "no file" in message(body)


@pytest.mark.needs_localhost
def test_another_model_is_404_and_ours_is_named(port, engines):
    got, _, body = hear(port, make_wav(b"\0\0"), model="whisper-1")
    assert got == 404 and ls.HEAR_MODEL in message(body)
    got, _, body = speech(port, input="Hi.", model="tts-1")
    assert got == 404 and ls.SPEAK_MODEL in message(body)
    assert engines.heard == [] and engines.said == []
    assert speech(port, input="Hi.", model=ls.SPEAK_MODEL)[0] == 200


# --- speaking -----------------------------------------------------------------------------

@pytest.mark.needs_localhost
def test_a_copied_voice_is_told_so_whatever_model_it_names(port, engines):
    """The bot sends a clone with the clone's own model: the reason is the copy, not the name."""
    got, _, body = speech(port, input="Hi.", model="mlx-community/a-clone-model", voice="someone",
                          ref_audio="/x/default.wav", ref_text="Hello.")
    assert got == 400 and message(body) == ls.NO_COPY
    assert engines.said == []


@pytest.mark.needs_localhost
def test_wav_by_default(port, engines):
    got, headers, body = speech(port, input="Ask Dr. Smith. Now.")
    assert got == 200 and headers["Content-Type"] == "audio/wav"
    assert int(headers["Content-Length"]) == len(body) and "Transfer-Encoding" not in headers
    assert engines.said == [("Ask Dr. Smith.", "af_sky", 1.0), ("Now.", "af_sky", 1.0)]
    samples, rate = ls.read_wav(body)
    assert rate == ls.RATE and len(samples) == 180


@pytest.mark.needs_localhost
@pytest.mark.parametrize("speed", [0.5, 2, 2.0])
def test_voice_and_speed_reach_the_engine(port, engines, speed):
    assert speech(port, input="Hi.", voice="bm_george2", speed=speed, ref_audio="")[0] == 200
    assert engines.said == [("Hi.", "bm_george2", float(speed))]


@pytest.mark.needs_localhost
@pytest.mark.parametrize("ask,says", [
    ({}, "no input"), ({"input": ""}, "no input"), ({"input": " \n"}, "no input"), ({"input": 5}, "no input"),
    ({"input": "a" * 5001}, "5000"),
    ({"input": "Hi.", "ref_audio": "me.wav"}, "cannot copy a voice"),
    ({"input": "Hi.", "voice": "alloy"}, "cannot copy a voice"),
    ({"input": "Hi.", "voice": "xf_sky"}, "cannot copy a voice"),
    ({"input": "Hi.", "voice": "af_sky\n"}, "cannot copy a voice"),
    ({"input": "Hi.", "voice": "af_../x"}, "cannot copy a voice"),
    ({"input": "Hi.", "speed": 0.49}, "speed"), ({"input": "Hi.", "speed": 2.01}, "speed"),
    ({"input": "Hi.", "speed": "1"}, "speed"), ({"input": "Hi.", "speed": True}, "speed"),
    ({"input": "Hi.", "response_format": "mp3"}, "wav or pcm"),
])
def test_speaking_400s(port, engines, ask, says):
    got, _, body = speech(port, **ask)
    assert got == 400 and says in message(body)
    assert engines.said == []


@pytest.mark.needs_localhost
def test_the_longest_text_is_spoken(port):
    assert speech(port, input="a" * ls.MAX_TEXT)[0] == 200


@pytest.mark.needs_localhost
@pytest.mark.parametrize("body", [b"", b"{", b"[1]", b'"Hi."', b"\xff\xfe\xfd", b"[" * 100_000])
def test_no_json_is_400(port, body):
    got, _, answer = request(port, "POST", SPEECH, body)
    assert got == 400 and "JSON" in message(answer)


@pytest.mark.needs_localhost
def test_pcm_is_one_chunk_a_sentence(port):
    answer = raw(port, post_head(SPEECH, f"Content-Length: {len(PCM)}") + PCM)
    head, body = answer.split(b"\r\n\r\n", 1)
    assert b"Transfer-Encoding: chunked" in head and b"Content-Length" not in head
    one = ls.wav(numpy.full(40, 0.5), ls.RATE)[44:]
    two = ls.wav(numpy.full(70, 0.5), ls.RATE)[44:]
    assert body == b"50\r\n" + one + b"\r\n8c\r\n" + two + b"\r\n0\r\n\r\n"


@pytest.mark.needs_localhost
def test_pcm_to_an_old_caller_is_not_chunked(port):
    head, body = raw(port, post_head(SPEECH, f"Content-Length: {len(PCM)}", version="1.0") + PCM).split(
        b"\r\n\r\n", 1)
    assert b"chunked" not in head and len(body) == 220


@pytest.mark.needs_localhost
def test_pcm_first_chunk_comes_before_the_second_is_made(port, engines):
    go, made = threading.Event(), []

    def on_speak(text):
        if text == "Second.":
            go.wait(20)
            made.append(text)

    engines.on_speak = on_speak
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request("POST", SPEECH, PCM)
        r = c.getresponse()
        assert len(r.read(80)) == 80 and made == []
        go.set()
        assert len(r.read()) == 140 and made == ["Second."]
    finally:
        go.set()
        c.close()


# --- the locks ----------------------------------------------------------------------------

class Gauge:
    def __init__(self):
        self.now = self.most = 0
        self.lock = threading.Lock()

    def __call__(self, *a):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.2)
        with self.lock:
            self.now -= 1


@pytest.mark.needs_localhost
def test_two_hears_never_overlap(port, engines):
    engines.on_hear = gauge = Gauge()
    got = together(*[lambda: hear(port, make_wav(b"\x01\x00"))] * 3)
    assert [g[0] for g in got] == [200] * 3 and gauge.most == 1


@pytest.mark.needs_localhost
def test_two_speaks_never_overlap(port, engines):
    engines.on_speak = gauge = Gauge()
    got = together(*[lambda: speech(port, input="One. Two.")] * 2,
                   lambda: speech(port, input="One. Two.", response_format="pcm"))
    assert [g[0] for g in got] == [200] * 3 and gauge.most == 1


@pytest.mark.needs_localhost
def test_a_hear_and_a_speak_run_beside_each_other(port, engines):
    both = threading.Barrier(2, timeout=5)
    engines.on_hear = both.wait
    engines.on_speak = lambda text: both.wait()
    got = together(lambda: hear(port, make_wav(b"\x01\x00")), lambda: speech(port, input="Hi."))
    assert [g[0] for g in got] == [200, 200]


# --- failures and the log -----------------------------------------------------------------

def boom(*a):
    raise KeyError("secret words")


@pytest.mark.needs_localhost
def test_an_engine_that_raises_is_500_and_the_server_lives(port, engines, capsys):
    engines.on_hear = engines.on_speak = boom
    for call in (lambda: hear(port, make_wav(b"\x01\x00")), lambda: speech(port, input="Hi."),
                 lambda: speech(port, input="Hi.", response_format="pcm")):
        got, _, body = call()
        assert got == 500 and "KeyError" in message(body) and b"secret" not in body
    engines.on_hear, engines.on_speak = (lambda: None), (lambda text: None)
    assert hear(port, make_wav(b"\x01\x00"))[0] == 200 and speech(port, input="Hi.")[0] == 200
    err = logged(capsys, 5)
    assert "Traceback" not in err and "secret" not in err


@pytest.mark.needs_localhost
def test_a_later_sentence_that_raises_cuts_the_stream_short(port, engines, capsys):
    engines.on_speak = lambda text: boom() if text == "Second." else None
    with pytest.raises(http.client.IncompleteRead):
        request(port, "POST", SPEECH, PCM)
    assert f"{SPEECH} 500 " in logged(capsys)
    assert request(port, "GET", "/health")[0] == 200


@pytest.mark.needs_localhost
@pytest.mark.parametrize("fmt", ["wav", "pcm"])
def test_nothing_more_is_spoken_for_a_caller_who_hung_up(port, engines, capsys, fmt):
    made, inside, gone = [], threading.Event(), threading.Event()

    def on_speak(text):
        made.append(text)
        inside.set()
        gone.wait(10)

    engines.on_speak = on_speak
    body = json.dumps({"input": "One. Two. Three. Four.", "response_format": fmt}).encode()
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(post_head(SPEECH, f"Content-Length: {len(body)}") + body)
    assert inside.wait(10)
    s.close()                       # an ordinary goodbye, while the first sentence is being made
    gone.set()
    assert SPEECH in logged(capsys)
    assert made == ["One."]


@pytest.mark.needs_localhost
@pytest.mark.parametrize("fmt", ["wav", "pcm"])
def test_a_caller_who_hangs_up_leaves_no_traceback(port, engines, capsys, fmt):
    inside, gone = threading.Event(), threading.Event()

    def on_speak(text):
        if text != "One.":
            inside.set()
            gone.wait(10)

    engines.on_speak = on_speak
    body = json.dumps({"input": "One. " + "Again. " * 50, "response_format": fmt}).encode()
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(post_head(SPEECH, f"Content-Length: {len(body)}") + body)
    assert inside.wait(10)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))   # close by reset
    s.close()
    time.sleep(0.1)
    gone.set()
    err = logged(capsys)
    assert SPEECH in err and "Traceback" not in err and "Error" not in err
    assert request(port, "GET", "/health")[0] == 200


@pytest.mark.needs_localhost
def test_a_reset_before_the_request_leaves_no_traceback(port, capsys):
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(b"GET /hea")
    time.sleep(0.1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()
    time.sleep(0.2)
    assert request(port, "GET", "/health")[0] == 200
    assert "Traceback" not in logged(capsys)


@pytest.mark.needs_localhost
def test_one_line_a_request_and_no_words(port, capsys):
    hear(port, make_wav(b"\x01\x00" * 16000), prompt="private prompt")
    speech(port, input="private text.", voice="af_private")
    request(port, "GET", "/health?q=private")
    raw(port, b"private words here and more\r\n\r\n")
    lines = logged(capsys, 4).splitlines()
    time.sleep(0.1)
    lines += capsys.readouterr().err.splitlines()
    assert len(lines) == 4
    assert not any(word in line for line in lines for word in ("private", "secret", "words"))
    expect = [f"{HEAR} 200 1.00s", f"{SPEECH} 200 0.01s", "/health 200 0.00s", " 400 0.00s"]
    for want in expect:
        assert any(want in line and line.endswith("ms") for line in lines), (want, lines)
