import os
import tempfile
import socket
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Ensure settings parse during tests (override any host env)
os.environ["DEBUG"] = "false"
os.environ["ENABLE_NOTIFICATION"] = "false"
_workdir = tempfile.TemporaryDirectory(prefix="aurumdesk-tests-")
os.environ["DATABASE_PATH"] = os.path.join(_workdir.name, "test.db")
os.environ["GOLDPRICE_HOME"] = _workdir.name
os.environ["GOLDPRICE_OFFLINE"] = "1"
os.environ["GOLDPRICE_ENV_FILE"] = ""
os.environ["GOLDPRICE_LEGACY"] = ""


@pytest.fixture(autouse=True)
def disable_network(monkeypatch):
    original = socket.socket.connect

    def local_only(sock, address):
        if isinstance(address, tuple) and address[0] not in {"127.0.0.1", "::1", "localhost"}:
            raise OSError("External network disabled for tests")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)

os.environ["LOG_TO_POSTGRES"] = "false"
os.environ["REDIS_ENABLED"] = "false"

# Disable connection pooling for tests to avoid SQLite threading issues
os.environ["DATABASE_POOL_SIZE"] = "0"

@pytest.fixture(scope="function", autouse=True)
def cleanup_database_connections():
    """Clean up database connections after each test"""
    yield
    # Close any open database connections
    try:
        from app.database import engine
        if engine:
            engine.dispose()
    except Exception:
        pass
