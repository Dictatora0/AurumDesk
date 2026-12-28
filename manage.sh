#!/usr/bin/env bash
# Finder, Terminal and make all resolve paths relative to this checkout.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

if [[ "${1:-}" == app ]]; then
  shift
  if [[ "$(uname -s)" != Darwin ]]; then
    echo "菜单栏应用仅支持 macOS。" >&2
    exit 1
  fi
  exec /usr/bin/osascript -l JavaScript scripts/mac_app.js "$@"
fi

if [[ -z "${PYTHON_BIN:-}" ]]; then
  for candidate in .venv-personal/bin/python .venv312/bin/python .venv/bin/python; do
    if [[ -x "$candidate" ]]; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi
export PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "找不到 $PYTHON_BIN。请按 docs/development.md 准备环境，或指定 PYTHON_BIN。" >&2
  exit 1
fi

case "${1:-help}" in
  rebuild-book) shift; exec "$PYTHON_BIN" scripts/rebuild_book.py "$@" ;;
  test) shift; exec "$PYTHON_BIN" -m pytest "$@" ;;
  smoke) shift; exec bash scripts/smoke_test.sh "$@" ;;
  build) shift; exec bash scripts/build_mac.sh "$@" ;;
  *) exec "$PYTHON_BIN" scripts/manage.py "$@" ;;
esac
