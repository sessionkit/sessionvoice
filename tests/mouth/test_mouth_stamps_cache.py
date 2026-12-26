"""The stamps child caps MLX's buffer cache before it loads the model.

mlx-audio never caps or clears MLX's buffer cache, so the child grew without bound in
flow (24 GB in 30 minutes). serve() sets ``mx.set_cache_limit`` first: 512 MiB, or
``$MOUTH_STAMPS_CACHE_LIMIT``, and says the limit in its ready line.

serve() takes over its process's stdout, so it runs in a child here, with mlx.core and
mlx-audio stubbed: nothing loads a real model.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import mouth

SRC = Path(mouth.__file__).resolve().parents[1]

DRIVER = r'''
import json, sys, types
calls = []
mx = types.ModuleType("mlx.core")
def set_cache_limit(n):
    calls.append(n)
    if MODE == "refuse":
        raise RuntimeError("no Metal here")
    return 0
mx.set_cache_limit = set_cache_limit
mlx = types.ModuleType("mlx"); mlx.core = mx
sys.modules["mlx"], sys.modules["mlx.core"] = mlx, mx
class Model:
    def _get_pipeline(self, lang):
        return None
utils = types.ModuleType("mlx_audio.tts.utils")
def load_model(model_id):
    calls.append("load")
    return Model()
utils.load_model = load_model
for name in ("mlx_audio", "mlx_audio.tts"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["mlx_audio.tts.utils"] = utils
from mouth import kokoro_stamps as ks
ks.missing = lambda: []
rc = ks.serve("a-model")
print(json.dumps({"calls": calls, "rc": rc}), file=sys.stderr)
'''


def run(tmp_path, env_limit=None, mode="ok") -> tuple:
    drv = tmp_path / "drive.py"
    drv.write_text(f"MODE = {mode!r}\n" + DRIVER)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(SRC)}
    if env_limit is not None:
        env["MOUTH_STAMPS_CACHE_LIMIT"] = str(env_limit)
    p = subprocess.run([sys.executable, str(drv)], input="", capture_output=True, text=True,
                       timeout=60, env=env)
    ready = json.loads(p.stdout.splitlines()[0])
    tail = json.loads(p.stderr.strip().splitlines()[-1])
    return ready, tail, p.stderr


def test_the_cache_is_capped_at_512_mib_before_the_model_loads(tmp_path):
    ready, tail, _ = run(tmp_path)
    assert tail["calls"] == [512 * 1024 * 1024, "load"], tail
    assert ready["ready"] is True and ready["cache_limit"] == 512 * 1024 * 1024


def test_the_env_sets_the_cap(tmp_path):
    ready, tail, _ = run(tmp_path, env_limit=256 * 1024 * 1024)
    assert tail["calls"][0] == 256 * 1024 * 1024
    assert ready["cache_limit"] == 256 * 1024 * 1024


def test_a_cap_that_cannot_be_set_warns_and_the_child_goes_on(tmp_path):
    ready, tail, err = run(tmp_path, mode="refuse")
    assert ready["ready"] is True and ready["cache_limit"] is None
    assert "the MLX cache could not be capped" in err and tail["calls"][-1] == "load"
