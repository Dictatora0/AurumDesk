#!/usr/bin/env bash
# Default is offline, using TestClient and a fresh private directory. --live only polls quotes.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin="${PYTHON_BIN:-.venv312/bin/python}"
if [[ ! -x "$python_bin" ]]; then python_bin=python3; fi
export GOLDPRICE_OFFLINE=1 GOLDPRICE_ENV_FILE="" GOLDPRICE_LEGACY="" ENABLE_NOTIFICATION=false
case "${1:-}" in
  --live) export GOLDPRICE_OFFLINE=0 ;;
  "") ;;
  *) echo "usage: $0 [--live]" >&2; exit 2 ;;
esac
"$python_bin" - <<'PY'
import asyncio, tempfile, os
from pathlib import Path
with tempfile.TemporaryDirectory(prefix="aurumdesk-smoke-") as root:
    os.environ.update(DATABASE_PATH=str(Path(root)/"test.db"),GOLDPRICE_HOME=root)
    from app.access import TOKEN
    from app.main import app
    from config import OFFLINE
    from app.scheduler import collect_job
    from fastapi.testclient import TestClient
    from app.database import init_db
    from app.market import ingest
    from app.collectors.markets import Tick,DOM
    from datetime import datetime
    init_db()
    # Never start the production scheduler, even in --live mode.
    if not OFFLINE:
        asyncio.run(collect_job())
    else:
        now=int(datetime.fromisoformat("2026-06-18T14:00:00+08:00").timestamp())
        ingest([Tick(DOM,700,now,"smoke")],now=now)
    client=TestClient(app,base_url="http://127.0.0.1",headers={"Authorization":"Bearer "+TOKEN})
    for path in ["/","/monitor","/today","/ledger","/review","/api/v2/today","/api/v2/today/calendar","/api/v2/today/banks","/api/v2/budgets",
                 "/api/v2/decisions/goals","/api/v2/decisions/history","/api/health","/api/v2/markets","/api/v2/monitor","/api/v2/bars",
                 "/api/price/current","/api/price/sources/latest","/api/analysis/indicators"]:
        response=client.get(path)
        if path.startswith("/api/") and not OFFLINE and response.status_code==404:
            print(path,"当前无可用行情")
            continue
        if path=="/api/analysis/indicators" and response.status_code==404:
            print(path,"样本不足")
            continue
        response.raise_for_status()
        print(path,response.status_code)
    if not OFFLINE:
        values=client.get("/api/v2/markets").json()
        print({k:(v["state"],v.get("ts")) for k,v in values["items"].items()})
        if values["errors"]:
            raise SystemExit(str(values["errors"]))
    client.close()
PY
