"""The worker fence's two marks (tests/conftest.py, HERMETIC_MARKS): each is registered, so
--strict-markers takes it, and a test carrying one is skipped, naming its mark, when HERMETIC=1
and runs when HERMETIC is unset. The three samples are run by the two checks below, in a child."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import child_pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.needs_localhost
def test_sample_localhost():
    pass


@pytest.mark.needs_host
def test_sample_host():
    pass


def test_sample_plain():
    pass


def _run_samples(env, tmp_path):
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "-p", "no:xdist",
         "--strict-markers", child_pytest.basetemp(tmp_path), "-k", "sample", str(Path(__file__).resolve())],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    (tmp_path / "home").mkdir(exist_ok=True)
    env = dict(os.environ)
    env.pop("HERMETIC", None)
    env.pop("PYTEST_ADDOPTS", None)
    return env


def test_hermetic_skips_each_marked_test_naming_its_mark(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env["HERMETIC"] = "1"
    r = _run_samples(env, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "1 passed, 2 skipped" in out, out
    assert "needs_localhost: HERMETIC=1" in out, out
    assert "needs_host: HERMETIC=1" in out, out


def test_without_hermetic_every_marked_test_runs(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    r = _run_samples(env, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "3 passed" in out, out


# The fixture-mark table (tests/conftest.py, FIXTURE_MARKS) as it should be: name -> (mark, files
# that define a fixture of that name).
KNOWN = {
    "bound": ("needs_localhost", ["tests/test_talk_host_check.py"]),
    "mute_port": ("needs_localhost", ["tests/test_ears_stt_key.py"]),
    "running": ("needs_localhost", ["tests/test_talk_cli.py"]),
    "real": ("needs_localhost", ["tests/test_services_speech.py"]),
}


def _is_fixture(dec):
    import ast
    node = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(node, ast.Attribute):
        return node.attr == "fixture" and isinstance(node.value, ast.Name) and node.value.id == "pytest"
    return isinstance(node, ast.Name) and node.id == "fixture"


def _fixture_files(name):
    import ast
    found = set()
    for path in sorted((ROOT / "tests").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
                    and any(_is_fixture(d) for d in node.decorator_list)):
                found.add(path.relative_to(ROOT).as_posix())
    return sorted(found)


def test_fixture_marks_is_the_known_table():
    from tests import conftest
    assert dict(conftest.FIXTURE_MARKS) == {n: m for n, (m, _) in KNOWN.items()}


@pytest.mark.parametrize("name", sorted(KNOWN))
def test_each_marked_fixture_is_defined_where_known(name):
    assert _fixture_files(name) == sorted(KNOWN[name][1])


@pytest.mark.parametrize("name", sorted(KNOWN))
def test_each_marked_fixture_marks_a_known_user(name, tmp_path, monkeypatch):
    mark, files = KNOWN[name]
    env = _env(tmp_path, monkeypatch)
    for f in files:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "-m", mark,
             "-p", "no:cacheprovider", "-p", "no:xdist", child_pytest.basetemp(tmp_path), str(ROOT / f)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        assert r.returncode == 0, out
        assert any(line.startswith(f + "::") for line in r.stdout.splitlines()), out
