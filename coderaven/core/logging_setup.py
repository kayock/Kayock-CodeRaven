"""Logging setup with structured output and credential redaction."""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from threading import RLock

_RECONFIGURE = RLock()

# Patterns redacted from every log record. Exported audit reports are NOT
# redacted here: their evidence snippets must stay faithful to the scanned
# source (secret detection already runs under gitleaks --redact).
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


class _ManagedFileHandler(logging.FileHandler):
    def emit(self, record):
        # A writer can have retained the previous handler list. The
        # stream in that list still emits. Forward its file record to the
        # current file handler without reopening the retired descriptor.
        if not self._closed:
            super().emit(record)
        else:
            current = next((h for h in logging.getLogger().handlers
                            if isinstance(h, _ManagedFileHandler) and h is not self), None)
            if current is not None:
                current.handle(record)


def setup_logging(level: str = "INFO", log_file: str | None = None) -> None:
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s :: %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    root = logging.getLogger()

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(fmt)
    stream.addFilter(RedactingFilter())
    replacement = [stream]
    failure = False
    if log_file:
        try:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            fh = _ManagedFileHandler(log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            fh.addFilter(RedactingFilter())
            replacement.append(fh)
        except OSError:
            failure = True
    # Logging iterates the handler list it observed. Replace the list in
    # one assignment so a concurrent writer always has a stream handler.
    with _RECONFIGURE:
        previous = root.handlers
        root.handlers = replacement
        root.setLevel(getattr(logging, level.upper(), logging.INFO))
        for handler in previous:
            handler.close()
    if failure:
        root.warning("could not open log file %s; logging to stderr only", log_file)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
