import os
from pathlib import Path
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Body
from app.access import valid_id
from app.monitoring.recovery import (
    MacEvent,
    heartbeat,
    native_write,
    runtime,
    remember_contact,
    contact_key,
)
from pydantic import BaseModel, Field, model_validator

from app.collectors.markets import DOM, CNY, FUT, SPOT, UNITS
from app.local_store import connect, preference
from app.market import snapshot
from app.monitoring.events import (
    TEST_NOTIFICATION_TITLE,
    queue,
    claim,
    acknowledge,
    measure,
)
from app.monitoring.notifications import menu_tasks, trim_pending
from app.monitoring.notification_detail import annotate_events, delivery_record, detail
from app.official import coverage, series
from config import settings

router = APIRouter()


class Rule(BaseModel):
    symbol: str
    mode: Literal["up", "down", "above", "below"]
    threshold: float = Field(gt=0, allow_inf_nan=False)
    major: float | None = Field(None, gt=0, allow_inf_nan=False)
    minutes: int = Field(60, ge=1, le=1440)
    cooldown: int = Field(30, ge=0, le=1440)
    enabled: bool = True

    @model_validator(mode="after")
    def check_level(self):
        if self.symbol not in (DOM, CNY, SPOT, FUT):
            raise ValueError("未知监控品种")
        if self.major is not None and not (
            self.major < self.threshold
            if self.mode == "below"
            else self.major > self.threshold
        ):
            raise ValueError("重大阈值必须比普通阈值更远")
        return self


class Quiet(BaseModel):
    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


@router.get("/api/v2/markets")
def markets():
    with connect() as db:
        return snapshot(db)


@router.get("/api/v2/bars")
def bars(days: int = Query(365, ge=1, le=10000)):
    return {"symbol": DOM, "items": series(days)}


@router.get("/api/v2/history")
def history(
    symbol: str, minutes: int = Query(1440, ge=1, le=43200), contract: str = ""
):
    if symbol not in UNITS:
        raise HTTPException(400, "未知品种")
    with connect() as db:
        if symbol == FUT and not contract:
            contract = snapshot(db)["items"][FUT].get("contract", "")
        rows = db.execute(
            """SELECT ts,price FROM quotes WHERE quality='ok' AND symbol=? AND contract=?
            AND ts>=? ORDER BY ts""",
            (symbol, contract, int(time.time()) - minutes * 60),
        )
        return {
            "symbol": symbol,
            "contract": contract,
            "items": [dict(r) for r in rows],
        }


@router.get("/api/v2/legacy")
def legacy(offset: int = Query(0, ge=0)):
    with connect() as db:
        rows = []
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='price_history'"
        ).fetchone():
            rows = [
                dict(q)
                for q in db.execute(
                    "SELECT id,timestamp,price_cny_per_gram FROM price_history ORDER BY id DESC LIMIT 100 OFFSET ?",
                    (offset,),
                )
            ]
        return {"items": rows, "quality": "旧版混合报价，未参与监控和分析"}


@router.get("/api/v2/monitor")
def monitor():
    with connect() as db:
        result = snapshot(db)
        now = int(time.time())
        result["runtime"] = runtime(db, result, now)
        result["rules"] = [
            dict(r) for r in db.execute("SELECT * FROM rules ORDER BY id")
        ]
        result["original_rules"] = [
            dict(row)
            for row in db.execute(
                """SELECT id,name,rule_type,threshold,enabled,cooldown_minutes
                FROM custom_alert_rules ORDER BY id"""
            )
        ]
        for rule in result["rules"]:
            if not rule["enabled"]:
                continue
            quote = result["items"][rule["symbol"]]
            if quote["state"] != "live":
                rule["waiting"] = "等待有效报价"
            elif measure(db, quote, rule)[0] is None:
                rule["waiting"] = "缺少该周期的基准报价"
        result["events"] = [
            dict(r)
            for r in db.execute("""SELECT e.*,q.ts,q.source,q.price,b.price base,b.ts base_ts
            FROM alert_events e LEFT JOIN quotes q ON q.id=e.quote_id
            LEFT JOIN quotes b on b.id=e.base_id ORDER BY e.id DESC LIMIT 80""")
        ]
        annotate_events(db, result["events"], now)
        result["messages"] = [
            delivery_record(r, now)
            for r in db.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 40")
        ]
        result["sync"] = [
            dict(r)
            for r in db.execute("SELECT * FROM sync_runs ORDER BY at DESC LIMIT 5")
        ]
        result["coverage"] = coverage(db)
        result["bars_version"] = list(
            db.execute(
                "SELECT count(*), max(day), max(available), sum(revision) FROM daily_bars"
            ).fetchone()
        )
        result["gaps"] = [
            dict(r)
            for r in db.execute(
                """SELECT * FROM
            (SELECT lag(at) OVER (ORDER BY id) previous,at FROM cycles WHERE at>?)
            WHERE at-previous>? ORDER BY at DESC LIMIT 10""",
                (time.time() - 86400, settings.collection_interval * 2 + 10),
            )
        ]
    files = list((Path(settings.database_path).parent / "backups").glob("*.db"))
    result["backup"] = max((f.stat().st_mtime for f in files), default=None)
    return result


def read_detail(key, *, by_event=False):
    if not valid_id(key):
        raise HTTPException(422, "提醒编号无效")
    selector = {"event_id" if by_event else "job": int(key)}
    with connect() as db:
        data = detail(db, int(time.time()), **selector)
        if data is None:
            raise HTTPException(404, "找不到原始提醒，请在活动记录中核对")
        return data


