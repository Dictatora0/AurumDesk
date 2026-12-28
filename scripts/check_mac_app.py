"""Exercise the installed-app launcher with disposable, independently signed menu apps."""

from pathlib import Path
import fcntl
import json
import os
import plistlib
import re
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def isolated_launcher(folder, identifier, locations, lock, polls=200):
    # Remove the real entry point entirely. Only the test identifier and test
    # directory can be passed into the normal control function.
    source = (ROOT / "scripts/mac_app.js").read_text()
    runner = folder / "test.js"
    runner.write_text(
        source[: source.index("function run(argv)")]
        + "function run(argv) { return control(argv[0], "
        + ", ".join(json.dumps(v) for v in (identifier, locations, str(lock)))
        + f", argv[1], {polls}); }}\n"
        + source[source.index("function control(") :]
    )
    assert "local.goldprice.monitor" not in runner.read_text()
    assert "monitor.instance" not in runner.read_text()
    return runner


def check(folder):
    identifier = f"local.aurumdesk.test.launcher.x{os.getpid()}"
    old = folder / "Old.app"
    link = folder / "Alias.app"
    new = folder / "New.app"
    rebuild = folder / "Rebuild.app"
    lock = folder / "monitor.lock"
    locations = [str(app) for app in (old, link, new, rebuild)]
    swift = folder / "main.swift"
    swift.write_text(
        """
import AppKit

let home = Bundle.main.bundleURL.deletingLastPathComponent()
let mode = (try? String(contentsOf:home.appendingPathComponent("mode"), encoding:.utf8)) ?? ""
if CommandLine.arguments.contains("--fake-backend") {
    let owner = getppid()
    let fd = open(home.appendingPathComponent("monitor.lock").path, O_CREAT|O_RDWR, 0o600)
    if mode != "no-lock" { precondition(flock(fd, LOCK_EX|LOCK_NB) == 0) }
    while getppid() == owner && owner != 1 { usleep(50_000) }
    exit(0)
}
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let child = Process()
if Bundle.main.object(forInfoDictionaryKey:"AurumDeskReadyProtocol") != nil {
    child.executableURL = Bundle.main.executableURL
    child.arguments = ["--fake-backend"]
    try child.run()
    Timer.scheduledTimer(withTimeInterval:0.10, repeats:true) { _ in
        if mode == "unresponsive" { return }
        let probe = home.appendingPathComponent("monitor.probe")
        guard let data = try? Data(contentsOf:probe),
              let query = try? JSONDecoder().decode(LauncherProbe.self, from:data) else { return }
        if ["stale", "wrong-child", "wrong-menu", "wrong-bundle"].contains(mode) {
            let reply: [String:Any] = [
                "pid":mode == "wrong-menu" ? 1 : getpid(),
                "service":mode == "wrong-child" ? getppid() : child.processIdentifier,
                "bundle":mode == "wrong-bundle" ? "/different.app" : Bundle.main.bundleURL.path,
                "request":mode == "stale" ? UUID().uuidString : query.request.uuidString]
            try? JSONSerialization.data(withJSONObject:reply).write(
                to:home.appendingPathComponent("monitor.ready"), options:.atomic)
        } else {
            LauncherProbe.respond(home:home, child:child, servicePID:child.processIdentifier)
        }
    }
}
app.run()
"""
    )
    binary = folder / "TestMenu"
    subprocess.run(
        [
            "xcrun",
            "swiftc",
            "-module-cache-path",
            folder / "swift-cache",
            ROOT / "macos/AurumDesk/MonitoringPolicy.swift",
            swift,
            "-o",
            binary,
        ],
        check=True,
    )

    def install(app, version, build):
        contents = app / "Contents"
        (contents / "MacOS").mkdir(parents=True, exist_ok=True)
        exe = contents / "MacOS/TestMenu"
        exe.write_bytes(binary.read_bytes())
        exe.chmod(0o755)
        (contents / "Info.plist").write_bytes(
            plistlib.dumps(
                dict(
                    **({"AurumDeskReadyProtocol": "1"} if app != old else {}),
                    CFBundleExecutable="TestMenu",
                    CFBundleIdentifier=identifier,
                    CFBundlePackageType="APPL",
                    LSUIElement=True,
                    CFBundleShortVersionString=version,
                    CFBundleVersion=str(build),
                )
            )
        )
        subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)

    runner = isolated_launcher(folder, identifier, locations, lock, polls=16)
    secret = "synthetic-credential-should-never-appear"
    (folder / "monitor.instance").write_text(json.dumps({"token": secret}))

    def command(action, *args, fail=None):
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", runner, action, *args],
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert secret not in result.stdout + result.stderr
        if fail:
            assert result.returncode != 0 and fail in result.stderr, result.stderr
        else:
            assert not result.returncode, result.stderr
        return result.stdout.strip()

    def pid(status):
        return int(re.search(r"PID (\d+)", status)[1])

    def selected(status):
        # Foundation may shorten /private/var to /var on macOS.
        path = next(field for field in status.split(" · ") if field.startswith("/"))
        return Path(path.strip()).resolve()

    install(old, "1.9.8", 99)
    link.symlink_to(old.name)
    try:
        assert "已停止" in command("status")
        legacy = command("start")
        assert "后台就绪未验证" in legacy
        initial = pid(legacy)
        assert pid(command("start")) == initial
        install(new, "1.10.0", 9)
        assert "可切换至 1.10.0" in command("status")
        assert pid(command("status")) == initial
        switched = command("start")
        assert pid(switched) != initial and selected(switched) == new, switched
        assert "后台已就绪" in switched
        command("exclude", new, fail="请先停止")
        install(rebuild, "1.10.0", 10)
        bad = rebuild / "Contents/Info.plist"
        original = bad.read_bytes()
        bad.write_bytes(original + b"\n")
        command("start", fail="签名校验失败")
        assert pid(command("status")) == pid(switched)
        bad.write_bytes(original)
        latest = command("restart")
        assert "构建 10" in latest and selected(latest) == rebuild, latest
        assert pid(command("start")) == pid(latest)
        assert "已停止" in command("stop")
        # Simulate an old backend that still owns the database after its app quit.
        with lock.open("w") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            command("exclude", rebuild, fail="请先停止")
            pending = subprocess.Popen(
                ["/usr/bin/osascript", "-l", "JavaScript", runner, "start"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(1)
            assert pending.poll() is None and "已停止" in command("status")
        out, err = pending.communicate(timeout=20)
        assert pending.returncode == 0 and selected(out) == rebuild, (out, err)
        command("stop")
        mode = folder / "mode"
        for fault in (
            "unresponsive",
            "stale",
            "wrong-child",
            "wrong-menu",
            "wrong-bundle",
            "no-lock",
        ):
            mode.write_text(fault)
            command("start", fail="后台未就绪")
            assert selected(command("status")) == rebuild
            command("stop")
        mode.unlink()
        command("exclude", folder / "Other.app", fail="未找到")
        assert "已排除" in command("exclude", rebuild)
        assert "已排除" in command("status")
        assert selected(command("start")) == new
        command("stop")
        assert "已恢复候选" in command("restore", rebuild)
        assert selected(command("start")) == rebuild
        command("stop")
        for unavailable in (link, new, rebuild):
            command("exclude", unavailable)
        command("start", fail="全部安装版均已排除")
        command("restore", old)
        assert selected(command("start")) == old
        exclusions = folder / "launcher-exclusions.json"
        saved = exclusions.read_bytes()
        exclusions.write_text("{")
        command("restart", fail="排除记录损坏")
        assert selected(command("stop")) == old
        exclusions.write_bytes(saved)
        # A new build installed at a previously excluded path is a new candidate.
        install(rebuild, "1.10.0", 11)
        replacement = command("start")
        assert selected(replacement) == rebuild and "构建 11" in replacement
        assert not (folder / "monitor.probe").exists()
        assert not (folder / "monitor.ready").exists()
        print(
            "Mac launch: versions, aliases, signature, restart, service lock, "
            "fresh backend reply, PID checks and explicit exclusion/restore OK"
        )
    finally:
        command("stop")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="test launch ") as directory:
        check(Path(directory).resolve())
