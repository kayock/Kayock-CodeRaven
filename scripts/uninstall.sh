#!/usr/bin/env bash
# Kayock CodeRaven uninstaller (Linux / macOS).
# Removes the launcher and optionally the virtual environment and data.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${CODE_RAVEN_BIN_DIR:-$HOME/.local/bin}"

echo "== Kayock CodeRaven uninstaller =="
rm -f "$BIN_DIR/coderaven" && echo "launcher removed: $BIN_DIR/coderaven"

if [ "${1:-}" = "--purge" ]; then
  rm -rf "$HERE/.venv" && echo "virtual environment removed"
  rm -rf "$HERE/data" && echo "data directory removed (database, snapshots, reports, caches)"
  rm -rf "$HERE/benchmarks/corpus" && echo "generated benchmark corpus removed"
else
  echo "(kept .venv and data/; run with --purge to remove them)"
fi
echo "Uninstall complete. Remaining files are the plain source tree."
