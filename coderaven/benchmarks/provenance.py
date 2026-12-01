"""Benchmark reproducibility provenance (1.1.0 Phase 2.4).

Every benchmark run records the full execution context so a result can be
reproduced — or honestly marked irreproducible. Unavailable metadata is
recorded as ``None`` and never invented:

- CodeRaven version and Git identity
- corpus version and content hash
- model identity + digest (when the endpoint reports one), quantization
- provider/backend identification
- prompt template version + hash
- audit configuration hash
- context/output limits and sampling parameters
- analyzer identities, versions and availability
- operating system, CPU/memory/accelerator info
- containment tier, runtime, token usage, scorer version
- complete case execution outcomes

The record is a snapshot: it describes the run, it never mutates results.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
from pathlib import Path

SCORER_VERSION = "scoring-2"  # bumped when matching semantics change

PROMPT_TEMPLATE_VERSION = "agent-batch-v1"


def _git_identity(app_root: Path) -> dict:
    """Best-effort git identity of the RUNNING application (never invented)."""
    out = {"commit": None, "dirty": None, "describe": None}
    try:
        import subprocess

        def _g(*args):
            r = subprocess.run(["git", "-C", str(app_root), *args],
                               capture_output=True, text=True, timeout=5)
            return r.stdout.strip() if r.returncode == 0 else None

        out["commit"] = _g("rev-parse", "HEAD")
        dirty = _g("status", "--porcelain")
        out["dirty"] = bool(dirty) if dirty is not None else None
        out["describe"] = _g("describe", "--tags", "--always")
    except Exception:
        pass
    return out


def _resource_info() -> dict:
    info = {"os": f"{platform.system()} {platform.release()}",
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "memory_total_mb": None,
            "accelerator": None}
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    info["memory_total_mb"] = int(line.split()[1]) // 1024
                    break
    except OSError:
        pass
    # accelerator detection is best-effort; absence is recorded, not guessed
    try:
        import subprocess

        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total",
                            "--format=csv,noheader"], capture_output=True,
                           text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            info["accelerator"] = r.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return info


def _analyzer_inventory(registry) -> list[dict]:
    """Identity + availability of every known analyzer (honest statuses)."""
    inventory = []
    try:
        for analyzer_id in registry.all_ids():
            inst = registry.instantiate(analyzer_id)
            entry = {"analyzer_id": analyzer_id, "available": None,
                     "version": None}
            if inst is not None:
                entry["available"] = inst.is_available()
                entry["version"] = getattr(inst, "version", None)
            inventory.append(entry)
    except Exception:
        pass
    return inventory


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def config_hash(config) -> str:
    """Deterministic hash of the audit-relevant configuration."""
    try:
        payload = {
            "audit": str(getattr(config, "audit", "")),
            "providers": [p.name for p in (getattr(config, "providers", []) or [])],
        }
        return _hash_text(json.dumps(payload, sort_keys=True, default=str))
    except Exception:
        return _hash_text(str(config))


def build_provenance(ctx, *, kind: str, corpus_version: str, corpus_hash: str,
                     provider: str | None, model: str | None,
                     containment_tier: str | None = None,
                     review_profile: str | None = None,
                     retrieval_strategy: str | None = None,
                     retrieval_configuration: dict | None = None,
                     experimental_overrides: dict | None = None,
                     verification_config: str | None = None,
                     containment_observed: dict | None = None,
                     temperature: float | None = None,
                     context_length: int | None = None,
                     output_limit: int | None = None,
                     prompt_template_hash_override: str | None = None,
                     effective_config: dict | None = None,
                     execution_tier: str | None = None) -> dict:
    """Assemble the reproducibility record for a benchmark run. Fields the
    environment cannot supply stay None — the record never invents values."""
    app_root = Path(__file__).resolve().parent.parent.parent
    prov: dict = {
        "coderaven_version": _read_version(app_root),
        "git": _git_identity(app_root),
        "corpus_version": corpus_version,
        "corpus_hash": corpus_hash,
        "scorer_version": SCORER_VERSION,
        "prompt_template_version": PROMPT_TEMPLATE_VERSION,
        "prompt_template_hash": _prompt_template_hash(),
        "benchmark_kind": kind,
        "provider": provider,
        "model": model,
        "model_digest": None,        # endpoints that report digests fill this
        "model_quantization": None,  # endpoints that report quantization fill this
        "context_length": None,
        "output_limit": None,
        "sampling": None,
        "audit_config_hash": config_hash(ctx.config) if ctx is not None else None,
        "analyzers": _analyzer_inventory(_safe_registry()),
        "containment_tier": containment_tier,
        # CR-119/122: effective execution settings + observed containment.
        # containment_tier records what was REQUESTED; containment_observed
        # records what the execution records SHOW (per analyzer + tests).
        # Fixture/harness execution is labelled "fixture" — never as
        # genuine kernel enforcement.
        "containment_observed": containment_observed,
        "review_profile": review_profile,
        "retrieval_strategy": retrieval_strategy,
        "retrieval_configuration": retrieval_configuration,
        "experimental_overrides": experimental_overrides,
        "verification_config": verification_config,
        "temperature": temperature,
        "effective_config": effective_config,
        # CR-137: honest execution-tier classification derived from trusted
        # execution records (genuine / protocol_fixture / deterministic_only
        # / mixed / not_applicable / unknown) — never a configuration label
        "execution_tier": execution_tier,
        "resources": _resource_info() if ctx is not None else None,
    }
    if provider:
        prov.update(_provider_details(ctx, provider))
    if effective_config:
        if not prov.get("model_digest"):
            prov["model_digest"] = effective_config.get("model_digest")
        if not prov.get("model_quantization"):
            prov["model_quantization"] = effective_config.get(
                "model_quantization")
    if context_length is not None:
        prov["context_length"] = context_length
    if output_limit is not None:
        prov["output_limit"] = output_limit
    if prompt_template_hash_override:
        prov["prompt_template_hash"] = prompt_template_hash_override
    return prov


def _read_version(app_root: Path) -> str | None:
    try:
        return (app_root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _safe_registry():
    try:
        from coderaven.analyzers import registry

        return registry
    except Exception:
        return None


def _prompt_template_hash() -> str | None:
    try:
        from coderaven.agents import roles as _roles

        src = Path(_roles.__file__).read_text(encoding="utf-8")
        return _hash_text(src)
    except Exception:
        return None


def _provider_details(ctx, provider: str) -> dict:
    """Context/output limits and sampling defaults from the provider config
    (values the audit actually uses — never defaults invented here)."""
    details: dict = {}
    try:
        cfg = ctx.manager.providers.get(provider) if hasattr(
            ctx.manager, "providers") else None
        if cfg is not None:
            details["context_length"] = getattr(cfg, "context_length", None)
            details["output_limit"] = getattr(cfg, "max_output_tokens", None)
            details["sampling"] = {
                "temperature": getattr(cfg, "temperature", None),
                "top_p": getattr(cfg, "top_p", None),
                "seed": getattr(cfg, "seed", None),
            }
            details["provider_backend"] = getattr(cfg, "type", None)
    except Exception:
        pass
    return details


def attach_provenance(record: dict, provenance: dict) -> dict:
    record["provenance"] = provenance
    record["reproducible"] = all(
        provenance.get(k) is not None
        for k in ("coderaven_version", "corpus_version", "corpus_hash",
                  "scorer_version"))
    return record


def export_results(ctx, run_record: dict, *, fmt: str = "json") -> Path:
    """Export raw + aggregate benchmark results to the work directory."""
    out_dir = Path(ctx.config.work_dir) / "benchmarks" / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{run_record.get('kind', 'run')}-{run_record.get('run_id', 'adhoc')}"
    if fmt == "json":
        path = out_dir / f"{name}.json"
        path.write_text(json.dumps(run_record, indent=2, default=str),
                        encoding="utf-8")
    elif fmt == "csv":
        import csv

        path = out_dir / f"{name}.csv"
        per_case = (run_record.get("results") or {}).get("per_case", {})
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["case", "status", "detected", "expected",
                             "false_positives", "duplicates", "recall"])
            for case, res in sorted(per_case.items()):
                score = res.get("ai") or res.get("score") or {}
                writer.writerow([case, res.get("status", "?"),
                                 score.get("detected"),
                                 score.get("expected_defects"),
                                 score.get("false_positives"),
                                 score.get("duplicates"),
                                 score.get("recall")])
    else:
        raise ValueError(f"unsupported export format: {fmt!r}")
    return path
