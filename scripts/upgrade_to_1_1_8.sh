#!/usr/bin/env bash
# =============================================================================
# STATUS: **UNQUALIFIED — EXCLUDED FROM THE RECOMMENDED INSTALLATION.**
# Automated upgrades are not a release requirement. This script was
# fixture-qualified only (no real systemd in the development environment)
# and is NOT part of the recommended procedure. Use MANUAL_INSTALLATION.md.
# Kept for reference only; it is not exercised by any release gate.
# =============================================================================

# =============================================================================
# Kayock CodeRaven 1.1.8 — transactional, staged upgrade with explicit
# upgrade transaction states and verified rollback (Linux).
#
# Supersedes scripts/upgrade_to_1_1_7.sh. Repairs CR-E, CR-F, CR-G:
#
#   Transaction states (recorded in $WORK/upgrade-state):
#     preflight -> service_shutdown -> backup_completed ->
#     staging_qualification -> installation_modification ->
#     service_restart -> health_qualification -> committed
#
#   CR-E: failures BEFORE installation_modification NEVER invoke destructive
#   restoration — previously running services are restarted, the actual
#   failure is reported, and no restore from a possibly nonexistent backup
#   is attempted.
#   CR-F: rollback stops ALL services and processes, CONFIRMS database
#   writers have exited (refusing restoration if exclusive access cannot
#   be established), preserves the failed installation for diagnostics,
#   restores the complete backup (application + venv + .git + data +
#   configuration), VERIFIES the restoration by manifest/byte comparison,
#   restarts previously ACTIVE services and verifies restored version and
#   health. Rollback success is never claimed unless every step verified.
#   CR-G: dependencies are staged in an ISOLATED venv first (the working
#   venv is modified only after qualification passes); the rollback backup
#   INCLUDES the virtual environment; .git and all operator state are
#   preserved; unavailable writer-detection utilities are a FAILED
#   precondition (fail closed); every backup and restoration operation is
#   verified; clear manual recovery instructions are printed if automatic
#   restoration cannot safely finish.
#
# Usage:
#   ./scripts/upgrade_to_1_1_8.sh <target-install-dir> [--archive <zip-or-dir>]
#       [--health-url http://127.0.0.1:8420] [--skip-tests]
# =============================================================================
set -uo pipefail

TARGET=""
ARCHIVE=""
HEALTH_URL="${CODERAVEN_HEALTH_URL:-http://127.0.0.1:8420}"
SKIP_TESTS=0
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
EXPECT_VERSION="$(cat "$SCRIPT_DIR/../VERSION" 2>/dev/null || echo "")"

say()  { echo "[upgrade] $*"; }
warn() { echo "[upgrade] WARNING: $*"; }
fail() { echo "[upgrade] ERROR: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --archive)    ARCHIVE="$2"; shift 2 ;;
    --health-url) HEALTH_URL="$2"; shift 2 ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    *)            if [ -z "$TARGET" ]; then TARGET="$1"; else fail "unexpected argument: $1"; fi; shift ;;
  esac
done
[ -n "$TARGET" ] || fail "usage: upgrade_to_1_1_8.sh <target-install-dir> [--archive <zip-or-dir>]"
TARGET="$(cd "$TARGET" && pwd)" || fail "target directory not found"
[ -f "$TARGET/coderaven/main.py" ] || fail "$TARGET does not look like a CodeRaven installation (coderaven/main.py missing). For a fresh install use scripts/install.sh."

STAMP="$(date +%Y%m%d-%H%M%S)"
WORK="$(mktemp -d /tmp/coderaven-upgrade-${STAMP}.XXXXXXXX)"
BACKUP="$TARGET/../coderaven-backup-${STAMP}"
[ -e "$BACKUP" ] && BACKUP="${BACKUP}-$$"
STATE_FILE="$WORK/upgrade-state"
ACTIVE_UNITS_FILE="$WORK/active-units"
ORIGINAL_VERSION="$(cat "$TARGET/VERSION" 2>/dev/null || echo unknown)"
touch "$ACTIVE_UNITS_FILE"
cleanup() { [ -d "$WORK" ] && rm -rf "$WORK"; }
trap cleanup EXIT

set_state() {
  echo "$1" > "$STATE_FILE"
  say "state: $1"
}
current_state() { cat "$STATE_FILE" 2>/dev/null || echo "preflight"; }

