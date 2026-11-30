"""Logging setup with structured output and credential redaction."""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

# Patterns redacted from every log record and every exported report.
REDACTION_PATTERNS = [
    (re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*)(Bearer\s+)?[\w.\-+/=]{8,}"), r"\1<redacted>"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd)\s*[:=]\s*['\"]?[\w.\-+/=]{8,}"), r"\1=<redacted>"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "gh_<redacted>"),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "sk-<redacted>"),
    (re.compile(r"xox[bpoa]-[A-Za-z0-9\-]{10,}"), "xox-<redacted>"),
]


def redact(text: str) -> str:
    for pattern, repl in REDACTION_PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(str(record.msg))
            if record.args:
                record.args = tuple(redact(str(a)) if isinstance(a, str) else a for a in record.args)
        except Exception:  # nosec B110 - redaction must never break logging
            pass
        return True


def setup_logging(level: str = "INFO", log_file: str | None = None) -> None:
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s :: %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for h in list(root.handlers):
        root.removeHandler(h)
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(fmt)
    stream.addFilter(RedactingFilter())
    root.addHandler(stream)
    if log_file:
        try:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            fh.addFilter(RedactingFilter())
            root.addHandler(fh)
        except OSError:
            root.warning("could not open log file %s; logging to stderr only", log_file)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
