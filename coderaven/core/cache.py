"""Content-addressed cache for analyzer results.

A cached analyzer result is only valid when the repository content hash,
the analyzer identity + version, the model configuration (where relevant)
and the audit criteria fingerprint all match. Any mismatch forces re-run.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


class ResultCache:
    def __init__(self, directory: str | Path):
        self.dir = Path(directory) / "cache"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _key(self, namespace: str, fingerprint: str) -> Path:
        digest = hashlib.sha256(f"{namespace}:{fingerprint}".encode()).hexdigest()
        return self.dir / namespace / f"{digest}.json"

    def get(self, namespace: str, fingerprint: str) -> dict | None:
        path = self._key(namespace, fingerprint)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data.get("value") if data.get("v") == 1 else None
        except (OSError, ValueError):
            return None

    def put(self, namespace: str, fingerprint: str, value: Any) -> None:
        path = self._key(namespace, fingerprint)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"v": 1, "ts": time.time(), "value": value},
                                       default=str), encoding="utf-8")
        except OSError:
            pass  # cache is best-effort; never fail an audit on cache I/O

    @staticmethod
    def fingerprint(*parts: Any) -> str:
        return hashlib.sha256(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()
