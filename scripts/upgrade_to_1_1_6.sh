#!/usr/bin/env bash
# Kayock CodeRaven 1.1.5 -> 1.1.6 in-place upgrade (Linux).
# Preserves: data/ (repositories, snapshots, jobs, findings, audit history),
# coderaven.yaml (provider settings), .venv, llama.cpp/Ollama installs.
# Usage: ./scripts/upgrade_to_1_1_6.sh [--zip <extracted-release-dir>] [install-dir]
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"      # 1.1.6 source (script location)
TARGET="${@: -1}"
TARGET="${TARGET:-$SRC}"
if [ "${1:-}" = "--zip" ]; then SRC="$(cd "$2" && pwd)"; fi

echo "== Kayock CodeRaven 1.1.6 upgrade"
echo "   source:  $SRC"
echo "   install: $TARGET"

# 1. locate the installed tree (must already exist; fresh installs use install.sh)
if [ ! -f "$TARGET/coderaven/main.py" ]; then
  echo "ERROR: $TARGET does not look like a CodeRaven install." >&2
  echo "       For a fresh install use scripts/install.sh instead." >&2
  exit 1
fi
cd "$TARGET"

# 2. stop a running service so the DB is idle (ignore if not installed)
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user stop kayock-coderaven.service 2>/dev/null     && echo "stopped kayock-coderaven.service" || true
fi

# 3. verify the 1.1.6 sources we are about to apply
if [ -f "$SRC/VERSION" ] && [ "$(cat "$SRC/VERSION")" != "1.1.6" ]; then
  echo "ERROR: source tree is not 1.1.6 (VERSION=$(cat "$SRC/VERSION"))" >&2
  exit 1
fi
echo "source VERSION: $(cat "$SRC/VERSION")"

# 4. safety backup of the database (pre-migration copy, kept alongside)
if [ -f data/coderaven.db ]; then
  cp data/coderaven.db "data/coderaven.db.pre-1.1.6.$(date +%Y%m%d-%H%M%S)"
  echo "backed up data/coderaven.db (pre-migration copy kept in data/)"
fi

# 5. apply 1.1.6 sources over the install, preserving operator state
rsync -a --exclude '.git' --exclude 'data/' --exclude '.venv' \
      --exclude 'coderaven.yaml' --exclude '__pycache__' \
      "$SRC/" "$TARGET/"
if [ -f "$TARGET/requirements.txt" ]; then
  .venv/bin/pip install -q -r requirements.txt -r requirements-dev.txt
fi

# 6. regression gate: refuse an upgrade whose suite does not pass
if [ -f "$TARGET/pytest.ini" ]; then
  PATH="$TARGET/.venv/bin:$PATH" .venv/bin/python -m pytest tests/ -q -p no:cacheprovider \
    || { echo "ERROR: regression suite failed; upgrade NOT finalized." >&2
         echo "       Restore the DB backup and run: git checkout <previous>" >&2
         exit 1; }
fi

# 7. migrations run at startup; start the service again
python -c "from coderaven.db.database import Database; import os;
d=Database(os.environ.get('CODERAVEN_DATABASE__PATH','data/coderaven.db')); d.close()" \
  && echo "database migrations applied (schema_version 33)"
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user start kayock-coderaven.service 2>/dev/null     && echo "started kayock-coderaven.service" || true
fi
curl -s http://127.0.0.1:8420/api/health || \
  echo "service not reachable yet — check: systemctl --user status kayock-coderaven"
echo "upgrade to 1.1.6 complete. Repositories, audit history and provider settings were preserved."
