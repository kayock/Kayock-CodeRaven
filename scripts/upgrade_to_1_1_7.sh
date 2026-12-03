#!/usr/bin/env bash
# =============================================================================
# Kayock CodeRaven 1.1.7 — transactional, staged upgrade (Linux)
#
# Replaces the 1.1.6 upgrade script. Fixes CR-B:
#   * verifies OUTER archive checksum AND internal SHA256SUMS.sources manifest
#   * detects the actual archive root (zip may nest a single directory)
#   * confirms ALL database writers have stopped (service stop + fuser/lsof)
#   * stages and QUALIFIES the new source (full regression suite) BEFORE the
#     installed implementation is touched
#   * validates database migrations against a COPY of the live DB
#   * creates a COMPLETE timestamped rollback backup of the installation
#   * uses the APPLICATION VIRTUAL ENVIRONMENT explicitly (never system Python)
#   * removes stale source files (rsync --delete) while preserving operator
#     state: data/, coderaven.yaml, .venv, service definitions
#   * verifies service startup, /api/health, installed VERSION, dashboard
#   * on ANY failure: automatically restores the previous installation and
#     exits nonzero with operator-facing diagnostics
#
# Usage:
#   ./scripts/upgrade_to_1_1_7.sh <target-install-dir> [--archive <zip-or-dir>]
#       [--health-url http://127.0.0.1:8420] [--skip-tests]
#
# Operator state preserved verbatim: data/ (databases, repositories,
# snapshots, jobs, findings, audit history), coderaven.yaml (provider
# settings), .venv, systemd user units.
# =============================================================================
set -uo pipefail

TARGET=""
ARCHIVE=""
HEALTH_URL="${CODERAVEN_HEALTH_URL:-http://127.0.0.1:8420}"
SKIP_TESTS=0
EXPECT_VERSION="$(cat "$(dirname "$0")/../VERSION" 2>/dev/null || echo "")"

say()  { echo "[upgrade] $*"; }
fail() { echo "[upgrade] ERROR: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --archive)    ARCHIVE="$2"; shift 2 ;;
    --health-url) HEALTH_URL="$2"; shift 2 ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    *)            if [ -z "$TARGET" ]; then TARGET="$1"; else fail "unexpected argument: $1"; fi; shift ;;
  esac
done
[ -n "$TARGET" ] || fail "usage: upgrade_to_1_1_7.sh <target-install-dir> [--archive <zip-or-dir>]"
TARGET="$(cd "$TARGET" && pwd)" || fail "target directory not found"
[ -f "$TARGET/coderaven/main.py" ] || fail "$TARGET does not look like a CodeRaven installation (coderaven/main.py missing). For a fresh install use scripts/install.sh."

STAMP="$(date +%Y%m%d-%H%M%S)"
WORK="$(mktemp -d /tmp/coderaven-upgrade-${STAMP}.XXXXXXXX)"
BACKUP="$TARGET/../coderaven-backup-${STAMP}"
[ -e "$BACKUP" ] && BACKUP="${BACKUP}-$$"
cleanup() { [ -d "$WORK" ] && rm -rf "$WORK"; }
trap cleanup EXIT

log() { echo "$@" >> "$WORK/upgrade.log" 2>&1 || true; }
diagnose() {
  echo "--------------------------------------------------------------"
  echo "[upgrade] upgrade.log tail (diagnostics):"
  tail -n 30 "$WORK/upgrade.log" 2>/dev/null || true
  echo "--------------------------------------------------------------"
}

restore_previous() {
  say "restoring previous installation from $BACKUP ..."
  # .venv excluded: the current venv stays (its packages were refreshed from
  # requirements.txt, which the previous source also satisfies); everything
  # else — code, data/, coderaven.yaml — returns to the backup state.
  rsync -a --delete "$BACKUP/" "$TARGET/" --exclude '.venv'
  say "previous installation restored."
  # restart the OLD service so the operator is not left with a stopped app
  if command -v systemctl >/dev/null 2>&1 && systemctl --user list-unit-files 2>/dev/null | grep -qi coderaven; then
    systemctl --user start kayock-coderaven.service 2>/dev/null || true
  fi
  return 0
}

