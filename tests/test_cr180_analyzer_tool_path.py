"""CR-180: analyzer CLI discovery must not depend on the caller's PATH.

The installation ships its analyzers inside the application virtualenv, but the
process can be started several ways: the systemd unit, a bare
`.venv/bin/python -m coderaven.main`, or an activated shell. Before this
repair, `which_version()` and `run_tool()` consulted only the ambient PATH, so
the same tree reported bandit/ruff as "unavailable" — producing zero findings
and failing every analyzer-dependent test — whenever the virtualenv was not
activated. The analyzer-dependent test markers had the same blind spot, so the
suite skipped the real runs and stayed green.

These tests fail on the pre-repair code.
"""
import os
import re
import sys
from pathlib import Path

from coderaven.analyzers.base import run_tool, tool_search_path, which_version

_STRIPPED = "/nonexistent-directory"


def test_search_path_starts_with_the_interpreter_bin():
    first = tool_search_path().split(os.pathsep)[0]
    assert first == str(Path(sys.executable).parent)


def test_search_path_has_no_duplicates():
    parts = tool_search_path().split(os.pathsep)
    assert all(parts)
    assert len(parts) == len(set(parts))


def test_detection_ignores_the_ambient_path(monkeypatch):
    """A tool installed in the app venv is found with PATH pointing nowhere."""
    monkeypatch.setenv("PATH", _STRIPPED)
    installed, version = which_version(["bandit"])
    assert installed is True, "bandit ships in this installation's venv"
    # The version probe must EXECUTE the resolved binary, not re-resolve the
    # bare name against the stripped PATH (which yielded "version unknown").
    assert version and re.search(r"\d+\.\d+", version), version


def test_execution_env_carries_the_interpreter_bin(monkeypatch):
    """run_tool must hand the analyzer a PATH that can find venv tools."""
    import coderaven.testing.sandbox as sandbox

    captured = {}

    def fake_run(args, cwd, timeout, env, allow_network=False,
                 containment=None, rw_binds=()):
        captured["env"] = env
        return 0, "{}", "", 0.0

    monkeypatch.setattr(sandbox, "run_analyzer_command", fake_run)
    monkeypatch.setenv("PATH", _STRIPPED)

    code, _out, _err, _dur = run_tool(["bandit", "-r", "."], Path("."), 5)
    assert code == 0
    assert str(Path(sys.executable).parent) in captured["env"]["PATH"].split(os.pathsep)
