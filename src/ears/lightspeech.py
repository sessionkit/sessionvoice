"""A small speech server: the Mac's two calls, over two engines the caller hands in.

POST /v1/audio/transcriptions and POST /v1/audio/speech on 127.0.0.1:8890, so the bot, the mouth
and the installer need no setting of their own on Linux. Stdlib and numpy only; the real engines
live elsewhere. make_server(hear, speak) binds, so make it once both engines are there.

No web page may use it (no Origin, loopback Host only), and neither a text nor the words heard
are ever logged: one line a request with the path, status, seconds of sound and milliseconds.
"""
import email.parser, email.policy, json, re, select, socket, struct, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy

from .serve import silent_wav

HEAR_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
SPEAK_MODEL = "mlx-community/Kokoro-82M-bf16"
WELCOME = "Session Kit speech"
PORT = 8890
MAX_BODY = 25 * 1024 * 1024
MAX_TEXT = 5000
LONGEST = 300   # letters spoken in one go, about 20 s: a caller waits that long for his turn
RATE = 24000

VOICE = re.compile(r"[abefhijpz][fm]_[a-z0-9]+")
NO_COPY = "this server speaks in Kokoro's voices alone, and cannot copy a voice"
_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?|::1", re.IGNORECASE)
# The end of a sentence: its marks and any closing quote or bracket, before a space or the end.
_END = re.compile(r"""[.!?]+["'”’)\]]*(?=\s|$)""")
# A full stop after one of these does not end a sentence.
_SHORT = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "mt", "vs", "cf", "e.g", "i.e"}


# --- sound and text ----------------------------------------------------------------------

