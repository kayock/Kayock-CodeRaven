# LIVE QUALIFICATION — Kayock CodeRaven 1.0.10

Reproducible operator instructions for the checks that REQUIRE live
infrastructure. Every import, class, function, configuration field, script
and API route below is VERIFIED against source (`tests/test_cr_repairs8.py`,
`tests/test_cr_repairs9.py`, `tests/test_cr_repairs10.py`). Executable
qualification scripts live in `scripts/qualification/`:

| Script | Scope | Station 2026-11-30 |
|---|---|---|
| `scripts/qualification/local_checks.py` | analyzer status accuracy, snapshot immutability, analyzer execution authorization, reproduction plan integrity, script syntax | **PASS** (5/5) |
| `scripts/qualification/package_readiness.py <release.zip> [SHA256SUMS]` | clean extraction, ALL source checksums (zero failures — CR-085), outer checksum, version consistency, app startup | executed at packaging |
| `scripts/qualification/live_checks.py inference --endpoint URL --provider-type TYPE --model ID` | genuine inference (exact `QUALIFICATION-OK`, CR-093) | **PASS** on Station (`qwen2.5:3b` @ 127.0.0.1:11434) |
| `scripts/qualification/live_checks.py containment` | strong containment through the PRODUCTION sandboxes (CR-092) | **PASS** on Station (bubblewrap 0.11.1) |

Prerequisites (one-time, on the operator host):

```bash
pip install -r requirements.txt        # or: pip install -e .
sudo apt install bubblewrap            # strong containment (CR-001/080/086)
# any local model server (no credentials, no paid APIs), e.g.:
ollama serve && ollama pull qwen2.5-coder:7b
```

---

## 1. Genuine model discovery and inference

The check REQUIRES an explicitly supplied local endpoint, provider type and
model identifier — none is hardcoded, no credentials or paid APIs are used.
CR-090 note: the 1.0.8 draft called APIs that do not exist
(get_usable_model, positional chat) and reported PASS without validating
the response; the corrected script uses the VERIFIED production interfaces:

```bash
python scripts/qualification/live_checks.py inference \
    --endpoint http://127.0.0.1:11434 \
    --provider-type ollama \
    --model qwen2.5-coder:7b
```

(or `QUAL_ENDPOINT` / `QUAL_PROVIDER_TYPE` / `QUAL_MODEL`). Verified
production interfaces used, in order:

1. `AIProviderConfig(name=..., type=..., base_url=..., default_model=...,
   enabled=True)` — the operator's explicit endpoint IS the configuration
   act; configured `context_length`, `temperature`, `timeout` and
   `max_tokens_per_call` are preserved, never overridden.
2. `ProviderManager.has_usable_model()` — a CONFIGURATION-only gate; it
   does not establish availability (documented as such).
3. `ProviderManager.verify_endpoint_model("qual-live", model)` — GENUINE
   discovery (native ollama: GET /api/tags; openai_compatible:
   /v1/models) + model-existence verification. `model_not_offered`,
   `empty_inventory` and `discovery_failed` are distinct outcomes; only
   `model_verified` proceeds.
4. `manager.inference_context(job_key="qual:live", provider="qual-live",
   model=..., scope="audit")` — the job-scoped authorization context.
5. `manager.chat("qual-live", messages, model, temperature=0.0,
   max_tokens=16, expected_job_key="qual:live")` — the REAL completion.
   The mandatory request identity (`expected_job_key`, CR-060) is
   REQUIRED: a job-scoped authorization refuses requests that omit it.
6. Response validation: non-empty content, response model identity ==
   requested model, provider identity, then honest reporting of the
   actual model identity, response, latency, token usage (provider-reported
   or disclosed estimates) and remaining configured daily budget from the
   production token ledger.

Classification: connect/timeout failures → PENDING (infrastructure
absent, NOT executed); model-not-offered, empty inventory, HTTP errors,
authorization refusals, invalid responses → FAIL (application/config
error). The regression suite drives this exact completion path against a
real local protocol-fixture endpoint (tests/test_cr_repairs9.py) — fixture
inference is never substituted for the live check itself.

