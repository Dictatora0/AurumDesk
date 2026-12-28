"""Session-only reports. Simulation and prediction records cannot create trades."""

from datetime import date, datetime, timedelta
import time
from typing import Literal
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from app.analyzers import review, simulation, weekly, decision_review
from app.collectors.markets import SH
from app.analyzers.probability_model import forward_results
from app.ledger.core import check
from app.local_store import connect

router = APIRouter(prefix="/api/v2/review", tags=["review"])


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    end: date | None = None
    window: Literal[90, 180, 365, 730] = 180
    horizon: Literal[7, 14, 28] = 7
    fee: int = Field(default=0, ge=0, le=500, strict=True)
    slippage: int = Field(default=0, ge=0, le=500, strict=True)
    mode: Literal["trend", "pullback"] = "trend"


class Settings(BaseModel):
    enabled: bool = Field(strict=True)


def valid(day, today):
    check(date(1900, 1, 1) <= day <= today, "日期必须在 1900 年至今天之间")


@router.get("")
def read(week: date | None = None):
    now = int(time.time())
    today = datetime.fromtimestamp(now, SH).date()
    selected = week or today
    valid(selected, today)
    start = selected - timedelta(days=selected.weekday())
    end = min(start + timedelta(days=6), today)
    with connect() as db:
        runs = [
            dict(r)
            for r in db.execute("""SELECT id,start,end,created,strategy,horizon,fee,slippage FROM simulation_runs
            ORDER BY id DESC LIMIT 50""")
        ]
        return dict(
            today=str(today),
            decisions=decision_review.journal(db, start, end, now),
            market=weekly.market(db, start, end, now),
            personal=weekly.personal(db, start, end, now),
            signals=forward_results(db, now),
            forecast=review.forecast(db, now),
            enabled=review.enabled(db),
            runs=runs,
        )


@router.post("/simulate")
def simulate(opts: Options):
    now = int(time.time())
    today = datetime.fromtimestamp(now, SH).date()
    end = opts.end or today
    valid(end, today)
    with connect(write=True) as db:
        return simulation.simulate(db, opts, end, now)


@router.get("/runs/{key}")
def run(key: int):
    with connect() as db:
        row = db.execute("SELECT * FROM simulation_runs WHERE id=?", (key,)).fetchone()
        check(row, "未找到复盘记录", 404)
        return simulation.unpack(row)


@router.post("/settings")
def settings(change: Settings):
    with connect(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES('forecast_capture',?)",
            (str(int(change.enabled)),),
        )
        if change.enabled:
            review.capture(db, int(time.time()))
    return dict(enabled=change.enabled)


class DecisionReplay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision_id: int = Field(gt=0, lt=2**63)
    horizon: Literal[7, 14, 28] = 7
    slippage: int = Field(default=0, ge=0, le=500, strict=True)


@router.post("/decisions/simulate")
def compare_saved(q: DecisionReplay):
    with connect() as db:
        return decision_review.compare(
            db, q.decision_id, q.horizon, q.slippage, int(time.time())
        )


class PerformanceWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: Literal[30, 90, 365] = 90
    horizon: Literal[7, 14, 28] = 7
    slippage: int = Field(default=0, ge=0, le=500, strict=True)


@router.post("/decisions/performance")
def track_record(q: PerformanceWindow):
    with connect() as db:
        return decision_review.performance(
            db, q.days, q.horizon, q.slippage, int(time.time())
        )
