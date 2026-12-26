"""A stand-in for the stamps helper (``$MOUTH_STAMPS``): speaks its JSON-lines protocol.

MODE: ``ok`` answers every line; ``not-ready`` says why and exits; ``silent`` never says
ready; ``hang`` is ready and then never answers; ``die`` is ready and exits at the first
line; ``refuse`` answers every line with an error; ``disagree`` answers as ``ok``, but
its two line-ups of a clone's render land 337.5 ms apart.

A ``carry`` (a clone's render) is answered with the render's one negative sample as the
estimate, both warps on it (unless ``disagree``), and what the request carried: its
sample count and the sum of its samples, so a test can see the PCM arrived whole.
"""
import base64
import json
import struct
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"


def say(obj):
    print(json.dumps(obj), flush=True)


if mode == "not-ready":
    say({"ready": False, "error": "no model here"})
    sys.exit(2)
if mode == "silent":
    time.sleep(30)
    sys.exit(0)
say({"ready": True, "model": "fake", "load_s": 0.0})
for line in sys.stdin:
    if mode == "hang":
        time.sleep(30)
    if mode == "die":
        sys.exit(1)
    req = json.loads(line)
    if mode == "refuse":
        say({"ok": False, "error": "ValueError: the line came back in 2 segments, not one"})
        continue
    if "carry" in req:
        c = req["carry"]
        raw = base64.b64decode(c["pcm"])
        x = struct.unpack(f"<{len(raw) // 2}h", raw)
        at = min(range(len(x)), key=lambda i: x[i]) / c["sr"] if x else 0.0
        gap = 0.3375 if mode == "disagree" else 0.0
        say({"ok": True, "carry": {"estimate_s": at, "spread_s": 0.0, "gap_s": gap,
                                   "how": "limited", "refs": len(c["voices"]),
                                   "limited_s": at, "free_s": at + gap, "cost": 2.2,
                                   "word": "line", "word_index": 0, "phonemes": "x",
                                   "notes": [], "voices": c["voices"], "refs_s": 0.0,
                                   "warps_s": 0.0, "text": c["text"], "cue": c["cue"],
                                   "speed": c["speed"], "n": len(x), "sum": sum(x)}})
        continue
    say({"ok": True, "stamps": {"text": req["text"], "voice": req["voice"], "speed": req["speed"],
                                "phonemes": "x", "pred_dur": [1, 1, 1], "frame_s": 0.025,
                                "tokens": []}})
