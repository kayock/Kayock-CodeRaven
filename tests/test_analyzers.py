"""Analyzer integrations, finding schema, and config tests."""
import json
from pathlib import Path

import pytest

import shutil as _shutil

import pytest as _pytest

from coderaven.analyzers.base import tool_search_path

_requires_ruff = _pytest.mark.skipif(
    _shutil.which("ruff", path=tool_search_path()) is None,
    reason="optional analyzer 'ruff' not installed in this environment — "
           "the test requires a REAL ruff run (honest 'unavailable' "
           "disclosure is exercised by the unavailable-path tests)")
_requires_bandit = _pytest.mark.skipif(
    _shutil.which("bandit", path=tool_search_path()) is None,
    reason="optional analyzer 'bandit' not installed in this environment — "
           "the test requires a REAL bandit run")

from coderaven.analyzers.base import (
    AnalyzerResult,
    Finding,
    parse_json_output,
    rel_path,
)


class TestRegistry:
    def test_builtin_ids_registered(self):
        from coderaven.analyzers.registry import all_ids

        ids = all_ids()
        for expected in ("ruff", "bandit", "semgrep", "eslint", "tsc", "pyright",
                         "gitleaks", "shellcheck", "hadolint", "osv-scanner",
                         "pip-audit", "npm-audit", "radon", "vulture",
                         "debug-statements", "task-markers"):
            assert expected in ids, f"{expected} not registered"

    @_pytest.mark.skipif(
        _shutil.which("ruff", path=tool_search_path()) is None,
        reason="registry availability assertions need the optional ruff "
               "binary; the unavailable path is covered by other tests")
    def test_detect_all_reports_honest_status(self):
        from coderaven.analyzers.registry import detect_all

        rows = detect_all()
        ruff = [r for r in rows if r["id"] == "ruff"][0]
        assert ruff["installed"] is True and "ruff" in ruff["version"].lower()
        gitleaks = [r for r in rows if r["id"] == "gitleaks"][0]
        # gitleaks is not installed in this environment; if that changes the test still holds
        if not gitleaks["installed"]:
            assert gitleaks["version"] is None

    def test_unknown_analyzer_reported(self, tmp_path):
        from coderaven.analyzers.registry import run_selected

        out = run_selected(["does-not-exist"], tmp_path, [], 60)
        assert out[0][2].status == "unknown_analyzer"
        assert "no analyzer registered" in out[0][2].error


@_requires_ruff
class TestRuffIntegration:
    def test_ruff_real_findings(self, tmp_path):
        from coderaven.analyzers.registry import instantiate

        (tmp_path / "bad.py").write_text("import os\nimport sys\nx = 1/0\n")
        analyzer = instantiate("ruff")
        findings, result = analyzer.run(tmp_path, [{"path": "bad.py", "language": "Python"}])
        assert result.status == "completed"
        assert result.finding_count == len(findings) >= 1
        assert any("F401" in f.title or "imported" in f.title for f in findings)
        assert findings[0].file_path == "bad.py"
        assert findings[0].origin_type == "analyzer"

    def test_ruff_not_applicable_to_go(self, tmp_path):
        from coderaven.analyzers.registry import instantiate

        analyzer = instantiate("ruff")
        assert analyzer.applicable([{"language": "Go"}]) is False
        assert analyzer.applicable([{"language": "Python"}]) is True


@_requires_bandit
class TestBanditIntegration:
    # IR-010 (1.1.17): analyzer-dependent tests must VALIDATE their
    # prerequisite — without bandit installed this test used to fail on
    # status != "completed" instead of honestly skipping.
    @_pytest.mark.skipif(
        _shutil.which("bandit", path=tool_search_path()) is None,
        reason="optional analyzer 'bandit' not installed — the test "
               "requires a real analyzer run")
    def test_bandit_finds_sql_injection(self, tmp_path):
        from coderaven.analyzers.registry import instantiate

        (tmp_path / "inj.py").write_text(
            "def q(conn, name):\n"
            "    cur = conn.cursor()\n"
            "    cur.execute(\"SELECT * FROM t WHERE x = '\" + name + \"'\")\n")
        analyzer = instantiate("bandit")
        findings, result = analyzer.run(tmp_path, [{"path": "inj.py", "language": "Python"}])
        assert result.status == "completed"
        assert any("B608" in f.title for f in findings)
        b608 = [f for f in findings if "B608" in f.title][0]
        assert b608.severity == "medium"
        assert b608.line_start == 3