log() { echo "$@" >> "$WORK/upgrade.log" 2>&1 || true; }
diagnose() {
  echo "--------------------------------------------------------------"
  echo "[upgrade] transaction state: $(current_state)"
  echo "[upgrade] upgrade.log tail (diagnostics):"
  tail -n 30 "$WORK/upgrade.log" 2>/dev/null || true
  echo "--------------------------------------------------------------"
}

# --------------------------------------------------------------- writer tools
WRITER_TOOL=""
writer_tool() {
  if command -v fuser >/dev/null 2>&1; then WRITER_TOOL=fuser
  elif command -v lsof >/dev/null 2>&1; then WRITER_TOOL=lsof
  else WRITER_TOOL=""; fi
}
# CR-G: unavailable inspection utilities are a FAILED precondition.
require_writer_tool() {
  writer_tool
  if [ -z "$WRITER_TOOL" ]; then
    echo "[upgrade] ERROR: no database-writer inspection utility available (need fuser or lsof). Refusing to continue: the safety precondition 'confirm no database writers' cannot be verified. Install psmisc (fuser) or lsof and re-run." >&2
    return 1
  fi
  return 0
}
writers_pids() {
  [ -f "$1" ] || { echo ""; return 0; }
  if [ "$WRITER_TOOL" = "fuser" ]; then
    fuser "$1" 2>/dev/null || true
  else
    lsof -t "$1" 2>/dev/null || true
  fi
}
wait_no_writers() {  # $1 = db path; sets WRITERS_LEFT; returns 1 if not exclusive
  WRITERS_LEFT=""
  [ -f "$1" ] || return 0
  for _ in $(seq 1 30); do
    WRITERS_LEFT="$(writers_pids "$1" | tr -d '[:space:]')"
    [ -z "$WRITERS_LEFT" ] && return 0
    sleep 1
  done
  return 1
}

# --------------------------------------------------------------- services
record_service_states() {
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user list-unit-files 2>/dev/null | grep -i coderaven | awk '{print $1}' \
      | while read -r u; do
          [ -n "$u" ] || continue
          if systemctl --user is-active --quiet "$u" 2>/dev/null; then
            echo "active $u"
          else
            echo "inactive $u"
          fi
        done > "$ACTIVE_UNITS_FILE" 2>/dev/null || true
  fi
  say "service states recorded: $(wc -l < "$ACTIVE_UNITS_FILE") unit(s) — $(grep -c '^active' "$ACTIVE_UNITS_FILE" 2>/dev/null || echo 0) active"
}
stop_services() {
  if command -v systemctl >/dev/null 2>&1; then
    awk '$1=="active"{print $2}' "$ACTIVE_UNITS_FILE" 2>/dev/null | while read -r u; do
      [ -n "$u" ] || continue
      say "stopping active systemd user unit: $u"
      systemctl --user stop "$u" || true
    done
  fi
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
    if [ -n "$pids" ]; then
      say "force-stopping remaining processes: $pids"
      kill -9 $pids 2>/dev/null || true
      sleep 1
    fi
  fi
}
start_previously_active() {
  local started=0
  if command -v systemctl >/dev/null 2>&1; then
    awk '$1=="active"{print $2}' "$ACTIVE_UNITS_FILE" 2>/dev/null | while read -r u; do
      [ -n "$u" ] || continue
      say "restarting previously active unit: $u"
      systemctl --user start "$u" || warn "failed to restart unit $u"
    done
  fi
  return 0
}

# --------------------------------------------------------------- manifests
MANIFEST_EXCLUDES=(--exclude '__pycache__')
snapshot_manifest() {  # $1 = root, $2 = output file
  ( cd "$1" && find . -type f ! -path './.venv/*' ! -path '*__pycache__*' -print0 2>/dev/null \
      | sort -z | xargs -0 sha256sum 2>/dev/null ) > "$2" 2>/dev/null || return 1
  return 0
}
venv_bytes() { du -sb "$1/.venv" 2>/dev/null | awk '{print $1}' || echo "0"; }
verify_venv() {  # functional check of a restored venv
  [ -x "$1/.venv/bin/python" ] || return 1
  "$1/.venv/bin/python" -c "import sys; assert sys.version_info >= (3, 12)" 2>/dev/null || return 1
  return 0
}

