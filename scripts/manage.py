"""Control the checkout's isolated preview. The installed app owns its own service."""

import argparse
import fcntl
import json
import math
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime
from importlib.util import find_spec
from pathlib import Path
from urllib.error import URLError
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ENTRY = ROOT / "run.py"
VIEWS = ("today", "monitor", "ledger", "funds", "review")


class Problem(Exception):
    pass


def parse():
    parser = argparse.ArgumentParser(
        prog="./manage.sh",
        description="AurumDesk 金衡 · 源码预览与 Mac 工具",
        epilog="""默认预览目录 tmp/dev-preview，首选端口 8170，联网采集，关闭系统通知。
示例
  ./manage.sh start --open          启动预览并打开今日
  ./manage.sh restart --offline    切换到离线模式
  ./manage.sh open monitor          授权打开行情
  ./manage.sh app status            查询已安装的 Mac 应用
更多说明见 docs/development.md。""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = parser.add_subparsers(dest="command", title="命令")
    for name, title in (
        ("start", "启动源码预览"),
        ("restart", "重启预览，默认沿用原模式和首选端口"),
    ):
        cmd = actions.add_parser(name, help=title)
        mode = cmd.add_mutually_exclusive_group()
        mode.add_argument(
            "--offline", action="store_true", default=None, help="关闭联网采集"
        )
        mode.add_argument(
            "--live",
            dest="offline",
            action="store_false",
            default=None,
            help="开启联网采集",
        )
        cmd.add_argument("--port", type=int, help="首选端口，占用时自动另选")
        cmd.add_argument(
            "--open", nargs="?", const="today", choices=VIEWS, help="就绪后打开页面"
        )
    actions.add_parser("stop", help="正常停止本脚本启动的预览")
    actions.add_parser("status", help="查看实例、模式、实际端口及服务状态")
    actions.add_parser("daemon-check", help="检查服务，另列各路行情状态")
    actions.add_parser("open", help="打开已运行的预览").add_argument(
        "view", choices=VIEWS, nargs="?", default="today"
    )
    logs = actions.add_parser("logs", help="查看预览日志")
    logs.add_argument("lines", type=int, default=80, nargs="?")
    logs.add_argument("--no-follow", action="store_true", help="打印后退出")
    actions.add_parser("doctor", help="检查解释器、依赖和目录")
    actions.add_parser("config", help="显示预览配置")
    actions.add_parser("init-db", help="初始化或升级预览库")
    history = actions.add_parser("sync-history", help="联网补录预览库的上金所日线")
    history.add_argument("start", type=date.fromisoformat, metavar="YYYY-MM-DD")
    history.add_argument("end", type=date.fromisoformat, metavar="YYYY-MM-DD")
    history.add_argument("--refresh", action="store_true", help="重新核对已同步区间")
    cleanup = actions.add_parser(
        "cleanup-backfill", help="按创建时间清理预览库的回填数据"
    )
    cleanup.add_argument("--created-after", required=True)
    cleanup.add_argument("--created-before", required=True)
    cleanup.add_argument("--dry-run", action="store_true")
    # These run directly from manage.sh, independent of the preview configuration.
    for name, title in (
        ("app", "菜单栏应用 start/stop/restart/status，exclude/restore 管理启动候选"),
        ("rebuild-book", "备份并重新建账或恢复，须显式指定数据库及确认参数"),
        ("test", "运行 pytest，参数透传"),
        ("smoke", "离线冒烟，可加 --live"),
        ("build", "构建 Mac 应用"),
    ):
        actions.add_parser(name, help=title)
    actions.add_parser("help", help="查看帮助")
    args = parser.parse_args()
    if args.command in (None, "help"):
        parser.print_help()
        sys.exit(0)
    if getattr(args, "port", None) is not None and not 1 <= args.port <= 65535:
        parser.error("端口范围为 1 到 65535。")
    if (
        args.command == "sync-history"
        and not args.start <= args.end <= datetime.now(ZoneInfo("Asia/Shanghai")).date()
    ):
        parser.error("起始日期不能晚于结束日期，结束日期不能晚于北京时间今天")
    if args.command == "logs" and args.lines < 1:
        parser.error("日志行数必须为正整数")
    return args


def preview_path():
    default = ROOT / "tmp/dev-preview"
    home = Path(os.environ.get("GOLDPRICE_HOME") or default).expanduser().resolve()
    db = (
        Path(os.environ.get("DATABASE_PATH") or home / "monitor.db")
        .expanduser()
        .resolve()
    )
    if not os.environ.get("GOLDPRICE_HOME"):
        home = db.parent
    official = (Path.home() / "Library/Application Support/GoldPrice").resolve()
    original = (ROOT / "data/gold_price.db").resolve()
    # macOS installations frequently use a case-insensitive volume.
    if (
        any(path.is_relative_to(official) for path in (home, db))
        or db == original
        or any(
            path.exists() and db.exists() and path.samefile(db)
            for path in (original, official / "monitor.db")
        )
    ):
        raise Problem(
            "预览拒绝使用正式目录或旧行情库。请改用独立的 GOLDPRICE_HOME 和 DATABASE_PATH。"
        )
    if db.suffix != ".db" or (
        db.exists() and (not db.is_file() or db.stat().st_nlink != 1)
    ):
        raise Problem("预览库应为独立的 .db 文件。")
    os.environ.update(
        GOLDPRICE_HOME=str(home),
        DATABASE_PATH=str(db),
        GOLDPRICE_ENV_FILE="",
        GOLDPRICE_LEGACY="",
        ENABLE_NOTIFICATION="false",
    )
    os.environ.pop("GOLDPRICE_PARENT", None)
    return db


def timeout(name, default):
    value = float(os.environ.get(name, default))
    if not math.isfinite(value) or value <= 0:
        raise Problem(f"{name} 必须是正数")
    return value


def dependencies():
    required = (
        "fastapi",
        "uvicorn",
        "sqlalchemy",
        "pydantic_settings",
        "psutil",
        "apscheduler",
        "requests",
        "bs4",
        "lxml",
        "openpyxl",
    )
    missing = [name for name in required if find_spec(name) is None]
    if missing:
        raise Problem(
            f"缺少依赖 {', '.join(missing)}。请按 docs/development.md 准备环境。"
        )


@contextmanager
def exclusive(path):
    with path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem("已有管理命令正在执行，请稍后再试。") from None
        yield


def service_locked(db):
    # run.py holds this exact lock throughout startup, serving and shutdown.
    try:
        with db.with_suffix(".lock").open("r") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def health(ep):
    from scripts.check_local import client

    result = client(ep)("/api/health")
    # A closed market or an empty preview can legitimately have stale price data.
    ready = (
        result.get("app") == "ok"
        and result["database"]["ok"]
        and result["runtime"]["ok"]
    )
    return ready, result.get("markets", {})


def identity():
    from app.instance import existing

    try:
        return existing()
    except (TypeError, AttributeError, OverflowError):
        return None


class Preview:
    def __init__(self, db):
        self.db = db
        self.log = db.with_suffix(".preview.log")
        self.record = db.with_suffix(".managed.json")
        self.start_wait = timeout("HEALTHCHECK_TIMEOUT_SECONDS", 25)
        self.stop_wait = timeout("STOP_TIMEOUT_SECONDS", 15)

    def inspect(self):
        import psutil

        if not service_locked(self.db):
            return None
        ep = identity()
        if not ep:
            raise Problem("工作库正被使用，无法核实实例身份。未发送停止信号。")
        try:
            owner = json.loads(self.record.read_text())
            process = psutil.Process(ep["pid"])
            matches = (
                owner["pid"] == process.pid
                and owner["created"] == process.create_time()
                and owner["database"] == str(self.db)
                and owner["entry"] == str(ENTRY)
                and type(owner["port"]) is int
                and 1 <= owner["port"] <= 65535
                and type(owner["offline"]) is bool
                and process.cmdline()[1:2] == [str(ENTRY)]
            )
        except (OSError, ValueError, TypeError, KeyError, psutil.Error):
            matches = False
        if not matches:
            raise Problem(
                "该服务未由当前项目的管理脚本启动或归属无法验证，已保留原进程。"
            )
        return ep, process, owner

    def start(self, offline, port):
        import psutil

        args = [sys.executable, str(ENTRY), "--port", str(port), "--no-notify"]
        env = dict(
            os.environ,
            GOLDPRICE_OFFLINE=str(int(offline)),
            GOLDPRICE_PREVIEW="1",
            PYTHONUNBUFFERED="1",
        )
        # Retain the previous launch log for diagnosis, with private permissions.
        if self.log.exists() and self.log.stat().st_size > 2 * 1024 * 1024:
            self.log.replace(self.log.with_suffix(".log.1"))
        with self.log.open("ab") as log:
            child = subprocess.Popen(
                args,
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        try:
            deadline = time.monotonic() + self.start_wait
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise Problem(
                        f"启动失败，退出码 {child.returncode}。请查看 {self.log}"
                    )
                ep = identity()
                if ep and ep["pid"] == child.pid:
                    try:
                        if health(ep)[0]:
                            break
                    except (URLError, TimeoutError):
                        pass
                time.sleep(0.15)
            else:
                raise Problem(
                    f"预览未在 {self.start_wait:g} 秒内就绪。请查看 {self.log}"
                )
            owner = dict(
                pid=child.pid,
                created=psutil.Process(child.pid).create_time(),
                database=str(self.db),
                entry=str(ENTRY),
                port=port,
                offline=offline,
            )
            tmp = self.record.with_suffix(".tmp")
            tmp.write_text(json.dumps(owner))
            tmp.replace(self.record)
        except BaseException:
            # Only the child just created here can be terminated on a failed start.
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=self.stop_wait)
            raise
        return ep

    def stop(self, instance):
        import psutil

        if not instance:
            self.record.unlink(missing_ok=True)
            print("源码预览已停止。")
            return
        ep, process, _ = instance
        if not process.is_running() or identity() != ep:
            raise Problem("实例已变化，取消停止。")
        process.terminate()
        try:
            process.wait(timeout=self.stop_wait)
        except psutil.TimeoutExpired:
            raise Problem("预览退出超时，未强制终止。请检查日志。") from None
        if service_locked(self.db):
            raise Problem("工作库仍有其他实例占用，已停止后续操作。")
        self.record.unlink(missing_ok=True)
        print(f"已停止源码预览 PID {process.pid}。")

    def run(self, args):
        from scripts.check_local import open_dashboard

        command = args.command
        instance = self.inspect()
        if command == "stop":
            self.stop(instance)
            return 0
        if command == "sync-history":
            if instance and instance[2]["offline"]:
                raise Problem("预览处于离线模式。请先停止预览或切换为联网模式。")
            print(f"联网同步至预览库 {self.db}", flush=True)
            return subprocess.call(
                [
                    sys.executable,
                    str(ROOT / "scripts/sync_history.py"),
                    args.start.isoformat(),
                    args.end.isoformat(),
                    *(["--refresh"] if args.refresh else []),
                ],
                cwd=ROOT,
                env=dict(os.environ, GOLDPRICE_OFFLINE="0"),
            )
        if command in ("init-db", "cleanup-backfill"):
            if instance:
                raise Problem("请先停止源码预览再维护数据库。")
            options = (
                ["--init-db"]
                if command == "init-db"
                else [
                    "--cleanup-backfill",
                    "--created-after",
                    args.created_after,
                    "--created-before",
                    args.created_before,
                ]
            )
            if getattr(args, "dry_run", False):
                options.append("--dry-run")
            print(f"目标预览库 {self.db}", flush=True)
            return subprocess.call([sys.executable, str(ENTRY), *options], cwd=ROOT)
        if instance:
            ep, _, owner = instance
            offline, port = owner["offline"], owner["port"]
        elif command not in ("start", "restart"):
            print("源码预览未运行。可执行 ./manage.sh start --open")
            return 3
        else:
            offline = os.getenv("GOLDPRICE_OFFLINE") == "1"
            port = os.getenv("PORT", "8170")
        if command in ("start", "restart"):
            dependencies()
            new_mode = offline if args.offline is None else args.offline
            preferred = int(port if args.port is None else args.port)
            if not 1 <= preferred <= 65535:
                raise Problem("端口范围为 1 到 65535。")
            if (
                instance
                and command == "start"
                and (offline, port) != (new_mode, preferred)
            ):
                raise Problem("当前实例参数不同，请使用 restart 切换。")
            if instance and command == "restart":
                self.stop(instance)
            offline = new_mode
            if not instance or command == "restart":
                ep = self.start(offline, preferred)
        ok, feeds = health(ep)
        mode = "离线" if offline else "联网"
        print(
            f"源码预览 · {mode} · PID {ep['pid']} · 127.0.0.1:{ep['port']} · 服务{'就绪' if ok else '异常'}"
        )
        if command in ("status", "daemon-check"):
            print(f"预览库 {self.db}\n日志 {self.log}")
            print("行情", "  ".join(f"{k}={v}" for k, v in feeds.items()) or "等待报价")
        if not ok:
            return 1
        view = args.view if command == "open" else getattr(args, "open", None)
        if view:
            open_dashboard(ep, view)
        elif command in ("start", "restart"):
            print("执行 ./manage.sh open 授权打开今日。")
        return 0


def main():
    args = parse()
    os.umask(0o077)
    db = preview_path()
    manager = Preview(db)
    if args.command in ("config", "doctor"):
        print(
            f"Python {sys.executable}\n预览库 {db}\n日志 {manager.log}\n"
            f"首选端口 {os.environ.get('PORT', '8170')} · 系统通知关闭"
        )
        if args.command == "doctor":
            dependencies()
            db.parent.mkdir(parents=True, exist_ok=True)
            if not os.access(db.parent, os.W_OK):
                raise Problem("预览目录不可写。")
            print("依赖及目录检查通过。")
        return 0
    if args.command == "logs":
        if not manager.log.is_file():
            raise Problem("暂无预览日志。请先启动预览。")
        return subprocess.call(
            [
                "tail",
                "-n",
                str(args.lines),
                *([] if args.no_follow else ["-F"]),
                str(manager.log),
            ]
        )
    import psutil

    db.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(db.with_suffix(".manage.lock")):
        try:
            return manager.run(args)
        except psutil.Error as exc:
            raise Problem("无法验证或控制目标进程，未强制终止。") from exc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (
        ImportError,
        Problem,
        ValueError,
        OSError,
        subprocess.TimeoutExpired,
    ) as error:
        sys.exit(f"金衡 · {error}")