class TestNativeAnalyzers:
    def test_debug_statements(self, tmp_path):
        from coderaven.analyzers.registry import instantiate

        (tmp_path / "dbg.py").write_text("def f(x):\n    breakpoint()\n    return x\n")
        analyzer = instantiate("debug-statements")
        findings, result = analyzer.run(tmp_path, [{"path": "dbg.py", "language": "Python"}])
        assert result.status == "completed"
        assert any("breakpoint" in f.title.lower() or "debugger" in f.title.lower()
                   for f in findings)

    def test_task_markers(self, tmp_path):
        from coderaven.analyzers.registry import instantiate

        (tmp_path / "todo.py").write_text("# TODO: fix this hack\nx = 1\n")
        analyzer = instantiate("task-markers")
        findings, _ = analyzer.run(tmp_path, [{"path": "todo.py"}])
        assert any("TODO" in f.title for f in findings)

    def test_skipped_when_not_applicable(self, tmp_path):
        from coderaven.analyzers.registry import run_selected

        out = run_selected(["shellcheck", "hadolint"], tmp_path,
                           [{"path": "a.go", "language": "Go"}], 60)
        for _aid, _f, result in out:
            assert result.status == "skipped"
            assert result.skipped_reason


class TestFindingSchema:
    def test_severity_coercion(self):
        assert Finding.coerce_severity("ERROR") == "high"
        assert Finding.coerce_severity("warning") == "low"
        assert Finding.coerce_severity("unknown") == "medium"
        assert Finding.coerce_severity("critical") == "critical"

    def test_confidence_clamped(self):
        assert Finding.clamp_confidence(5) == 1.0
        assert Finding.clamp_confidence(-1) == 0.0
        assert Finding.clamp_confidence("0.7") == 0.7

    def test_dedup_key_stable(self):
        from coderaven.audit.findings import dedup_key

        a = Finding(uid="1", title="SQL injection in login", severity="high", confidence=0.9,
                    category="security", file_path="app/db.py", line_start=42)
        # IR-056 (1.1.17): the 5-line bucket merged DISTINCT defects — the
        # key now uses the EXACT line, so 42 and 43 are different defects.
        b = Finding(uid="2", title="SQL injection in login", severity="high", confidence=0.9,
                    category="security", file_path="app/db.py", line_start=43)
        assert dedup_key(a) != dedup_key(b)  # distinct lines, distinct keys
        a2 = Finding(uid="4", title="SQL injection in login", severity="high",
                     confidence=0.9, category="security", file_path="app/db.py",
                     line_start=42)
        assert dedup_key(a) == dedup_key(a2)  # same identity is stable
        c = Finding(uid="3", title="Totally different thing", severity="low", confidence=0.1,
                    category="lint", file_path="other.py", line_start=200)
        assert dedup_key(a) != dedup_key(c)

    def test_excerpt_line_numbers(self):
        from coderaven.audit.findings import excerpt

        src = "\n".join(f"line{i}" for i in range(1, 51))
        out = excerpt(src, 10, 10, context=2)
        assert "line10" in out and "  8|" in out or "8|" in out


class TestJsonParsing:
    def test_parse_with_noise(self):
        assert parse_json_output("log line\n{\"a\": 1}\ntrailer") == {"a": 1}
        assert parse_json_output("") is None
        assert parse_json_output("not json") is None

    def test_rel_path_normalization(self, tmp_path):
        assert rel_path(str(tmp_path / "a" / "b.py"), tmp_path) == "a/b.py"
        assert rel_path("x/y.py", tmp_path) == "x/y.py"
        assert rel_path("/elsewhere/f.py", tmp_path) is None


class TestConfig:
    def test_defaults_safe(self):
        from coderaven.config import Config

        cfg = Config()
        assert cfg.server.host == "127.0.0.1"
        assert cfg.testing.allow_network is False
        assert cfg.github.require_explicit_write_consent is True
        assert cfg.providers[0].enabled is False

    def test_yaml_merge(self, tmp_path):
        from coderaven.config import load_config

        conf = tmp_path / "coderaven.yaml"
        conf.write_text("""
server:
  port: 9999
providers:
  - name: "my-ollama"
    type: "ollama"
    base_url: "http://127.0.0.1:11434"
    default_model: "llama3.2"
    enabled: true
audit:
  max_concurrent_agents: 1
""")
        cfg = load_config(config_path=str(conf), base_dir=str(tmp_path))
        assert cfg.server.port == 9999
        assert cfg.providers[0].default_model == "llama3.2"
        assert cfg.audit.max_concurrent_agents == 1

    def test_sample_yaml_has_no_credentials(self):
        from coderaven.config import sample_yaml

        text = sample_yaml()
        assert "api_key" not in text.lower().replace("api_key_env", "")
        lowered = text.lower()
        assert "token: " not in lowered and "password" not in lowered
