"""mouth.tape: tape ONE input device to a 32-bit float WAV until told to stop.

  python -m mouth.tape DEVICE OUT.wav [--channels N] [--status FILE.json]

mouth record, design mouth-record v2.

One process per tape, so a lost microphone can never take the mix down with it.
PortAudio (sounddevice) reads the device at the device's own rate: nothing is
resampled, nothing is forced. The samples are written as they arrive and the
WAV header is patched every 2 s, so a crash leaves a file that still plays.

The status file is rewritten every second. The line that matters is `lag_ms`:
wall time since the first sample, minus the audio we hold. A healthy tape keeps
it steady; a tape that is losing sound shows it climbing (ffmpeg's avfoundation
capture, as measured, would climb about 190 ms every second).

Stop it with SIGINT or SIGTERM: it drains, closes the file and exits 0.
Exit 2: no such input device. Exit 3: the device stopped giving audio for 3 s.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import struct
import sys
import time

import numpy as np

HEADER_BYTES = 58


class FloatWav:
    """A 32-bit float WAV written as it comes; `sync` patches the sizes in the header."""

    def __init__(self, path: str, rate: int, channels: int) -> None:
        self.f = open(path, "wb")
        self.rate, self.ch, self.frames = rate, channels, 0
        self._header()

    def _header(self) -> None:
        data = self.frames * self.ch * 4
        hdr = b"RIFF" + struct.pack("<I", HEADER_BYTES - 8 + data) + b"WAVE"
        hdr += b"fmt " + struct.pack("<IHHIIHHH", 18, 3, self.ch, self.rate,
                                     self.rate * self.ch * 4, self.ch * 4, 32, 0)
        hdr += b"fact" + struct.pack("<II", 4, self.frames)
        hdr += b"data" + struct.pack("<I", min(data, 0xFFFFFFFF))
        assert len(hdr) == HEADER_BYTES
        self.f.seek(0)
        self.f.write(hdr)
        self.f.seek(0, 2)

    def write(self, block: np.ndarray) -> None:
        self.f.write(np.ascontiguousarray(block, dtype="<f4").tobytes())
        self.frames += len(block)

    def sync(self) -> None:
        self._header()
        self.f.flush()
        os.fsync(self.f.fileno())

    def close(self) -> None:
        self.sync()
        self.f.close()


def main() -> int:
    import sounddevice as sd  # the player's own dependency; imported here so the module loads anywhere

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("device")
    ap.add_argument("out")
    ap.add_argument("--channels", type=int, default=2)
    ap.add_argument("--status")
    a = ap.parse_args()

    idx = next((i for i, d in enumerate(sd.query_devices())
                if d["name"] == a.device and d["max_input_channels"] > 0), None)
    if idx is None:
        print(f"mouth.tape: no input device named {a.device!r}", file=sys.stderr)
        return 2
    info = sd.query_devices(idx)
    rate = int(info["default_samplerate"])
    ch = min(a.channels, int(info["max_input_channels"]))
    wav = FloatWav(a.out, rate, ch)
    q: queue.SimpleQueue = queue.SimpleQueue()
    st = {"frames_in": 0, "overflows": 0, "mono_first": None, "wall_first": None,
          "lag": 0.0, "lag_max": 0.0, "last_cb": time.monotonic()}

    def cb(indata, frames, t, status):
        now = time.monotonic()
        if st["mono_first"] is None:
            behind = max(0.0, (t.currentTime - t.inputBufferAdcTime)) if t.inputBufferAdcTime else 0.0
            st["mono_first"] = now - frames / rate
            st["wall_first"] = time.time() - frames / rate - behind
        if status.input_overflow:
            st["overflows"] += 1
        st["frames_in"] += frames
        st["lag"] = (now - st["mono_first"]) - st["frames_in"] / rate
        st["lag_max"] = max(st["lag_max"], st["lag"])
        st["last_cb"] = now
        q.put(indata.copy())

    stop = {"now": False}

    def on_signal(signum, frame):  # noqa: ARG001
        stop["now"] = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    def write_status(alive: bool, why: str = "", peak_1s: float = 0.0, rms_1s: float = 0.0) -> None:
        if not a.status:
            return
        doc = {"device": a.device, "file": a.out, "pid": os.getpid(), "rate": rate, "channels": ch,
               "frames": wav.frames, "seconds": round(wav.frames / rate, 3),
               "wall_first": st["wall_first"], "lag_ms": round(st["lag"] * 1000, 1),
               "lag_max_ms": round(st["lag_max"] * 1000, 1), "overflows": st["overflows"],
               "peak_1s": round(peak_1s, 5), "rms_1s": round(rms_1s, 5), "peak": round(peak_all[0], 5),
               "updated": time.time(), "alive": alive, "why": why}
        tmp = a.status + ".tmp"
        with open(tmp, "w") as f:
            json.dump(doc, f)
        os.replace(tmp, a.status)

    peak_all = [0.0]
    code, why = 0, "stopped"
    stream = sd.InputStream(device=idx, samplerate=rate, channels=ch, dtype="float32",
                            callback=cb, latency="high")
    stream.start()
    last_status = last_sync = time.monotonic()
    sec: list = []
    try:
        while not stop["now"]:
            time.sleep(0.2)
            while True:
                try:
                    block = q.get_nowait()
                except queue.Empty:
                    break
                wav.write(block)
                sec.append(block)
            now = time.monotonic()
            if now - st["last_cb"] > 3.0:
                code, why = 3, "the device gave no audio for 3 s"
                break
            if now - last_sync >= 2.0:
                wav.sync()
                last_sync = now
            if now - last_status >= 1.0:
                if sec:
                    x = np.concatenate(sec)
                    p, r = float(np.abs(x).max()), float(np.sqrt((x ** 2).mean()))
                    peak_all[0] = max(peak_all[0], p)
                else:
                    p = r = 0.0
                sec = []
                write_status(True, "", p, r)
                last_status = now
    finally:
        try:
            stream.stop()
            stream.close()
        except Exception as e:  # noqa: BLE001 - closing a lost device may raise; the file matters more
            print(f"mouth.tape: closing the stream: {e}", file=sys.stderr)
        while True:
            try:
                wav.write(q.get_nowait())
            except queue.Empty:
                break
        wav.close()
        write_status(False, why)
    print(f"mouth.tape: {a.device}: {wav.frames} frames = {wav.frames / rate:.2f} s at {rate} Hz x{ch}"
          f" · overflows {st['overflows']} · lag {st['lag'] * 1000:.0f} ms (max {st['lag_max'] * 1000:.0f})"
          f" · {why}")
    return code


if __name__ == "__main__":
    sys.exit(main())