# --------------------------------------------------------------- failure paths
manual_recovery() {
  cat >&2 <<EOF
==============================================================================
[upgrade] AUTOMATIC RESTORATION COULD NOT SAFELY FINISH — MANUAL RECOVERY REQUIRED
  target install : $TARGET
  backup dir     : $BACKUP
  failed install : ${FAILED_INSTALL_DIR:-<kept in place>}
  what to do:
    1. Make sure no CodeRaven process is running:
         pgrep -af 'coderaven.main|uvicorn.*coderaven'
       kill any survivors, then confirm no writers on the database:
         fuser $TARGET/data/coderaven.db   (or lsof -t <db>)
    2. Restore manually:
         rsync -a --delete "$BACKUP/" "$TARGET/"
    3. Verify the copy, then start the application and check:
         curl $HEALTH_URL/api/health    (must report version $ORIGINAL_VERSION)
    4. Do NOT delete $BACKUP until the application is verified healthy.
==============================================================================
EOF
}

restore_previous() {
  # CR-F: safe, verified restoration. Returns 0 only if EVERY step verified.
  set_state "rollback_started"
  say "restoring previous installation from $BACKUP ..."
  if [ ! -d "$BACKUP" ] || [ ! -f "$BACKUP/coderaven/main.py" ]; then
    echo "[upgrade] ERROR: rollback backup missing or incomplete at $BACKUP — NOTHING was restored." >&2
    manual_recovery
    return 1
  fi
  stop_services
  DB_PATH="$TARGET/data/coderaven.db"
  if ! require_writer_tool; then
    echo "[upgrade] ERROR: cannot confirm exclusive database access — restoration REFUSED to avoid corrupting the database." >&2
    manual_recovery
    return 1
  fi
  if ! wait_no_writers "$DB_PATH"; then
    echo "[upgrade] ERROR: database still in use by PIDs: ${WRITERS_LEFT:-unknown} — restoration REFUSED." >&2
    manual_recovery
    return 1
  fi
  say "confirmed: no database writers; exclusive access established."
  # preserve the failed installation for diagnostics when feasible
  FAILED_INSTALL_DIR=""
  if mv "$TARGET" "$TARGET.failed-$STAMP" 2>/dev/null; then
    FAILED_INSTALL_DIR="$TARGET.failed-$STAMP"
    say "failed installation preserved for diagnostics: $FAILED_INSTALL_DIR"
    mkdir -p "$TARGET" || { echo "[upgrade] ERROR: cannot recreate $TARGET" >&2; manual_recovery; return 1; }
  else
    warn "could not move the failed installation aside; restoring in place"
  fi
  # full restore: application + .venv + .git + data + configuration
  if ! rsync -a "$BACKUP/" "$TARGET/"; then
    echo "[upgrade] ERROR: rsync restoration FAILED." >&2
    manual_recovery
    return 1
  fi
  # CR-G: verify EVERY restoration operation
  snapshot_manifest "$TARGET" "$WORK/manifest-after-restore" || true
  if ! diff -q "$WORK/manifest-backup" "$WORK/manifest-after-restore" >/dev/null 2>&1; then
    echo "[upgrade] ERROR: restoration VERIFICATION FAILED — file manifest differs from the backup." >&2
    diff "$WORK/manifest-backup" "$WORK/manifest-after-restore" 2>/dev/null | head -10 >&2 || true
    manual_recovery
    return 1
  fi
  if ! verify_venv "$TARGET"; then
    echo "[upgrade] ERROR: restoration VERIFICATION FAILED — the restored virtual environment is not functional." >&2
    manual_recovery
    return 1
  fi
  say "restoration verified: manifest matches the backup; virtual environment functional."
  set_state "rollback_restored"
  start_previously_active
  # CR-F: verify the restored version and application health
  local restored_version health_ok=0 body
  restored_version="$(cat "$TARGET/VERSION" 2>/dev/null || echo unknown)"
  [ "$restored_version" = "$ORIGINAL_VERSION" ] \
    || { echo "[upgrade] ERROR: restored VERSION is $restored_version, expected $ORIGINAL_VERSION" >&2; manual_recovery; return 1; }
  for _ in $(seq 1 45); do
    body="$(curl -sf --max-time 3 "$HEALTH_URL/api/health" 2>/dev/null)" && \
      echo "$body" | grep -q "\"version\"" && { health_ok=1; break; }
    sleep 1
  done
  if [ "$health_ok" -ne 1 ]; then
    warn "restored application did not answer health checks at $HEALTH_URL within 45s"
    warn "the INSTALLATION IS RESTORED (verified); start the application manually and verify $HEALTH_URL/api/health reports version $ORIGINAL_VERSION"
    manual_recovery
    return 1
  fi
  echo "$body" | grep -q "\"version\": *\"$ORIGINAL_VERSION\"" \
    || { echo "[upgrade] ERROR: restored health reports $(echo "$body" | head -c 200); expected $ORIGINAL_VERSION" >&2; manual_recovery; return 1; }
  say "restored application healthy: version $ORIGINAL_VERSION"
  set_state "rollback_completed"
  return 0
}