OpenAI-compatible alternative: `--provider-type openai_compatible` with
the `/v1` suffix on the endpoint.

## 2. Full audit of a controlled repository with known defects

```bash
python - <<'PY'
from coderaven.benchmarks.corpus import generate_corpus
path = generate_corpus()                                   # seeds the corpus
print("corpus at", path)
PY
# then, through the real API/UI:
#   POST /api/repos                      (register the seeded corpus repo)
#   POST /api/repos/{repo_id}/snapshots  (snapshot it)
#   POST /api/audits                     (mode: quick_review; analyzers: ruff, bandit)
```

PASS criteria: the audit completes with per-role evidence (no aggregate
fallback); analyzer findings re-established by a trusted-harness rule on
the exact path/range may verify (CR-079 claim binding); everything else
stays suspected/disputed/requires_human_review; reproduction plans execute
under the frozen isolation tier (CR-080).

## 3. Clean-repository false-positive testing

Use a DELIBERATELY CONSTRUCTED clean fixture — never assume an arbitrary
public repository is defect-free:

```bash
python - <<'PY'
import tempfile
from pathlib import Path
root = Path(tempfile.mkdtemp(prefix="qual-clean-repo-"))
(root / "app.py").write_text(
    "import sqlite3\n\n\n"
    "def find_user(conn, username):\n"          # parameterized: no SQL injection
    "    cur = conn.cursor()\n"
    "    cur.execute('SELECT * FROM users WHERE name = ?', (username,))\n"
    "    return cur.fetchone()\n\n\n"
    "def divide(a, b):\n"
    "    if b == 0:\n"                          # guarded: no ZeroDivisionError
    "        raise ValueError('division by zero')\n"
    "    return a / b\n")
print(root)
PY
# register + audit the printed path as in §2 (POST /api/repos → snapshots → audits)
```

PASS criteria: zero false-positive `verified_defect` entries; any analyzer
noise stays suspected/disputed/inconclusive; the strict scorer reports
0 false positives against the empty ground truth.

## 4. Large-file inspection and coverage validation

CodeRaven's indexer EXCLUDES files larger than `indexing.max_file_size`
(default `2_000_000` bytes, `coderaven/config.py`), so a >2 MB file would
silently never be audited. Two compliant options:

- **Preferred — context-challenge file:** audit a ~1.5 MB source file
  (below the limit, large enough to force many chunks), and verify the
  coverage matrix shows no skipped mandatory chunks:

  ```bash
  python - <<'PY'
  import tempfile
  from pathlib import Path
  root = Path(tempfile.mkdtemp(prefix="qual-large-file-"))
  body = "\n".join(
      f"def generated_function_{i}(a, b):\n    return a + b - {i}\n"
      for i in range(30000))
  (root / "large_module.py").write_text(body)
  print(root, (root / "large_module.py").stat().st_size, "bytes")
  PY
  ```

- **Explicit temporary authorization:** raise the indexing limit for this
  run only, in `config.yaml`, and restore it afterwards:

  ```yaml
  indexing:
    max_file_size: 20000000    # TEMPORARY authorization for this qualification run
  ```

  Record the authorization (who, when, restored) with the qualification
  results. Do NOT leave the raised limit in the shipped default config.

## 5. Pause, resume and cancellation

```bash
# start a full audit, then (verified routes, coderaven/api/routes_audits.py):
curl -X POST http://127.0.0.1:8000/api/audits/{job_id}/pause
curl -X POST http://127.0.0.1:8000/api/audits/{job_id}/resume
curl -X POST http://127.0.0.1:8000/api/audits/{job_id}/cancel    # on a second run
```

PASS criteria: durable work-queue resumes exactly at each role's
acknowledged chunk; cancelled runs close agent-run records honestly
(CR-040/051/053).

## 6. Strong containment through the production sandboxes

