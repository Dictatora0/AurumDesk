#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
BUILD="$PWD/tmp/mac"
mkdir -p "$BUILD"
export PYINSTALLER_CONFIG_DIR="$BUILD/cache"
PYTHON_BIN=${PYTHON_BIN:-python3}
"$PYTHON_BIN" -m PyInstaller --noconfirm --onedir --name AurumDeskService \
  --specpath "$BUILD" --distpath "$BUILD/dist" --workpath "$BUILD/work" \
  --exclude-module pytest --exclude-module redis --exclude-module apprise --exclude-module pync \
  --exclude-module tkinter --exclude-module matplotlib --exclude-module pip \
  --exclude-module IPython --exclude-module psycopg2 --exclude-module notebook \
  --hidden-import uvicorn.loops.asyncio --hidden-import uvicorn.protocols.http.h11_impl \
  --hidden-import uvicorn.protocols.websockets.websockets_impl \
  --hidden-import sqlalchemy.dialects.sqlite --hidden-import sqlalchemy.dialects.sqlite.pysqlite \
  --add-data "$PWD/static:static" "$PWD/run.py"
