#!/usr/bin/env bash
# Kayock CodeRaven installer (Linux / macOS).
# Creates a virtual environment next to this script, installs dependencies,
# and exposes the `coderaven` command. Nothing is installed system-wide and
# no credentials are handled.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$HERE/.venv"
PYTHON="${CODE_RAVEN_PYTHON:-python3}"

echo "== Kayock CodeRaven installer =="
echo "project root: $HERE"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "ERROR: python3 not found on PATH" >&2
  exit 1
fi

"$PYTHON" - <<'PY' || { echo "ERROR: Python 3.12+ required" >&2; exit 1; }
import sys
raise SystemExit(0 if sys.version_info >= (3, 12) else 1)
PY

if [ ! -d "$VENV" ]; then
  echo "== creating virtual environment =="
  "$PYTHON" -m venv "$VENV"
fi

"$VENV/bin/python" -c 'import sys; raise SystemExit(sys.version_info < (3, 12))' || {
  echo "ERROR: the existing virtual environment must use Python 3.12 or later" >&2
  exit 1
}

# shellcheck disable=SC1091
source "$VENV/bin/activate"
pip install --upgrade pip >/dev/null
echo "== installing dependencies =="
pip install -r "$HERE/requirements.txt"
pip install -r "$HERE/requirements-dev.txt" || echo "(dev tooling optional — continuing)"

BIN_DIR="${CODE_RAVEN_BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"
cat > "$BIN_DIR/coderaven" <<LAUNCHER
#!/usr/bin/env bash
cd "$HERE"
exec "$VENV/bin/python" -m coderaven.main "\$@"
LAUNCHER
chmod +x "$BIN_DIR/coderaven"

echo "== initializing database =="
(cd "$HERE" && "$VENV/bin/python" -c "
from coderaven.api.context import build_context
ctx = build_context()
ctx.db.close()
print('database initialized')")

cat <<EOF

Install complete.
  Start:        coderaven            (then open http://127.0.0.1:8420)
  Direct start: $HERE/.venv/bin/python -m coderaven.main
  Launcher at:  $BIN_DIR/coderaven  (ensure it is on PATH)

Optional analyzer CLIs (ruff, bandit, shellcheck, gitleaks, ...) are
detected at runtime; the dashboard shows exact install hints for missing
ones. Configure an AI provider in coderaven.yaml (see config.sample.yaml).
EOF