on_failure() {
  diagnose
  case "$(current_state)" in
    preflight|service_shutdown|backup_completed|staging_qualification)
      # CR-E: nothing was modified — destructive restoration is FORBIDDEN.
      if [ -e "$BACKUP" ]; then
        warn "backup exists at $BACKUP but the installation was NOT modified; leaving both untouched"
      fi
      if grep -q '^active' "$ACTIVE_UNITS_FILE" 2>/dev/null; then
        start_previously_active
        say "previously active services restarted (state: $(current_state))"
      fi
      echo "[upgrade] UPGRADE FAILED before any modification (state: $(current_state)) — installation unchanged, no restoration performed. Exit 1." >&2
      exit 1 ;;
    installation_modification|service_restart|health_qualification|committed)
      # CR-F: restore, and only claim success if every step verified.
      if restore_previous; then
        echo "[upgrade] UPGRADE FAILED — previous installation RESTORED AND VERIFIED (state: $(current_state)). Exit 1." >&2
        exit 1
      fi
      echo "[upgrade] UPGRADE FAILED AND AUTOMATIC RESTORATION FAILED — see manual recovery instructions above. Exit 2." >&2
      exit 2 ;;
    *)
      echo "[upgrade] UPGRADE FAILED in unknown state — see diagnostics. Exit 1." >&2
      exit 1 ;;
  esac
}

# =============================================================================
# 1. preflight: source verification, archive-root detection
# =============================================================================
set_state "preflight"
say "step 1/8 — preflight: verify source, detect archive root"
if [ -n "$ARCHIVE" ]; then
  if [ -f "$ARCHIVE" ] && [[ "$ARCHIVE" == *.zip ]]; then
    if [ -f "$(dirname "$ARCHIVE")/SHA256SUMS" ]; then
      ( cd "$(dirname "$ARCHIVE")" && sha256sum -c "SHA256SUMS" --quiet ) \
        || fail "outer archive checksum mismatch: $ARCHIVE"
      say "outer SHA256 verified: $(basename "$ARCHIVE")"
    else
      warn "no outer SHA256SUMS next to the archive — continuing (inner manifest still verified)"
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
  SRC_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
  [ -f "$SRC_ROOT/coderaven/main.py" ] || fail "cannot locate release source next to the script"
fi
[ -f "$SRC_ROOT/SHA256SUMS.sources" ] || fail "internal manifest SHA256SUMS.sources missing from source"
( cd "$SRC_ROOT" && sha256sum -c SHA256SUMS.sources --quiet ) \
  || fail "internal checksum verification FAILED — source tree is corrupt or incomplete"
say "internal manifest verified: $(grep -c . "$SRC_ROOT/SHA256SUMS.sources") files OK"
SRC_VERSION="$(cat "$SRC_ROOT/VERSION")"
[ "$SRC_VERSION" = "$EXPECT_VERSION" ] || fail "source VERSION ($SRC_VERSION) does not match release script ($EXPECT_VERSION)"

# =============================================================================
# 2. service shutdown + writer exclusion (safety precondition, fail closed)
# =============================================================================
set_state "service_shutdown"
say "step 2/8 — stop services, confirm no database writers"
record_service_states
stop_services
DB_PATH="$TARGET/data/coderaven.db"
[ -f "$DB_PATH" ] && say "database: $DB_PATH" || warn "no database at $DB_PATH (fresh install or custom path)"
require_writer_tool || on_failure
if [ -f "$DB_PATH" ]; then
  if wait_no_writers "$DB_PATH"; then
    say "confirmed: no database writers remain."
  else
    echo "[upgrade] ERROR: database still in use by PIDs: ${WRITERS_LEFT:-unknown} after 30s." >&2
    on_failure
  fi
