"""One writer per absolute working database, shared by CLI and menu bar."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import socket
import time
import urllib.request

from config import settings


def descriptor():
    return Path(settings.database_path).with_suffix(".instance")


def existing():
    path = descriptor()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
        os.kill(data["pid"], 0)
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(data['port'])}/native/identity",
            headers={"Authorization": "Bearer " + data["token"]},
        )
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=1
        ) as response:
            if json.load(response)["pid"] == data["pid"]:
                return data
    except (KeyError, ValueError, OSError):
        pass
    return None


@contextmanager
def ownership():
    path = descriptor()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            for _ in range(60):
                peer = existing()
                if peer:
                    print(f"已复用本机服务 http://127.0.0.1:{peer['port']}")
                    yield False
                    return
                time.sleep(0.25)
            raise RuntimeError("已有后台持锁，未重复启动")
        try:
            path.unlink(missing_ok=True)
            yield True
        finally:
            path.unlink(missing_ok=True)


def serve():
    import uvicorn
    from app.main import app
    from app.access import TOKEN

    app.state.owns_descriptor = True
    from app.port_manager import PortManager

    manager = PortManager(
        project_root=str(Path(__file__).resolve().parents[1]), host="127.0.0.1"
    )
    port = manager.resolve_port(settings.port, 8001, 8100)
    with socket.socket() as sock:
        import errno

        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        path = descriptor()
        temp = path.with_suffix(".instance.tmp")
        temp.unlink(missing_ok=True)
        with os.fdopen(
            os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as fd:
            json.dump(
                dict(pid=os.getpid(), port=sock.getsockname()[1], token=TOKEN), fd
            )
        temp.replace(path)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                access_log=False,
                proxy_headers=False,
                log_level="warning",
            )
        )
        server.run(sockets=[sock])
