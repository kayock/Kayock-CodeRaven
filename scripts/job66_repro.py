#!/usr/bin/env python3
"""Job 66 production-path reproduction (bounded).

Drives the REAL orchestrator, ContextBuilder, work-queue and budget-gate
chain (coderaven.agents.orchestrator.AgentOrchestrator.run_role) under the
Job 66 conditions:

  - request timeout 600 s, generation budget 4096 tokens,
  - assumed generation throughput 8 tok/s, margin 90 s,
  - context capacity 32768 (item budget derived from it),
  - a Kayock-Voice-like repository (adapter.py / server.py /
    verify_package.py, ~2000 / 800 / 300 lines),
  - full audit specialist role (logic_reviewer) over the whole queue.

A fixture agent records every analyze_batch call (provider submission
boundary) — the loop under reproduction happens BEFORE any submission, so
asserting ``inference_calls == 0`` proves the pre-submission defect. The
run is bounded: a watchdog cancels the CancelToken after --deadline seconds
or when published events exceed --max-events, whichever comes first.

Usage: job66_repro.py --phase before|after --deadline 45 --out evidence.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def make_workspace() -> Path:
    ws = Path(tempfile.mkdtemp(prefix="job66-"))
    os.environ.update(
        CODERAVEN_CONFIG=str(ws / "c.yaml"),
        CODERAVEN_DATA_DIR=str(ws / "d"),
        CODERAVEN_REPOS_DIR=str(ws / "r"),
        CODERAVEN_WORK_DIR=str(ws / "w"),
        CODERAVEN_DATABASE__PATH=str(ws / "d" / "t.db"),
    )
    (ws / "c.yaml").write_text(
        'server:\n  host: "127.0.0.1"\n  port: 18991\nproviders: []\n'
        'testing:\n  sandbox: "host"\n  allow_weak_sandbox: true\n',
        encoding="utf-8")
    return ws


def build_repo(ctx) -> tuple[int, int, list[str]]:
    """Kayock-Voice-like repository: real-shaped Python files."""
    src = Path(ctx.config.repos_dir).parent / "job66-src"
    (src / "app").mkdir(parents=True, exist_ok=True)
    adapter = []
    adapter.append("class VoiceAdapter:\n")
    adapter.append('    """Streaming voice adapter (Kayock Voice)."""\n\n')
    adapter.append("    def __init__(self, config):\n")
    adapter.append("        self.config = config\n")
    adapter.append("        self._streams = {}\n\n")
    for i in range(2000):
        adapter.append(
            f"    def handle_frame_{i}(self, packet):\n"
            f"        payload = packet.get('pcm', b'')\n"
            f"        if not payload:\n"
            f"            return None\n"
            f"        stream = self._streams.setdefault(packet['sid'], [])\n"
            f"        stream.append(self._transform(payload, {i}))\n"
            f"        return len(stream)\n\n")
    (src / "app" / "adapter.py").write_text("".join(adapter), encoding="utf-8")
    server = []
    for i in range(800):
        server.append(
            f"def endpoint_{i}(request):\n"
            f"    body = request.json()\n"
            f"    return {{'ok': True, 'n': {i}, 'echo': body.get('x')}}\n\n")
    (src / "app" / "server.py").write_text("".join(server), encoding="utf-8")
    verify = []
    for i in range(300):
        verify.append(f"def check_{i}():\n    return ({i} * 7) % 13 == 5\n\n")
    (src / "verify_package.py").write_text("".join(verify), encoding="utf-8")
    rid = ctx.db.insert("repositories", {
        "name": "kayock-voice", "source_type": "local",
        "local_path": str(src), "created_at": time.time(),
        "updated_at": time.time()})
    snap = ctx.snapshots.create(rid, label="job66")
    paths = ["app/adapter.py", "app/server.py", "verify_package.py"]
    return rid, snap, paths


def production_preamble(approx_tokens: int = 1287) -> str:
    """Production-shaped fixed instruction preamble.

    In Job 66 the fixed overhead assembled into EVERY batch (sequential
    specialist evidence brief + repository standards + dependency manifests)
    estimated ~1287 tokens, so the minimum possible assembled request was
    ~1327 tokens while the clamped effective budget was 1200 — nothing
    could ever fit. This text reproduces that size through the same
    run_role -> assemble_group -> estimate -> submission-gate chain."""
    lines = ["You are the logic reviewer for a full repository audit.",
            "Respond ONLY with the required JSON schema.", ""]
    line = ("Inspect each delivered source range for control-flow defects, "
            "error-handling gaps, resource leaks and contract violations. "
            "Ground every finding in the delivered line range. ")
    while sum(len(x) + 1 for x in lines) < approx_tokens * 4:
        lines.append(line)
    return "\n".join(lines)


class CountingAgent:
    """Fixture agent at the provider submission boundary.

    analyze_batch records each submission attempt; the Job 66 defect
    manifests as ZERO calls while the gate splits forever."""

    def __init__(self, job_id: int):
        self.job_id = job_id
        self.role = type("R", (), {"key": "logic_reviewer",
                                   "title": "Logic"})()
        self.cancelled = False
        self.provider_name = "fixture"
        self.model = "fixture-model"
        self.context_length = 32768
        self.max_output_tokens = 4096      # production generation budget
        self.request_budget_tokens = None
        self.inference_calls = 0
        self.submitted_estimates = []
        self._reports = 0

    def start_run(self):
        pass

    def finish_run(self, status, error=None):
        self.status = status

    def set_system_context(self, *a):
        pass

    async def analyze_batch(self, batch, task):
        self.inference_calls += 1
        self.submitted_estimates.append(batch.estimated_tokens)
        self._reports += 1
        from coderaven.agents.base import BatchReport
        return BatchReport(
            findings=[],
            examined=[{"path": fs.path, "fully_examined": True}
                      for fs in batch.files],
            summary=f"ok report {self._reports}", limitations=[]), {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["before", "after"], required=True)
    ap.add_argument("--deadline", type=float, default=45.0)
    ap.add_argument("--max-events", type=int, default=4000)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    sys.path.insert(0, str(REPO))
    make_workspace()
    from scripts.qualification._stub_bwrap import installed
    inst = installed()
    inst.__enter__()
    from coderaven.api.context import build_context

    ctx = build_context()
    rid, snap, paths = build_repo(ctx)
    orc = ctx.engine_factory().orchestrator
    reserve = float(getattr(orc.cfg, "context_token_reserve", 0.35))
    items = orc.ctx.build_work_items(
        snap, paths, model_context=32768, context_reserve=reserve)
    job_id = ctx.db.insert("jobs", {
        "repo_id": rid, "snapshot_id": snap, "mode": "full_repository_audit",
        "status": "running", "config_json": "{}", "checkpoint_json": "{}",
        "created_at": time.time()})

    agent = CountingAgent(job_id)
    token = __import__("coderaven.core.cancel", fromlist=["CancelToken"]) \
        .CancelToken()

    # event counting shim over the real events bus
    real_publish = orc.events.publish
    ev = {"n": 0, "kinds": {}}
    ev_lock = threading.Lock()

    def counting_publish(job_id_, level, message, **kw):
        with ev_lock:
            ev["n"] += 1
            ev["kinds"][level] = ev["kinds"].get(level, 0) + 1
        return real_publish(job_id_, level, message, **kw)

    orc.events.publish = counting_publish

    patches = []
    watchdog_fired = {"why": None}

    def watchdog():
        t0 = time.monotonic()
        while time.monotonic() - t0 < args.deadline:
            if ev["n"] >= args.max_events:
                watchdog_fired["why"] = f"event cap {args.max_events} reached"
                break
            time.sleep(0.25)
        else:
            watchdog_fired["why"] = f"deadline {args.deadline}s reached"
        token.cancel("reproduction watchdog: bounded test deadline")

    if args.phase == "before":
        # 1.1.9 loops forever — the watchdog must stop it to capture evidence
        wt = threading.Thread(target=watchdog, daemon=True)
        wt.start()

    t0 = time.monotonic()
    try:
        stats = asyncio.run(orc.run_role(
            agent, snap, rid, items, "full repository audit", "review",
            extra_preamble=production_preamble(1287),
            checkpoint_cb=lambda p: patches.append(p),
            cancel_token=token, job_cfg={}))
        run_error = None
    except Exception as exc:
        stats, run_error = {}, repr(exc)
    duration = time.monotonic() - t0
    orc.events.publish = real_publish
    inst.__exit__(None, None, None)

    row = ctx.db.query_one("SELECT progress, status FROM jobs WHERE id = ?",
                           (job_id,))
    evidence = {
        "phase": args.phase,
        "deadline_sec": args.deadline,
        "duration_sec": round(duration, 1),
        "watchdog_reason": watchdog_fired["why"],
        "published_events": ev["n"],
        "event_levels": ev["kinds"],
        "inference_calls": agent.inference_calls,
        "submitted_estimates_head": agent.submitted_estimates[:5],
        "splits_budget_enforced": stats.get("budget_enforced_splits", 0),
        "batches": stats.get("batches", 0),
        "failed_batches": stats.get("failed_batches", 0),
        "deferred_items": len(stats.get("deferred_items", [])),
        "deferred_reasons_head": [d.get("reason", "")[:120]
                                  for d in stats.get("deferred_items", [])[:3]],
        "completed_items": sum(len(p.get("completed_items", []))
                               for p in patches),
        "work_items_total": len(items),
        "job_progress": row["progress"] if row else None,
        "job_status": row["status"] if row else None,
        "run_error": run_error,
        "agent_status": getattr(agent, "status", None),
        "batch_budget": stats.get("batch_budget"),
    }
    out = Path(args.out)
    out.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({k: evidence[k] for k in (
        "phase", "duration_sec", "watchdog_reason", "published_events",
        "inference_calls", "splits_budget_enforced", "batches",
        "deferred_items", "completed_items", "work_items_total",
        "job_progress", "agent_status")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