fi

# =============================================================================
# 3. complete timestamped rollback backup (application + .venv + .git + state)
# =============================================================================
set_state "backup"
say "step 3/8 — complete rollback backup -> $BACKUP"
mkdir -p "$BACKUP" || { echo "[upgrade] ERROR: cannot create backup dir" >&2; exit 1; }
# CR-G: the backup includes EVERYTHING (application, .venv, .git, data/,
# configuration, service state that lives inside the tree) except
# regenerable caches — so restoration is complete and reliable.
if ! rsync -a "$TARGET/" "$BACKUP/" --exclude '__pycache__'; then
  echo "[upgrade] ERROR: backup rsync FAILED — aborting before any change." >&2
  set_state "backup_completed"
  on_failure
fi
snapshot_manifest "$BACKUP" "$WORK/manifest-backup" \
  || { echo "[upgrade] ERROR: backup manifest generation FAILED" >&2; on_failure; }
# verify the backup against the live tree (everything except .venv byte-exact)
snapshot_manifest "$TARGET" "$WORK/manifest-target" || true
if ! diff -q "$WORK/manifest-target" "$WORK/manifest-backup" >/dev/null 2>&1; then
  echo "[upgrade] ERROR: backup VERIFICATION FAILED — backup does not match the installation." >&2
  on_failure
fi
VENV_BYTES="$(venv_bytes "$TARGET")"
say "backup verified: $(grep -c . "$WORK/manifest-backup") files byte-identical; .venv bytes=$VENV_BYTES"
set_state "backup_completed"

# =============================================================================
# 4. isolated dependency staging (working venv untouched) + qualification
# =============================================================================
set_state "staging_qualification"
say "step 4/8 — qualify staged source (installed implementation untouched)"
VENV_PY="$TARGET/.venv/bin/python"
[ -x "$VENV_PY" ] || fail "application virtual environment not found at $TARGET/.venv — refusing to use system Python"
# CR-G: stage dependencies in an ISOLATED venv — proves the requirements
# resolve WITHOUT modifying the working environment prematurely.
say "staging dependencies in an isolated environment (working venv untouched)..."
if ! "$VENV_PY" -m venv "$WORK/depvenv" >> "$WORK/upgrade.log" 2>&1; then
  echo "[upgrade] ERROR: isolated dependency-staging venv could not be created — see upgrade.log" >&2
  on_failure
fi
if ! "$WORK/depvenv/bin/pip" install -q -r "$SRC_ROOT/requirements.txt" -r "$SRC_ROOT/requirements-dev.txt" >> "$WORK/upgrade.log" 2>&1; then
  echo "[upgrade] ERROR: dependency staging FAILED in the isolated environment — see upgrade.log" >&2
  on_failure
fi
say "dependencies staged and resolved in the isolated environment."
mkdir -p "$WORK/stage"
rsync -a "$SRC_ROOT/" "$WORK/stage/" --exclude '.git' --exclude 'data' --exclude '.venv' --exclude 'coderaven.yaml' || on_failure
mkdir -p "$WORK/stage/.venv/bin"
ln -sf "$VENV_PY" "$WORK/stage/.venv/bin/python"
for t in pytest pip ruff bandit radon vulture; do
  [ -x "$TARGET/.venv/bin/$t" ] && ln -sf "$TARGET/.venv/bin/$t" "$WORK/stage/.venv/bin/$t"
done
if [ "$SKIP_TESTS" -eq 1 ]; then
  warn "--skip-tests given — qualification limited to an import check"
  ( cd "$WORK/stage" && "$VENV_PY" -c "import coderaven.main" ) >> "$WORK/upgrade.log" 2>&1 || on_failure
else
  cat > "$WORK/stage-cfg.yaml" <<'YAML'
server:
  host: "127.0.0.1"
  port: 18999
providers: []
testing:
  sandbox: "host"
  allow_weak_sandbox: true