CR-091 note: the 1.0.8 draft built a SEPARATE bwrap command, never tested
whether the read-only snapshot could be modified, and its network test
could report NET-DOWN merely because `ip` was unavailable. The corrected
check `python scripts/qualification/live_checks.py containment` exercises
the PRODUCTION sandbox functions and reports PENDING unless a REAL
bubblewrap is present (a test stub or missing binary fails closed — weak
containment or host execution never claims strong containment passed):

- production test-runner sandbox: `coderaven.testing.sandbox.run_sandboxed`
- production analyzer sandbox:
  `coderaven.testing.sandbox.run_analyzer_command(containment="bwrap")`

Probes executed (all through those functions, never a hand-built command):

1. A harmless confidential host sentinel OUTSIDE every permitted workspace
   must be INVISIBLE to sandboxed processes (runner AND analyzer).
2. The analyzed snapshot (the analyzer sandbox cwd) is bound READ-ONLY —
   writing into it must FAIL; the execution-owned scratch directory
   (TMPDIR) must remain writable (CR-087 guarantees, verified at runtime).
3. Network restriction is probed with a controlled LOCAL connection to a
   socket the script opens — no `ip`-executable dependency: connect must
   be BLOCKED under containment.
4. Process cleanup on timeout: a sleeping probe is killed at the deadline
   (exit 124/-9 with `kill_reason=timeout`) and the whole process group is
   killed (production `process_group_killed` metadata).

The actual containment tier is reported (`sandbox_level`, tier
resolution). PASS requires ALL probes on the strong tier with a real
kernel-enforced bubblewrap; anything less stays PENDING (exit 3).

## 7. Genuine benchmark execution with an authorized local model

```bash
python - <<'PY'
from coderaven.benchmarks.corpus import generate_corpus
print(generate_corpus())     # seeded corpus incl. ground-truth manifest
PY
# POST /api/benchmarks/run with the seeded corpus and the §1 provider
```

**Ground-truth isolation (required):** the corpus `manifest.json` (the
ground truth) must NEVER be exposed to the reviewing agents — it is
excluded from the staged audit repository by CR-019 holdout isolation, and
no agent prompt may reference corpus manifest paths or expected defects.
The strict scorer (CR-004) reads it only AFTER the run.

PASS criteria: the AI track produces actual detections/misses scored by
the strict scorer; results are reported with their real numbers — an
incomplete track is never reported as complete (CR-019).

**Benchmark reporting clarification (CR-090 cycle):** the historical 0.4
deterministic recall is a HISTORICAL measurement taken before analyzer
containment was enforced — it is NOT a validated measurement of 1.0.8 or
1.0.9 under strong containment, and no claim is made that it applies
unchanged. The current contained benchmark is UNVERIFIED until executed
successfully here; unavailable analyzers (honest `unavailable` under
CR-086) are distinguished from executed analyzers that missed seeded
defects.

## 8. Patch proposal and verification through the real interface

```bash
# from the UI, against the §1 live provider:
#   propose a repair for a verified finding
#   review → approve → apply
#   run a targeted verification audit on the working copy
```

PASS criteria: proposal validation hash binds text/targets/operations/
snapshot at proposal time (CR-076); application verifies complete
before/after manifests (CR-075); rejected/stale patches cannot apply.

---

## Recording results

For each check record: date, operator, command, exact output summary, and
PASS/FAIL/PENDING. A check without recorded output is NOT passed; a check
whose infrastructure is absent stays PENDING (exit 3 from
`live_checks.py`). Update `docs/RELEASE_QUALIFICATION_REPORT.md`'s matrix
only with actually executed evidence, keeping package readiness, static
qualification, functional qualification and production qualification
separate. Do not override negative machine verdicts.

**Status for the 1.0.9 release:** local checks and package readiness
PASSED via `scripts/qualification/local_checks.py` and
`package_readiness.py` (executed during packaging); the corrected
qualification script's completion path is regression-verified end-to-end
against a protocol fixture (tests/test_cr_repairs9.py). §1 and §6 (genuine
live inference, kernel-enforced containment) and §7 (live benchmark under
containment) remain PENDING — never claimed as passed.