on_failure() {
  diagnose
  restore_previous
  echo "[upgrade] UPGRADE FAILED — previous installation restored. Exit 1." >&2
  exit 1
}

# =============================================================================
# 1. source preparation: archive extraction, integrity, archive-root detection
# =============================================================================
say "step 1/8 — prepare and verify source"
if [ -n "$ARCHIVE" ]; then
  if [ -f "$ARCHIVE" ] && [[ "$ARCHIVE" == *.zip ]]; then
    if [ -f "$(dirname "$ARCHIVE")/SHA256SUMS" ]; then
      ( cd "$(dirname "$ARCHIVE")" && sha256sum -c "SHA256SUMS" ) \
        || fail "outer archive checksum mismatch: $ARCHIVE"
      say "outer SHA256 verified: $(basename "$ARCHIVE")"
    else
      say "WARNING: no outer SHA256SUMS next to the archive — continuing (inner manifest still verified)"
    fi
    mkdir -p "$WORK/extract"
    unzip -q "$ARCHIVE" -d "$WORK/extract" || fail "archive extraction failed"
    SRC_ROOT=""
    for d in "$WORK/extract" "$WORK/extract"/*/; do
      [ -f "$d/coderaven/main.py" ] && [ -f "$d/VERSION" ] && SRC_ROOT="$(cd "$d" && pwd)" && break
    done
    [ -n "$SRC_ROOT" ] || fail "archive root not detected: no coderaven/main.py + VERSION in the archive"
    say "archive root detected: ${SRC_ROOT#$WORK/extract/}"
  elif [ -d "$ARCHIVE" ]; then
    SRC_ROOT="$(cd "$ARCHIVE" && pwd)"
    [ -f "$SRC_ROOT/coderaven/main.py" ] || fail "--archive directory has no coderaven/main.py"
  else
    fail "--archive must be a .zip file or an extracted directory"
  fi
else
  SRC_ROOT="$(cd "$(dirname "$0")/.." && pwd)"   # script lives in the release tree
  [ -f "$SRC_ROOT/coderaven/main.py" ] || fail "cannot locate release source next to the script"
fi

[ -f "$SRC_ROOT/SHA256SUMS.sources" ] || fail "internal manifest SHA256SUMS.sources missing from source"
( cd "$SRC_ROOT" && sha256sum -c SHA256SUMS.sources --quiet ) \
  || fail "internal checksum verification FAILED — source tree is corrupt or incomplete"
say "internal manifest verified: $(grep -c . "$SRC_ROOT/SHA256SUMS.sources") files OK"
SRC_VERSION="$(cat "$SRC_ROOT/VERSION")"
[ "$SRC_VERSION" = "$EXPECT_VERSION" ] || fail "source VERSION ($SRC_VERSION) does not match release script ($EXPECT_VERSION)"

# =============================================================================
# 2. stop the application and confirm NO database writers remain
# =============================================================================
say "step 2/8 — stop services and database writers"
DB_PATH="$TARGET/data/coderaven.db"
if [ -f "$DB_PATH" ]; then
  say "database: $DB_PATH"
else
  say "WARNING: no database at $DB_PATH (fresh install or custom CODERAVEN_DATABASE__PATH)"
fi

stop_service() {
  if command -v systemctl >/dev/null 2>&1; then
    local units
    units="$(systemctl --user list-unit-files 2>/dev/null | grep -i coderaven | awk '{print $1}' || true)"
    for u in $units; do
      say "stopping systemd user unit: $u"
      systemctl --user stop "$u" || true
    done
  fi
  # any stray CodeRaven processes (manual runs, uvicorn, tests) — SIGTERM then wait
  local pids
  pids="$(pgrep -f 'coderaven.main|coderaven\.api|uvicorn.*coderaven' 2>/dev/null | grep -v "^$$\$" || true)"
  if [ -n "$pids" ]; then
    say "stopping CodeRaven processes: $pids"
    kill $pids 2>/dev/null || true
    for _ in $(seq 1 20); do
      pids="$(pgrep -f 'coderaven.main|coderaven\.api|uvicorn.*coderaven' 2>/dev/null | grep -v "^$$\$" || true)"
      [ -z "$pids" ] && break
      sleep 0.5
    done
    pids="$(pgrep -f 'coderaven.main|coderaven\.api|uvicorn.*coderaven' 2>/dev/null | grep -v "^$$\$" || true)"
    [ -n "$pids" ] && { say "force-stopping remaining processes: $pids"; kill -9 $pids 2>/dev/null || true; sleep 1; }
  fi
}
stop_service

if [ -f "$DB_PATH" ]; then
  for _ in $(seq 1 30); do
    WRITERS=""
    if command -v fuser >/dev/null 2>&1; then
      WRITERS="$(fuser "$DB_PATH" 2>/dev/null || true)"
    elif command -v lsof >/dev/null 2>&1; then
      WRITERS="$(lsof -t "$DB_PATH" 2>/dev/null || true)"
    fi
    [ -z "$WRITERS" ] && break
    say "waiting for database writers to exit: $WRITERS"
    sleep 1
  done
  if [ -n "${WRITERS:-}" ]; then
    echo "[upgrade] ERROR: database still in use by PIDs: $WRITERS — refusing to upgrade with live writers." >&2
    on_failure
  fi
  say "confirmed: no database writers remain."
fi

# =============================================================================
# 3. complete timestamped rollback backup (application state, NOT .venv)
# =============================================================================
say "step 3/8 — rollback backup -> $BACKUP"
mkdir -p "$BACKUP"
rsync -a "$TARGET/" "$BACKUP/" \
      --exclude '.venv' \
  || { echo "[upgrade] ERROR: backup failed — aborting before any change." >&2; exit 1; }
du -sh "$BACKUP" | awk '{print "[upgrade] backup size: "$1" (.venv excluded — recreated from requirements.txt if rollback needs a rebuild)"}'

# =============================================================================
# 4. stage + qualify the NEW source (installed implementation untouched)
# =============================================================================
say "step 4/8 — qualify staged source (installed implementation untouched)"
VENV_PY="$TARGET/.venv/bin/python"
[ -x "$VENV_PY" ] || fail "application virtual environment not found at $TARGET/.venv — refusing to use system Python"
mkdir -p "$WORK/stage"
rsync -a "$SRC_ROOT/" "$WORK/stage/" --exclude '.git' --exclude 'data' --exclude '.venv' --exclude 'coderaven.yaml'
# staged tree uses the application's own venv (same interpreter, no system python)
mkdir -p "$WORK/stage/.venv/bin"
ln -sf "$VENV_PY" "$WORK/stage/.venv/bin/python"
for t in pytest pip ruff bandit radon vulture; do
  [ -x "$TARGET/.venv/bin/$t" ] && ln -sf "$TARGET/.venv/bin/$t" "$WORK/stage/.venv/bin/$t"
done
if [ "$SKIP_TESTS" -eq 1 ]; then
  say "WARNING: --skip-tests given — qualification limited to import checks"
  ( cd "$WORK/stage" && CODERAVEN_CONFIG="$WORK/empty-cfg.yaml" "$VENV_PY" -c "import coderaven.main" ) \
    || on_failure
else
  cat > "$WORK/empty-cfg.yaml" <<'YAML'
server:
  host: "127.0.0.1"
  port: 18999
providers: []
testing:
  sandbox: "host"
  allow_weak_sandbox: true
YAML
  say "running full regression suite in the staging tree (this takes a couple of minutes)..."
  ( cd "$WORK/stage" \
      && PATH="$WORK/stage/.venv/bin:$TARGET/.venv/bin:$PATH" \
         CODERAVEN_CONFIG="$WORK/empty-cfg.yaml" \
         "$VENV_PY" -m pytest tests/ -q -p no:cacheprovider ) >> "$WORK/upgrade.log" 2>&1 \
    || { echo "[upgrade] ERROR: staged-source qualification FAILED — see upgrade.log" >&2; on_failure; }
  say "staged-source qualification PASSED."
fi

# =============================================================================
# 5. validate database migrations against a COPY (never the live DB)
# =============================================================================
say "step 5/8 — validate database migrations (on a copy)"
if [ -f "$DB_PATH" ]; then
  mkdir -p "$WORK/dbcheck"
  cp "$DB_PATH" "$WORK/dbcheck/coderaven.db"
  cp "$DB_PATH"-wal "$WORK/dbcheck/" 2>/dev/null || true
  cp "$DB_PATH"-shm "$WORK/dbcheck/" 2>/dev/null || true
  ( cd "$WORK/stage" && CODERAVEN_DATABASE__PATH="$WORK/dbcheck/coderaven.db" \
      "$VENV_PY" -c "
from coderaven.db.database import Database, MIGRATIONS
db = Database('$WORK/dbcheck/coderaven.db')
v = db.query_one('SELECT MAX(version) AS v FROM schema_version')['v']
assert v == MIGRATIONS[-1][0], f'migration validation failed: schema {v} != {MIGRATIONS[-1][0]}'
db.close()
print('migration validation OK: schema_version', v)" ) >> "$WORK/upgrade.log" 2>&1 \
    || { echo "[upgrade] ERROR: database migration validation FAILED on the DB copy — see upgrade.log" >&2; on_failure; }
  say "migrations validated against a copy of the live database."
else
  say "no existing database — migrations will initialize on first startup."
fi

# =============================================================================
# 6. apply: staged source over the install; stale files removed; state kept
# =============================================================================
say "step 6/8 — apply new source (operator state preserved)"
rsync -a --delete "$WORK/stage/" "$TARGET/" \
      --exclude '.venv' --exclude 'data/' --exclude 'coderaven.yaml' \
  || on_failure
say "stale source files removed; data/, coderaven.yaml and .venv untouched."
"$VENV_PY" -m pip install -q -r "$TARGET/requirements.txt" -r "$TARGET/requirements-dev.txt" \
  || on_failure
INSTALLED_VERSION="$(cat "$TARGET/VERSION")"
[ "$INSTALLED_VERSION" = "$EXPECT_VERSION" ] || on_failure
say "installed VERSION: $INSTALLED_VERSION"

# =============================================================================
# 7. verify: migrations at startup, service health, dashboard availability
# =============================================================================
say "step 7/8 — start and verify"
if command -v systemctl >/dev/null 2>&1 && systemctl --user list-unit-files 2>/dev/null | grep -qi coderaven; then
  systemctl --user start kayock-coderaven.service || true
else
  say "no systemd user unit found — assuming the operator starts the app manually"
fi
HEALTH_OK=0
for _ in $(seq 1 60); do
  BODY="$(curl -sf --max-time 3 "$HEALTH_URL/api/health" 2>/dev/null)" && {
    echo "$BODY" | grep -q "\"version\"" && { HEALTH_OK=1; break; }
  }
  sleep 1
done
if [ "$HEALTH_OK" -ne 1 ]; then
  echo "[upgrade] ERROR: application health check failed at $HEALTH_URL/api/health after 60s" >&2
  on_failure
fi
echo "$BODY" | grep -q "\"version\": *\"$EXPECT_VERSION\"" \
  || { echo "[upgrade] ERROR: health endpoint reports $(echo "$BODY" | head -c 200); expected version $EXPECT_VERSION" >&2; on_failure; }
say "health OK: $BODY"
DASH_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$HEALTH_URL/" 2>/dev/null || echo 000)"
[ "$DASH_CODE" = "200" ] || { echo "[upgrade] ERROR: dashboard not reachable at $HEALTH_URL/ (HTTP $DASH_CODE)" >&2; on_failure; }
say "dashboard reachable (HTTP 200)."
# final migration confirmation against the LIVE database
( cd "$TARGET" && CODERAVEN_DATABASE__PATH="$DB_PATH" "$VENV_PY" -c "
from coderaven.db.database import Database, MIGRATIONS
db = Database('$DB_PATH')
v = db.query_one('SELECT MAX(version) AS v FROM schema_version')['v']
assert v == MIGRATIONS[-1][0], f'live schema {v} != {MIGRATIONS[-1][0]}'
db.close()
print('live schema_version', v)" ) >> "$WORK/upgrade.log" 2>&1 || on_failure

# =============================================================================
# 8. done
# =============================================================================
say "step 8/8 — complete"
say "rollback backup kept at: $BACKUP (delete it once you are satisfied)"
say "UPGRADE TO $EXPECT_VERSION SUCCEEDED"
exit 0
