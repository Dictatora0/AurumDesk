import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GITIGNORE = ROOT / ".gitignore"
MANAGE_SH = ROOT / "manage.sh"
SMOKE_TEST = ROOT / "scripts" / "smoke_test.sh"


def test_gitignore_exists_and_covers_generated_artifacts():
    assert GITIGNORE.exists(), ".gitignore should exist"
    content = GITIGNORE.read_text(encoding="utf-8")

    assert "__pycache__/" in content
    assert "*.py[cod]" in content
    assert ".pytest_cache/" in content
    assert ".ruff_cache/" in content
    assert ".venv*/" in content
    assert "logs/*.log" in content
    assert "logs/*.out" in content
    assert "logs/*.pid" in content
    assert "data/*.db" in content
    assert "data/backups/" in content


def invoke(*args, env=None):
    return subprocess.run(
        [str(MANAGE_SH), *args],
        env={**os.environ, "PYTHON_BIN": sys.executable, **(env or {})},
        cwd=ROOT.parent,
        text=True,
        capture_output=True,
        timeout=12,
    )


def test_commands_work_outside_checkout_and_keep_maintenance_options():
    result = invoke("help")
    assert result.returncode == 0
    for name in (
        "start",
        "stop",
        "restart",
        "status",
        "doctor",
        "daemon-check",
        "config",
        "cleanup-backfill",
        "open",
        "logs",
        "app",
        "init-db",
    ):
        assert name in result.stdout
    assert "detect_pid_by_port" not in MANAGE_SH.read_text()
    result = invoke("cleanup-backfill", "--help")
    assert result.returncode == 0
    for option in ("--created-after", "--created-before", "--dry-run"):
        assert option in result.stdout


def test_preview_config_uses_explicit_paths_and_does_not_print_secrets(tmp_path):
    db = tmp_path / "data with spaces" / "monitor.db"
    result = invoke(
        "config", env={"DATABASE_PATH": str(db), "REDIS_PASSWORD": "hidden-field"}
    )
    assert result.returncode == 0
    assert str(db) in result.stdout and "hidden-field" not in result.stdout
    assert not db.exists()


def test_preview_refuses_normal_working_database_even_through_alias(tmp_path):
    official = tmp_path / "Library/Application Support/GoldPrice"
    official.mkdir(parents=True)
    alias = tmp_path / "redirect"
    alias.symlink_to(official)
    result = invoke(
        "init-db",
        env={"HOME": str(tmp_path), "DATABASE_PATH": str(alias / "monitor.db")},
    )
    assert result.returncode != 0 and "正式" in result.stderr
    assert not list(official.iterdir())


@pytest.mark.parametrize(
    "args",
    [
        ("start", "--port", "0"),
        ("restart", "--port", "65536"),
        ("stop", "--all"),
        ("start", "--offline", "--live"),
        ("open", "https://example.com"),
        ("logs", "-2", "--no-follow"),
        ("sync-history", "2026-01-02", "2026-01-01"),
        ("cleanup-backfill", "--created-after", "2026-01-01"),
    ],
)
def test_invalid_input_fails_before_spawn_or_stop(args, tmp_path):
    result = invoke(*args, env={"DATABASE_PATH": str(tmp_path / "monitor.db")})
    assert result.returncode != 0
    assert not list(tmp_path.iterdir())


def test_smoke_defaults_to_isolation_and_explicit_live_mode():
    content = SMOKE_TEST.read_text(encoding="utf-8")
    for item in (
        "TemporaryDirectory",
        "GOLDPRICE_OFFLINE=1",
        "ENABLE_NOTIFICATION=false",
        "--live",
        "collect_job",
        "/api/health",
        "/api/price/current",
        "/api/v2/monitor",
        "/monitor",
    ):
        assert item in content
    assert "./manage.sh start" not in content


def test_open_dashboard_requests_a_fresh_ticket_without_printing_it(
    monkeypatch, capsys
):
    import webbrowser

    from scripts import check_local

    calls, opened = [], []

    def call(path, method):
        calls.append((path, method))
        return {"ticket": f"example-{len(calls)}"}

    monkeypatch.setattr(check_local, "client", lambda endpoint: call)
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    endpoint = {"port": 8123}
    for page in ("today", "funds"):
        check_local.open_dashboard(endpoint, page)
    with pytest.raises(ValueError):
        check_local.open_dashboard(endpoint, "//other")
    assert calls == [("/native/ticket", "POST")] * 2
    assert opened == [
        "http://127.0.0.1:8123/?open=menu&view=today#example-1",
        "http://127.0.0.1:8123/?open=menu&view=funds#example-2",
    ]
    output = capsys.readouterr()
    assert not output.out and not output.err
