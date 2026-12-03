"""Content-addressed cache for analyzer results.

A cached analyzer result is only valid when the repository content hash,
the analyzer identity + version, the model configuration (where relevant)
and the audit criteria fingerprint all match. Any mismatch forces re-run.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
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
        except Exception:
            # IR-050 (1.1.17): a MALFORMED envelope (truncated JSON, a bare
            # scalar, a wrong container) must behave like a cache MISS —
            # 1.1.16 caught only OSError/ValueError, so a TypeError from
            # data.get on a non-dict envelope interrupted the analysis.
            return None

    def put(self, namespace: str, fingerprint: str, value: Any) -> None:
        path = self._key(namespace, fingerprint)
        staged = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=".cache-", delete=False,
            ) as stream:
                staged = Path(stream.name)
                json.dump({"v": 1, "ts": time.time(), "value": value}, stream, default=str)
            staged.replace(path)
        except OSError:
            pass  # cache is best-effort; never fail an audit on cache I/O
        finally:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def fingerprint(*parts: Any) -> str:
        return hashlib.sha256(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()
