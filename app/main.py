import os
import asyncio
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from datetime import datetime, timedelta

from app.api import router as api_router, v1_router
from app.api.websocket import manager as ws_manager
from app.database import init_db
from app.scheduler import start_scheduler, shutdown_scheduler
from app.logging_config import setup_logging, get_logger
from app.monitoring import metrics_collector, MetricsMiddleware
from app.monitoring.health import build_health_payload
from app.monitoring.runtime_state import runtime_state
from app.cache import cache_manager, build_cache_key, warm_cache
from config import settings

logger = get_logger(__name__)


async def cancel_background_task(task: asyncio.Task, task_name: str):
    """Cancel and await a background task safely."""
    if not task or task.done():
        return
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    logger.info("%s stopped", task_name)


async def collect_system_metrics():
    """Background task to collect system metrics every 30 seconds."""
    runtime_state.mark_loop_running("metrics_loop", True)
    while True:
        try:
            runtime_state.mark_loop_iteration_started("metrics_loop")
            metrics_collector.update_system_metrics()
            runtime_state.mark_loop_iteration_success("metrics_loop")
            await asyncio.sleep(30)
        except Exception as e:
            runtime_state.mark_loop_iteration_failure("metrics_loop", str(e))
            logger.error("System metrics collection error: %s", e)
            await asyncio.sleep(30)


async def evaluate_alerts():
    """Background task to evaluate alert rules every 60 seconds."""
    runtime_state.mark_loop_running("alerts_loop", True)
    while True:
        try:
            runtime_state.mark_loop_iteration_started("alerts_loop")
            from app.local_store import connect
            from app.monitoring.events import digest
            import time
            with connect(write=True) as db:
                digest(db, int(time.time()))
            runtime_state.mark_loop_iteration_success("alerts_loop")
            await asyncio.sleep(15)
        except Exception as e:
            runtime_state.mark_loop_iteration_failure("alerts_loop", str(e))
            logger.error("Alert evaluation error: %s", e)
            await asyncio.sleep(15)



def cleanup_old_logs():
    """Background task to cleanup old logs from PostgreSQL."""
    if not settings.log_to_postgres:
        return

    try:
        from app.log_models import LogEntry, get_log_session
        session = get_log_session()
        if not session:
            logger.warning("Unable to connect to log database for cleanup")
            return

        cutoff_date = datetime.now() - timedelta(days=settings.log_retention_days)
        deleted = session.query(LogEntry).filter(
            LogEntry.timestamp < cutoff_date
        ).delete()
        session.commit()
        session.close()

        if deleted > 0:
            logger.info(
                "Cleaned up %s old log entries older than %s days",
                deleted,
                settings.log_retention_days,
            )
    except Exception as e:
        logger.error(f"Log cleanup error: {e}")


def asset_version(path: str) -> str:
    try:
        return str(int(os.path.getmtime(path)))
    except OSError:
        return "0"