def read_wav(data: bytes) -> tuple[numpy.ndarray, int]:
    """(float32 samples in -1..1, one channel; the rate). ValueError for anything else."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("The file is not a wav.")
    fmt, body, i = None, None, 12
    while i + 8 <= len(data):
        cid, size = data[i:i + 4], int.from_bytes(data[i + 4:i + 8], "little")
        if cid == b"data":
            # A stream's writer does not know the length yet: 0 or all ones, so take the rest.
            stream = size in (0, 0xFFFFFFFF)
            body = data[i + 8:] if stream else data[i + 8:i + 8 + size]
            if fmt is not None or stream:
                break
        elif cid == b"fmt ":
            fmt = data[i + 8:i + 8 + size]
        i += 8 + size + (size & 1)
    if fmt is None or len(fmt) < 16 or body is None:
        raise ValueError("The wav lacks its format or its data.")
    tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", fmt[:16])
    if tag == 0xFFFE and len(fmt) >= 26:   # extensible: the real format leads the sub-format
        tag = int.from_bytes(fmt[24:26], "little")
    if (tag, bits) not in ((1, 16), (1, 24), (1, 32), (3, 32)) or channels not in (1, 2) or rate == 0:
        raise ValueError("The wav must be 16, 24 or 32 bit whole numbers or 32 bit float, in one or two channels.")
    width = bits // 8
    body = body[:len(body) - len(body) % (width * channels)]   # whole frames only
    if tag == 3:
        samples = numpy.nan_to_num(numpy.frombuffer(body, "<f4")).clip(-1.0, 1.0)
    elif bits == 24:
        wide = numpy.zeros((len(body) // 3, 4), numpy.uint8)
        wide[:, 1:] = numpy.frombuffer(body, numpy.uint8).reshape(-1, 3)
        samples = wide.view("<i4").reshape(-1) / 2.0 ** 31
    else:
        samples = numpy.frombuffer(body, f"<i{width}") / 2.0 ** (bits - 1)
    if channels == 2:
        samples = samples.reshape(-1, 2).mean(axis=1)
    return numpy.asarray(samples, numpy.float32), rate


def _pcm(samples) -> bytes:
    """s16le, clipped and never wrapped."""
    flat = numpy.nan_to_num(numpy.asarray(samples, numpy.float32).reshape(-1))
    return numpy.rint(flat.clip(-1.0, 1.0) * 32767).astype("<i2").tobytes()


def _wav_of(pcm: bytes, rate: int) -> bytes:
    return (struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16,
                        1, 1, rate, rate * 2, 2, 16, b"data", len(pcm)) + pcm)


def wav(samples: numpy.ndarray, rate: int) -> bytes:
    """A wav file of the samples: s16le, one channel."""
    return _wav_of(_pcm(samples), rate)


def _cut(piece: str) -> list[str]:
    """The piece in parts of LONGEST letters at most: cut at the last comma, colon or semicolon
    of the second half, else at the last space, else in the word."""
    parts = []
    while len(piece) > LONGEST:
        head = piece[:LONGEST + 1]
        marks = [m.end() for m in re.finditer(r"[,;:](?=\s)", head) if m.end() > LONGEST // 2]
        at = marks[-1] if marks else head.rfind(" ")
        at = at if at > 0 else LONGEST
        parts.append(piece[:at])
        piece = piece[at:].strip()
    return parts + [piece]


def sentences(text: str) -> list[str]:
    """The text cut after . ! ? and at each line's end, and where a sentence is over LONGEST;
    no piece is empty."""
    pieces = []
    for line in text.splitlines():
        start = 0
        for end in _END.finditer(line):
            if end.group() == ".":
                before = line[start:end.start()].split()
                if before and before[-1].lstrip("\"'“‘([").lower() in _SHORT:
                    continue
            pieces.append(line[start:end.end()])
            start = end.end()
        pieces.append(line[start:])
    return [part for p in pieces if p.strip() for part in _cut(p.strip())]


# --- HTTP --------------------------------------------------------------------------------

class NoVoice(ValueError):
    """speak() has no such voice, or not its language. Its words go to the caller, as a 400."""


class _Refused(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _only(model, ours: str):
    if model not in (None, "", ours):
        raise _Refused(404, f"This server has no such model; ask for {ours}.")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # for chunked; every answer still closes its connection
    timeout = 60                    # a caller that stops sending or reading does not stay for ever
    _POSTS = ("/v1/audio/transcriptions", "/v1/audio/speech")

    def setup(self):
        super().setup()
        self._begin()

    def _begin(self):
        self._t0, self._status, self._sound, self._unread = time.monotonic(), 0, 0.0, False

    def log_message(self, *a):
        pass                        # the base class's lines quote the request: ours is _log

    def _log(self):
        path = getattr(self, "path", "?").split("?", 1)[0].encode("unicode_escape").decode()
        sys.stderr.write(f"lightspeech: {path} {self._status} {self._sound:.2f}s "
                         f"{(time.monotonic() - self._t0) * 1000:.0f}ms\n")

    # --- answers ---

    def _head(self, code: int, ctype: str, length: int | None = None, chunked: bool = False):
        self._status = code
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()

    def _send(self, code: int, body, ctype: str = "application/json"):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        self._head(code, ctype, len(body))
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, code: int, message: str):
        self._send(code, {"error": {"message": message}})
        if self._unread:
            self._discard()

    def _discard(self):
        """Throw away what the caller still sends: closing on unread bytes resets the
        connection, and the caller would lose the answer."""
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1)
            end = time.monotonic() + 5
            while time.monotonic() < end and self.rfile.read1(65536):
                pass
        except OSError:
            pass

    def send_error(self, code, message=None, explain=None):
        """The base class's own refusals (a bad request line, an unknown method), as ours."""
        self.close_connection = self._unread = True
        try:
            self._error(int(code), self.responses.get(code, ("Refused",))[0] + ".")
        except OSError:
            pass
        self._log()

    # --- requests ---

    def _gate(self) -> int:
        """Every refusal that needs no body; the body's length for a POST."""
        self._unread = bool(self.headers.get("Transfer-Encoding")) or self.headers.get("Content-Length", "0") != "0"
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or not _HOST.fullmatch(hosts[0].strip()):
            raise _Refused(403, "This server answers only to 127.0.0.1, localhost or ::1.")
        if self.headers.get("Origin") is not None:
            raise _Refused(403, "No web page may talk to this server.")
        if self.command != "POST":
            return 0
        if self.path.split("?", 1)[0] not in self._POSTS:
            raise _Refused(404, "There is nothing here.")
        length = self.headers.get("Content-Length")
        if length is None or self.headers.get("Transfer-Encoding"):
            raise _Refused(411, "Send the body with its Content-Length.")
        if not re.fullmatch(r"[0-9]+", length):
            raise _Refused(400, "The Content-Length is not a number.")
        if int(length) > MAX_BODY:
            raise _Refused(413, f"The body is over {MAX_BODY} bytes.")
        return int(length)

    def handle_expect_100(self):
        try:
            self._gate()
        except _Refused as e:
            self.close_connection = True
            self._error(e.code, e.message)
            self._log()
            return False
        return super().handle_expect_100()

    def _answer(self):
        try:
            try:
                length = self._gate()
                path = self.path.split("?", 1)[0]
                if self.command == "GET":
                    self._get(path)
                elif self.command == "POST":
                    body = self.rfile.read(length)
                    self._unread = False
                    if len(body) < length:
                        raise _Refused(400, "The body is shorter than its Content-Length.")
                    (self._hear if path == self._POSTS[0] else self._speak)(body)
                else:
                    raise _Refused(404, "There is nothing here.")
            except _Refused as e:
                self._error(e.code, e.message)
            except OSError:
                raise
            except Exception as e:
                self._error(500, f"The server failed ({type(e).__name__}).")
        except OSError:                 # the caller hung up, or stalled: nobody left to tell
            self.close_connection = True
        self._log()

    do_GET = do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _answer

    def _get(self, path: str):
        if path == "/":
            return self._send(200, {"message": WELCOME})
        if path == "/health":
            return self._send(200, {"status": "ok"})
        if path == "/v1/models":
            return self._send(200, {"object": "list", "data": [
                {"id": m, "object": "model"} for m in (HEAR_MODEL, SPEAK_MODEL)]})
        raise _Refused(404, "There is nothing here.")

    def _form(self, body: bytes) -> tuple[dict, bytes | None]:
        """The multipart form's fields and its file, read as ears.serve reads them."""
        fields, audio = {}, None
        try:
            msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + body)
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                payload = part.get_payload(decode=True) or b""
                if name == "file":
                    audio = payload
                else:
                    fields[name] = payload.decode("utf-8", "replace").strip()
        except Exception:
            raise _Refused(400, "The form could not be read.") from None
        return fields, audio

    def _hear(self, body: bytes):
        fields, audio = self._form(body)
        _only(fields.get("model"), HEAR_MODEL)
        fmt = fields.get("response_format") or "json"
        if fmt not in ("json", "text", "verbose_json"):
            raise _Refused(400, "The response_format must be json, text or verbose_json.")
        if not audio:
            raise _Refused(400, "There is no file.")
        try:
            samples, rate = read_wav(audio)
        except ValueError as e:
            if not silent_wav(audio):   # a wav with no data chunk at all is silence, not an error
                raise _Refused(400, str(e)) from None
            samples, rate = numpy.zeros(0, numpy.float32), RATE
        self._sound = len(samples) / rate
        text = ""
        if len(samples):
            try:
                with self.server.hearing:
                    text = str(self.server.hear(samples, rate))
            except Exception as e:
                raise _Refused(500, f"The hearing engine failed ({type(e).__name__}).") from None
        if fmt == "text":
            return self._send(200, (text + "\n").encode("utf-8", "replace"), "text/plain; charset=utf-8")
        answer = {"text": text}
        if fmt == "verbose_json":
            answer["duration"] = self._sound
        self._send(200, answer)

    def _gone(self) -> bool:
        """The caller has hung up, as one does who waited too long and asks again: the rest of
        his text would be made for nobody, and the second asking would wait for it."""
        watch = select.poll()
        watch.register(self.connection, select.POLLIN)
        return bool(watch.poll(0)) and not self.connection.recv(1, socket.MSG_PEEK)

    def _say(self, piece: str, voice: str, speed: float) -> bytes:
        with self.server.speaking:   # held for the engine alone, never while a caller reads
            if self._gone():
                raise ConnectionAbortedError("the caller hung up")
            try:
                data = _pcm(self.server.speak(piece, voice, speed))
            except NoVoice as e:
                raise _Refused(400, str(e)) from None
            except Exception as e:
                raise _Refused(500, f"The speaking engine failed ({type(e).__name__}).") from None
        self._sound += len(data) / 2 / RATE
        return data

    def _speak(self, body: bytes):
        try:
            ask = json.loads(body)
        except (ValueError, RecursionError):
            ask = None
        if not isinstance(ask, dict):
            raise _Refused(400, "The body is not a JSON object.")
        if ask.get("ref_audio") not in (None, ""):   # before the model: a copy names a model of its own,
            raise _Refused(400, NO_COPY)              # and "ask for Kokoro" is no answer to it
        _only(ask.get("model"), SPEAK_MODEL)
        text, voice, speed, fmt = (ask.get(k) for k in ("input", "voice", "speed", "response_format"))
        voice = "af_sky" if voice is None else voice
        speed = 1.0 if speed is None else speed
        fmt = "wav" if fmt is None else fmt
        if not isinstance(text, str) or not text.strip():
            raise _Refused(400, "There is no input.")
        if len(text) > MAX_TEXT:
            raise _Refused(400, f"The input is over {MAX_TEXT} characters.")
        if not isinstance(voice, str) or not VOICE.fullmatch(voice):
            raise _Refused(400, NO_COPY)
        if type(speed) not in (int, float) or not 0.5 <= speed <= 2.0:
            raise _Refused(400, "The speed must be a number from 0.5 to 2.0.")
        if fmt not in ("wav", "pcm"):
            raise _Refused(400, "The response_format must be wav or pcm.")
        pieces = sentences(text)
        if fmt == "wav":
            data = b"".join(self._say(p, voice, float(speed)) for p in pieces)
            return self._send(200, _wav_of(data, RATE), "audio/wav")
        # The first sentence is made before the status goes out, so its failure can still be a 500.
        data = self._say(pieces[0], voice, float(speed))
        chunked = self.request_version != "HTTP/1.0"   # to 1.0 the closing ends the body
        self._head(200, "audio/pcm", chunked=chunked)
        for i in range(len(pieces)):
            if i:
                try:
                    data = self._say(pieces[i], voice, float(speed))
                except _Refused as e:
                    self._status = e.code   # too late to say so: no last chunk, so it reads as cut off
                    return
            if data:                        # an empty chunk would end the body
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
        if chunked:
            self.wfile.write(b"0\r\n\r\n")