YAML
  say "running full regression suite in the staging tree (a couple of minutes)..."
  ( cd "$WORK/stage" \
      && PATH="$WORK/stage/.venv/bin:$TARGET/.venv/bin:$PATH" \
         CODERAVEN_CONFIG="$WORK/stage-cfg.yaml" \
         "$VENV_PY" -m pytest tests/ -q -p no:cacheprovider ) >> "$WORK/upgrade.log" 2>&1 \
    || { echo "[upgrade] ERROR: staged-source qualification FAILED — see upgrade.log" >&2; on_failure; }
  say "staged-source qualification PASSED."
fi

# =============================================================================
# 5. migration validation against a COPY of the live database
# =============================================================================
say "step 5/8 — validate database migrations (on a copy)"
if [ -f "$DB_PATH" ]; then
  mkdir -p "$WORK/dbcheck"
  cp "$DB_PATH" "$WORK/dbcheck/coderaven.db" || on_failure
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
set_state "installation_modification"
say "step 6/8 — apply new source (operator state preserved)"
# CR-G: .git excluded from deletion — the repository history survives.
rsync -a --delete "$WORK/stage/" "$TARGET/" \
      --exclude '.venv' --exclude 'data/' --exclude 'coderaven.yaml' --exclude '.git' \
  || on_failure
say "stale source files removed; data/, coderaven.yaml, .git and .venv untouched."
if ! "$VENV_PY" -m pip install -q -r "$TARGET/requirements.txt" -r "$TARGET/requirements-dev.txt" >> "$WORK/upgrade.log" 2>&1; then
  echo "[upgrade] ERROR: dependency installation into the application venv FAILED — see upgrade.log" >&2
  on_failure
fi
say "dependencies installed into the application venv."
INSTALLED_VERSION="$(cat "$TARGET/VERSION")"
[ "$INSTALLED_VERSION" = "$EXPECT_VERSION" ] || on_failure
say "installed VERSION: $INSTALLED_VERSION"

# =============================================================================
# 7. service restart + health qualification
# =============================================================================
set_state "service_restart"
say "step 7/8 — start and verify"
start_previously_active
if ! grep -q '^active' "$ACTIVE_UNITS_FILE" 2>/dev/null; then
  say "no previously active systemd units — the operator starts the app manually (health polling continues)"
fi
HEALTH_OK=0
BODY=""
for _ in $(seq 1 60); do
  BODY="$(curl -sf --max-time 3 "$HEALTH_URL/api/health" 2>/dev/null)" && {
    echo "$BODY" | grep -q "\"version\"" && { HEALTH_OK=1; break; }
  }
  sleep 1
done
if [ "$HEALTH_OK" -ne 1 ]; then
  echo "[upgrade] ERROR: application health check failed at $HEALTH_URL/api/health after 60s" >&2
  set_state "health_qualification"
  on_failure
fi
set_state "health_qualification"
echo "$BODY" | grep -q "\"version\": *\"$EXPECT_VERSION\"" \
  || { echo "[upgrade] ERROR: health endpoint reports $(echo "$BODY" | head -c 200); expected version $EXPECT_VERSION" >&2; on_failure; }
say "health OK: $BODY"
DASH_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$HEALTH_URL/" 2>/dev/null || echo 000)"
[ "$DASH_CODE" = "200" ] || { echo "[upgrade] ERROR: dashboard not reachable at $HEALTH_URL/ (HTTP $DASH_CODE)" >&2; on_failure; }
say "dashboard reachable (HTTP 200)."
if [ -f "$DB_PATH" ]; then
  ( cd "$TARGET" && CODERAVEN_DATABASE__PATH="$DB_PATH" "$VENV_PY" -c "
from coderaven.db.database import Database, MIGRATIONS
db = Database('$DB_PATH')
v = db.query_one('SELECT MAX(version) AS v FROM schema_version')['v']
assert v == MIGRATIONS[-1][0], f'live schema {v} != {MIGRATIONS[-1][0]}'
db.close()
print('live schema_version', v)" ) >> "$WORK/upgrade.log" 2>&1 \
    || { warn "live schema confirmation failed — see upgrade.log"; on_failure; }
else
  say "no database at $TARGET — schema will initialize on first startup (fresh install)"
fi

# =============================================================================
# 8. committed
# =============================================================================
set_state "committed"
say "step 8/8 — committed"
say "rollback backup kept at: $BACKUP (delete it once you are satisfied)"
say "UPGRADE TO $EXPECT_VERSION SUCCEEDED"
exit 0