def render_index_html(static_dir: str) -> str:
    index_path = os.path.join(static_dir, "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()

    replacements = {
        "/static/css/style.css": f"/static/css/style.css?v={asset_version(os.path.join(static_dir, 'css', 'style.css'))}",
        "/static/js/websocket.js": f"/static/js/websocket.js?v={asset_version(os.path.join(static_dir, 'js', 'websocket.js'))}",
        "/static/js/candlestick.js": f"/static/js/candlestick.js?v={asset_version(os.path.join(static_dir, 'js', 'candlestick.js'))}",
        "/static/js/chart.js": f"/static/js/chart.js?v={asset_version(os.path.join(static_dir, 'js', 'chart.js'))}",
    }

    for original, versioned in replacements.items():
        html = html.replace(original, versioned)

    return html


def prewarm_core_cache() -> dict:
    entries = [
        (
            build_cache_key("price", "latest"),
            {"status": "pending"},
            settings.cache_price_ttl,
        ),
        (
            build_cache_key("history", "core", "30d"),
            {"items": [], "meta": {"prewarmed": True}},
            settings.cache_history_ttl,
        ),
        (
            build_cache_key("indicator", "core", "latest"),
            {"status": "pending"},
            settings.cache_indicators_ttl,
        ),
    ]
    return warm_cache(entries)


def create_app() -> FastAPI:
    # 初始化日志系统
    setup_logging()

    app = FastAPI(title="AurumDesk", version="2.0.0")

    # 添加Prometheus指标中间件
    if settings.prometheus_enabled:
        app.add_middleware(MetricsMiddleware)

    from app.access import LocalAccess
    from app.api.markets import router as markets_router
    app.add_middleware(LocalAccess)
    app.include_router(markets_router)
    from app.api.ledger import router as ledger_router
    from app.ledger.core import LedgerError
    from fastapi.responses import JSONResponse
    from app.api.plans import router as plans_router

    app.include_router(ledger_router)
    app.include_router(plans_router)
    from app.api.funds import router as funds_router
    app.include_router(funds_router)
    from app.api.review import router as review_router
    app.include_router(review_router)
    from app.api.today import router as today_router
    app.include_router(today_router)
    from app.api.budgets import router as budgets_router
    app.include_router(budgets_router)
    from app.api.decisions import router as decisions_router
    app.include_router(decisions_router)

    @app.exception_handler(LedgerError)
    async def ledger_error(request, exc):
        return JSONResponse({"detail":str(exc)},status_code=exc.status,headers={"Cache-Control":"no-store"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(content='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#163a31"/><path fill="#dfb751" d="M12 5h8l3 9H9zM6 16h8l2 10H3zm12 0h8l3 10H18z"/></svg>',media_type="image/svg+xml")

    @app.get("/native/identity")
    def identity():
        return {"pid":os.getpid()}

    @app.post("/native/wake")
    async def resume():
        from app.local_store import connect
        from app.monitoring.recovery import cutover
        from app.scheduler import state
        with connect(write=True) as db:
            cutover(db, int(datetime.now().timestamp()))
        if state.scheduler and state.scheduler.running:
            state.scheduler.modify_job("collect_job",next_run_time=datetime.now())
        return {"ok":True}

    app.include_router(api_router)
    app.include_router(v1_router)

    # Prometheus指标端点
    if settings.prometheus_enabled:
        @app.get("/metrics")
        def metrics():
            return Response(
                generate_latest(metrics_collector.registry),
                media_type=CONTENT_TYPE_LATEST
            )

    # 健康检查端点
    @app.get("/healthcheck")
    def healthcheck():
        return build_health_payload()

    static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static"))
    if os.path.isdir(static_dir):
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

        @app.get("/today")
        def today_page():
            with open(os.path.join(static_dir, "today.html"), encoding="utf-8") as page:
                return HTMLResponse(page.read(), headers={"Cache-Control": "no-store"})

        @app.get("/review")
        def review_page():
            with open(os.path.join(static_dir,"review.html"),encoding="utf-8") as page:
                return HTMLResponse(page.read(),headers={"Cache-Control":"no-store"})

        @app.get("/ledger")
        def ledger_page():
            with open(os.path.join(static_dir,"ledger.html"),encoding="utf-8") as page:
                return HTMLResponse(page.read(),headers={"Cache-Control":"no-store"})

        @app.get("/monitor")
        def monitor_page():
            with open(os.path.join(static_dir,"monitor.html"),encoding="utf-8") as page:
                return HTMLResponse(page.read(),headers={"Cache-Control":"no-store"})

        @app.get("/")
        def index():
            return HTMLResponse(
                content=render_index_html(static_dir),
                headers={"Cache-Control": "no-store"},
            )
    else:
        logger.warning("Static directory not found: %s", static_dir)

    @app.on_event("startup")
    async def on_startup():
        logger.info("Starting AurumDesk application")
        runtime_state.mark_app_started()
        if os.environ.get("GOLDPRICE_PARENT"):
            async def watch_parent():
                while True:
                    await asyncio.sleep(5)
                    if os.getppid() != int(os.environ["GOLDPRICE_PARENT"]):
                        import signal
                        os.kill(os.getpid(), signal.SIGTERM)
                        return
            app.state.parent_task = asyncio.create_task(watch_parent())
        runtime_state.set_loop_enabled("alerts_loop", True)
        runtime_state.set_loop_enabled("metrics_loop", settings.prometheus_enabled)
        init_db()
        app.state.ws_manager = ws_manager
        app.state.cache_manager = cache_manager
        app.state.metrics_collector = metrics_collector
        app.state.cache_warmup = prewarm_core_cache() if settings.redis_enabled else {}
        start_scheduler(app)
        # Start system metrics collection background task
        if settings.prometheus_enabled:
            app.state.metrics_task = asyncio.create_task(collect_system_metrics())
            logger.info("System metrics collection started")
        # Start alert evaluation background task
        app.state.alerts_task = asyncio.create_task(evaluate_alerts())
        logger.info("Alert evaluation started")
        logger.info("Application started successfully")

    @app.on_event("shutdown")
    async def on_shutdown():
        logger.info("Shutting down application")
        await cancel_background_task(getattr(app.state, "alerts_task", None), "Alert evaluation")
        await cancel_background_task(getattr(app.state, "metrics_task", None), "System metrics")
        runtime_state.mark_loop_running("alerts_loop", False)
        runtime_state.mark_loop_running("metrics_loop", False)
        await cancel_background_task(getattr(app.state,"parent_task",None),"Parent watch")
        shutdown_scheduler()
        if getattr(app.state, "owns_descriptor", False):
            from app.instance import descriptor
            descriptor().unlink(missing_ok=True)
        cache_manager.close()
        logger.info("Application shutdown complete")

    return app


app = create_app()