class _Server(ThreadingHTTPServer):
    request_queue_size = 32
    allow_reuse_port = False   # a second server on the port must fail, not share the calls

    def __init__(self, address, hear, speak):
        self.hear, self.speak = hear, speak
        self.hearing, self.speaking = threading.Lock(), threading.Lock()
        super().__init__(address, _Handler)

    def handle_error(self, request, client_address):
        kind = sys.exc_info()[0]
        if not issubclass(kind, (ConnectionError, TimeoutError)):
            sys.stderr.write(f"lightspeech: a request was dropped ({kind.__name__})\n")


def look_at(port: int, host: str = "127.0.0.1") -> None:
    """Raises the OSError make_server would for PORT, and before the engines are loaded: they
    cost 1.2 GB, and whoever keeps the server up tries again every few seconds. Bound and let
    go, never listened on: nobody can take it for a server."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # as the server binds
        s.bind((host, port))


def make_server(hear, speak, host: str = "127.0.0.1", port: int = PORT) -> ThreadingHTTPServer:
    """A bound server over hear(samples, rate) -> str and speak(text, voice, speed) -> samples
    at RATE; the caller runs serve_forever()."""
    if not callable(hear) or not callable(speak):
        raise TypeError("make_server needs both engines before it binds")
    return _Server((host, port), hear, speak)
