import logging
from logging.handlers import RotatingFileHandler
import sys
import os
from pathlib import Path

from config import settings


def setup_logging():
    log_dir = Path(settings.database_path).resolve().parent / "logs"
    log_dir.mkdir(exist_ok=True, parents=True)

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    # The cycles table already records individual rounds. Keep failures visible.
    logging.getLogger("apscheduler.executors").setLevel(
        logging.NOTSET if settings.debug else max(logging.WARNING, root.level)
    )

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s:%(funcName)s - %(message)s"
    )

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(formatter)
    if not os.environ.get("GOLDPRICE_PARENT"):
        root.addHandler(console)

    info_file = RotatingFileHandler(log_dir / "info.log", maxBytes=2_000_000, backupCount=3)
    info_file.setLevel(logging.INFO)
    info_file.setFormatter(formatter)
    root.addHandler(info_file)

    error_file = RotatingFileHandler(log_dir / "error.log", maxBytes=2_000_000, backupCount=3)
    error_file.setLevel(logging.ERROR)
    error_file.setFormatter(formatter)
    root.addHandler(error_file)

    if settings.debug:
        debug_file = RotatingFileHandler(log_dir / "debug.log", maxBytes=2_000_000, backupCount=3)
        debug_file.setLevel(logging.DEBUG)
        debug_file.setFormatter(formatter)
        root.addHandler(debug_file)

    if settings.log_to_postgres:
        try:
            from app.log_models import PostgreSQLLogHandler, init_log_db

            init_log_db()
            postgres_handler = PostgreSQLLogHandler()
            postgres_handler.setLevel(logging.INFO)
            root.addHandler(postgres_handler)
            root.info("PostgreSQL logging handler initialized")
        except Exception as exc:
            root.warning("Failed to initialize PostgreSQL logging: %s", exc)

    root.info("Logging system initialized")


def get_logger(name: str):
    return logging.getLogger(name)