@router.get("/api/v2/notifications/{key}")
def notification_detail(key: str):
    return read_detail(key)


@router.get("/api/v2/events/{key}")
def event_detail(key: str):
    return read_detail(key, by_event=True)


@router.post("/api/v2/rules/simulate")
def preview_rule(rule: Rule, days: int = Query(30, ge=7, le=90)):
    from app.monitoring.replay import preview

    if days not in (7, 30, 90):
        raise HTTPException(422, "请选择 7、30 或 90 天")
    with connect() as db:
        return preview(db, rule.model_dump(), days, int(time.time()))


@router.post("/api/v2/rules")
def add_rule(rule: Rule):
    with connect(write=True) as db:
        return {
            "id": db.execute(
                """INSERT INTO rules(symbol,mode,threshold,major,minutes,cooldown,enabled)
            VALUES(:symbol,:mode,:threshold,:major,:minutes,:cooldown,:enabled)""",
                rule.model_dump(),
            ).lastrowid
        }


@router.put("/api/v2/rules/{key}")
def update_rule(key: int, rule: Rule):
    with connect(write=True) as db:
        old = db.execute("SELECT * FROM rules WHERE id=?", (key,)).fetchone()
        if not old:
            raise HTTPException(404)
        if all(old[k] == value for k, value in rule.model_dump().items()):
            return {"ok": True}
        db.execute(
            """UPDATE rules SET version=version+1,symbol=:symbol,mode=:mode,threshold=:threshold,major=:major,
            minutes=:minutes,cooldown=:cooldown,enabled=:enabled WHERE id=:id""",
            {**rule.model_dump(), "id": key},
        )
        trim_pending(db, rule=f"rule:{key}")
        if any(
            old[k] != getattr(rule, k)
            for k in ("symbol", "mode", "minutes", "threshold", "major")
        ):
            db.execute("DELETE FROM alert_states WHERE rule=?", (f"rule:{key}",))
            db.execute(
                "DELETE FROM conversion_checkpoints WHERE rule=?", (f"rule:{key}",)
            )
        else:
            # A delayed wake still needs the prior level to undo invalid pairs.
            # Only quotes recorded after this edit may trigger a new event.
            db.execute(
                """UPDATE conversion_checkpoints
                   SET replay_after_id=(SELECT coalesce(max(id),0) FROM quotes)
                   WHERE rule=?""",
                (f"rule:{key}",),
            )
    return {"ok": True}


@router.delete("/api/v2/rules/{key}")
def remove_rule(key: int):
    with connect(write=True) as db:
        db.execute("DELETE FROM rules WHERE id=?", (key,))
        db.execute("DELETE FROM conversion_checkpoints WHERE rule=?", (f"rule:{key}",))
        trim_pending(db, rule=f"rule:{key}")
        db.execute("DELETE FROM alert_states WHERE rule=?", (f"rule:{key}",))
    return {"ok": True}


@router.put("/api/v2/quiet")
def quiet(period: Quiet):
    with connect(write=True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO preferences VALUES(?,?)",
            period.model_dump().items(),
        )
    return {"ok": True}


@router.post("/api/v2/test")
def test_notification():
    with connect(write=True) as db:
        return {
            "id": queue(
                db,
                int(time.time()),
                TEST_NOTIFICATION_TITLE,
                "仅用于确认本机通知权限和展示效果",
            )
        }


@router.post("/native/claim")
def next_message(
    permission: Literal["authorized", "denied", "unknown", "pending"] = "unknown",
    power: Literal["battery", "idle", "awake"] = "idle",
    login: bool = False,
    overnight: bool = False,
    network: Literal["unknown", "online", "offline"] = "unknown",
    events: list[MacEvent] | None = Body(None, max_length=64),
    pid: int | None = None,
):
    # A stale descriptor must not consume a notification or a transition.
    if pid is not None and pid != os.getpid():
        raise HTTPException(409, "后台已更新，请重新连接")
    with native_write() as db:
        now = int(time.time())
        meta = dict(
            power=power,
            login=login,
            at=now,
            permission=permission,
            overnight=overnight,
            network=network,
        )
        recovered = heartbeat(db, meta, [e.model_dump() for e in events or []])
        if preference(db, "permission") != permission:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('permission',?)",
                (permission,),
            )
        checkpoint = contact_key(db)
        answer = (claim(db, now) if settings.enable_notification else None) or {}
        if pid is not None:
            # Prepare the menu in this transaction too. A failed query must
            # roll back the handoff rather than leave a silent sending attempt.
            state = snapshot(db, now, pulse=meta)
            state["tasks"] = menu_tasks(db)
    remember_contact(checkpoint, meta)
    if pid is not None:
        if network == "offline":
            state["collection"] = "网络断开"
        elif not state["at"] or now - state["at"] > settings.collection_interval * 2 + 10:
            state["collection"] = "等待采集恢复"
        else:
            state["collection"] = "行情源异常" if state["errors"] else "采集正常"
        answer.update(pid=pid, markets=state)
    if recovered and network != "offline":
        from app.scheduler import state
        from datetime import datetime

        if state.scheduler and state.scheduler.running:
            state.scheduler.modify_job("collect_job", next_run_time=datetime.now())
    return answer


@router.post("/native/ack/{job}")
def record_result(
    job: int,
    result: Literal["failed", "submitted", "denied", "unknown"],
    detail: str = Query("", max_length=180),
    attempt: int | None = Query(None, ge=1, le=3),
):
    with native_write() as db:
        return {
            "ok": acknowledge(
                db, job, result, detail, int(time.time()), attempt=attempt
            )
        }
