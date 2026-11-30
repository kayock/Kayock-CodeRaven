# Analyzer Plugin Guide

CodeRaven's analyzer subsystem is a registry of small classes. A plugin is
a Python module that subclasses `coderaven.analyzers.base.Analyzer` and
registers itself; the audit engine, API, and dashboard pick it up with no
further wiring.

## Contract

```python
from pathlib import Path
from typing import Optional

from coderaven.analyzers.base import (
    Analyzer, AnalyzerResult, Finding,
    STATUS_COMPLETED, STATUS_UNAVAILABLE, STATUS_SKIPPED,
    STATUS_FAILED, STATUS_INTERRUPTED,
)
from coderaven.analyzers.registry import register


class MyAnalyzer(Analyzer):
    id = "my-analyzer"                 # unique registry id
    name = "My Analyzer (what it checks)"
    languages = ["Python"]             # [] or omitted = applies to all files
    install_hint = "pip install my-analyzer"
    needs_network = False              # disclosed in the UI
    deterministic = True               # true for all static tools

    def detect(self) -> tuple[bool, Optional[str]]:
        """Return (installed?, version string). Use which_version() for CLIs."""
        return True, "built-in 1.0"

    def applicable(self, files: list[dict]) -> bool:
        """Given indexed file records (path, language, size...), should this
        analyzer run? Return False to be reported as skipped."""
        return any(f.get("language") == "Python" for f in files)

    def run(self, root: Path, files: list[dict], timeout: int = 300):
        """Execute and return (findings, result). Never raise: catch your own
        failures and report status=failed with a message. Findings must use
        the common schema; paths must be repo-relative POSIX."""
        findings: list[Finding] = []
        result = AnalyzerResult(
            analyzer_id=self.id, status=STATUS_COMPLETED,
            tool_version="built-in 1.0", command="internal scan",
            exit_code=0, duration_sec=0.0, finding_count=len(findings))
        return findings, result


register(MyAnalyzer)
```

Load plugins by placing the module in `coderaven/analyzers/` and importing
it from `coderaven/analyzers/registry.py`, or ship a third-party package
and call `register()` after import (documented entry point; the registry
rejects duplicate ids unless `override=True`).

## Rules the engine enforces on your behalf (and expects from you)

1. **Honest status.** A tool that is not installed must return
   `STATUS_UNAVAILABLE` with an `install_hint`; a tool that crashed must
   return `STATUS_FAILED` with the exception text; a timeout is
   `STATUS_INTERRUPTED`. The engine surfaces these verbatim — an analyzer
   that did not run is never counted as executed.
2. **Finding schema.** Use the `Finding` dataclass: `uid` (unique),
   `title`, `severity` (coerced via `Finding.coerce_severity`),
   `confidence` 0-1, `category`, `file_path` (repo-relative), `line_start`,
   `evidence` (verbatim), `explanation`, `impact`, `repair_recommendation`,
   `regression_test`, `origin_type="analyzer"`, `origin_tool=self.id`.
   Locations are validated against the snapshot; findings pointing outside
   the tree are dropped and recorded.
3. **No shell.** For CLI wrappers use `base.run_tool(args, cwd, timeout)`
   (argument list, scrubbed env, bounded time) and `parse_json_output`
   for tolerant JSON parsing.
4. **Coverage participation.** When your analyzer completes, the engine
   marks your `applicable()` files as statically covered by your id.
5. **Caching compatibility.** Analyzer results may be cached keyed on repo
   content + your id + tool version — return a stable version string from
   `detect()` so cache keys stay correct.

## Helper API in `coderaven.analyzers.base`

| Helper | Purpose |
|---|---|
| `which_version(cmd, version_flag)` | detect a CLI and read its version |
| `run_tool(args, cwd, timeout)` | bounded, shell-free subprocess; returns (code, stdout, stderr, duration) |
| `parse_json_output(text)` | JSON extraction tolerant of log noise |
| `rel_path(raw, root)` | normalize tool paths to repo-relative POSIX |
| `Finding.coerce_severity / clamp_confidence` | normalize tool vocabularies |

## Third-party license note

Wrapping a third-party CLI does not distribute or modify it; users install
tools themselves and they remain under their own licenses. Mention the tool
and license in your plugin's docstring and in LICENSE's attribution section
if you distribute a bundle.
