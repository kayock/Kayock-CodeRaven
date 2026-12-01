# INSTALL_AND_UPGRADE.md

Linux-only for this product line. Windows scripts may exist in tree; **do not use them** for Kayock Station/Portable.

## Fresh install (from GitHub)

```bash
git clone https://github.com/kayock/Kayock-CodeRaven.git
cd Kayock-CodeRaven
git checkout main   # 1.1.5 handoff commit; see GitHub tags v1.1.5 for the pre-handoff release
./scripts/install.sh
```

`scripts/install.sh` creates `.venv`, installs `requirements.txt`, and the `coderaven` CLI.

Alternatively:

```bash
python3.12 -m venv .venv   # 3.11+ required; 3.12 recommended
source .venv/bin/activate
pip install -r requirements.txt
python -m coderaven.main   # http://127.0.0.1:8420
```

Copy an example provider config to `coderaven.yaml` (gitignored). See `SANITIZED_RUNTIME_CONFIGURATION.md`. Never commit `coderaven.yaml`, `.env`, or `data/`.

## Inference backends (operator hardware)

- **Ollama** on the inference host: `ollama serve`, port 11434. Models already present on Portable must be reused; do not pull replacements unless the operator asks.
- **llama.cpp** `llama-server` for Bryce only, port **11435** (8080 may be occupied by other lab software). Required flags from this install: `-c 32768 --timeout 600 --sleep-idle-seconds 120 --no-jinja`. `-ngl 0` is the measured CPU path; GPU offload needs operator approval.
- Point `trusted_lan_endpoints` at that host. Station Ollama should stay `enabled: false` if it is not the intended backend.

## Upgrade from an installed 1.1.5 tree

1. Stop `kayock-coderaven.service` (user systemd) so the DB is idle.  
2. `git fetch origin && git log HEAD..origin/main` — review.  
3. `git merge --ff-only origin/main` (or reset to the handoff tag/SHA the operator chose).  
4. `pip install -r requirements.txt` inside `.venv`.  
5. Do **not** delete `data/` (jobs, snapshots, findings). Migrations run on startup (`coderaven/db/database.py`).  
6. Do **not** replace Ollama blobs or the llama.cpp binary as part of a CodeRaven git pull.  
7. Start the service; `curl -s http://127.0.0.1:8420/api/health` should show `version: 1.1.5` until the version constant is bumped.

Interrupted jobs: recovery should finalize `cancelling` and re-queue only interrupted running jobs (`coderaven/core/jobs.py`). Confirm with `GET /api/audits/active`.

## Release zip

```bash
python scripts/package_release.py . 1.1.5
```

Produces `../Kayock-CodeRaven-1.1.5.zip` and `../SHA256SUMS`. Inner `SHA256SUMS.sources` must verify with zero failures. This zip excludes `data/`, `.venv`, `coderaven.yaml`.

## Analyzers

Optional CLIs: ruff, bandit, semgrep, gitleaks, radon, vulture, pip-audit, osv-scanner, etc. Missing tools must remain `unavailable` with an install hint (job 65 gitleaks). Do not fail the whole audit.

Tests run in `bwrap` when available (`testing.sandbox: bwrap`).

## What not to do

- Do not format or repartition disks; do not copy models off T7 “to tidy up.”
- Do not publish `data/coderaven.db` or job JSON that contains private source snippets to public GitHub.
- Do not enable Station Ollama as a fallback.
- Do not lower `context_length` below 32768 or `timeout` below 600 in yaml as a “performance fix.”
