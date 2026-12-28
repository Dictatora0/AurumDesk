// macOS JavaScript for Automation. Launch by canonical path to avoid unrelated
// build copies registered with Launch Services under the same bundle ID.
ObjC.import("AppKit");
ObjC.bindFunction("flock", ["int", ["int", "int"]]);

function compareVersions(a, b) {
  const left = a.split(".").map(Number), right = b.split(".").map(Number);
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    const difference = (left[i] || 0) - (right[i] || 0);
    if (difference) return difference;
  }
  return 0;
}

function compareReleases(a, b) {
  return compareVersions(a.version, b.version) || compareVersions(a.build, b.build);
}

function latestInstalled(candidates, active) {
  // Prefer the running copy on ties. A symlink and its target count only once.
  return candidates.reduce((best, item) =>
    compareReleases(item, best) > 0 ? item : best, active || candidates[0]);
}

function serviceBusy(path) {
  const exclusiveNonblocking = 2 | 4;
  if (!$.NSFileManager.defaultManager.fileExistsAtPath(path)) return false;
  const file = $.NSFileHandle.fileHandleForReadingAtPath(path);
  if (!file || file.isNil()) throw Error("无法核对工作库锁。");
  const free = $.flock(file.fileDescriptor, exclusiveNonblocking) === 0;
  file.closeFile;
  return !free;
}

// The menu bar can disappear while its service is still shutting down.
function waitForServiceExit(path) {
  for (let i = 0; i < 100; i++) {
    if (!serviceBusy(path)) return;
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.15));
  }
  throw Error("工作库仍由后台占用，未强制退出或启动其他版本。请稍后重试。");
}

function readJSON(path) {
  if (!$.NSFileManager.defaultManager.fileExistsAtPath(path)) return null;
  const value = $.NSString.stringWithContentsOfFileEncodingError(path, $.NSUTF8StringEncoding, null);
  return JSON.parse(ObjC.unwrap(value));
}

function saveJSON(path, data) {
  if (!$(JSON.stringify(data)).writeToFileAtomicallyEncodingError(path, true, $.NSUTF8StringEncoding, null))
    throw Error("无法保存启动器记录，请检查工作目录权限。");
}

function childMatches(pid, parent) {
  if (!Number.isInteger(pid) || pid <= 0 || pid === parent) return false;
  const check = $.NSTask.alloc.init;
  check.launchPath = "/bin/ps";
  check.arguments = ["-p", String(pid), "-o", "ppid="];
  const pipe = $.NSPipe.pipe;
  check.standardOutput = pipe;
  check.launch;
  check.waitUntilExit;
  if (check.terminationStatus !== 0) return false;
  const output = pipe.fileHandleForReading.readDataToEndOfFile;
  return Number(ObjC.unwrap($.NSString.alloc.initWithDataEncoding(output, $.NSUTF8StringEncoding))) === parent;
}

function waitForBackend(active, current, home, lock, polls) {
  const request = ObjC.unwrap($.NSUUID.UUID.UUIDString);
  const pid = Number(active.app.processIdentifier);
  const probe = home + "/monitor.probe", ready = home + "/monitor.ready";
  saveJSON(probe, {request, pid});
  try {
    for (let i = 0; i < polls; i++) {
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.15));
      const now = current();
      if (!now || now.release !== active.release || Number(now.app.processIdentifier) !== pid) break;
      let reply;
      try { reply = readJSON(ready); } catch (_) { continue; }
      if (!reply || reply.request !== request) continue;
      if (reply.pid !== pid || reply.bundle !== active.release.path) break;
      if (!serviceBusy(lock)) continue;
      if (childMatches(reply.service, pid)) return;
      break;
    }
    throw Error("后台未就绪，未自动回退。请检查启动日志和工作库版本，回退前先停止应用。");
  } finally {
    // Never remove another launcher's concurrent request.
    for (const file of [probe, ready]) {
      try {
        const value = readJSON(file);
        if (value && value.request === request) $.NSFileManager.defaultManager.removeItemAtPathError(file, null);
      } catch (_) {}
    }
  }
}

function run(argv) {
  const command = argv[0] || "status";
  if (!(argv.length <= 1 && ["start", "stop", "restart", "status"].includes(command)) &&
      !(argv.length === 2 && ["exclude", "restore"].includes(command)))
    throw Error("用法：./manage.sh app start|stop|restart|status 或 ./manage.sh app exclude|restore 安装路径");

  const id = "local.goldprice.monitor";
  const home = ObjC.unwrap($.NSHomeDirectory());
  const locations = [home+"/Applications/GoldPrice.app",home+"/Applications/AurumDesk.app",
                     "/Applications/AurumDesk.app","/Applications/GoldPrice.app"];
  const lock = home + "/Library/Application Support/GoldPrice/monitor.lock";
  return control(command, id, locations, lock, argv[1], 200);
}

function control(command, id, locations, lock, requested, polls) {
  const resolve = path => ObjC.unwrap(path.stringByResolvingSymlinksInPath);
  const candidates = [];
  for (const location of locations) {
    const path = resolve($(location));
    if (candidates.some(item => item.path === path)) continue;
    const bundle = $.NSBundle.bundleWithPath(path);
    if (!bundle || ObjC.unwrap(bundle.bundleIdentifier) !== id) continue;
    const version = ObjC.unwrap(bundle.objectForInfoDictionaryKey("CFBundleShortVersionString"));
    const build = ObjC.unwrap(bundle.objectForInfoDictionaryKey("CFBundleVersion")) || "0";
    if (!/^\d+(\.\d+)*$/.test(version) || !/^\d+(\.\d+)*$/.test(build)) continue;
    const protocol = ObjC.unwrap(bundle.objectForInfoDictionaryKey("AurumDeskReadyProtocol"));
    candidates.push({path, version, build, protocol});
  }
  if (!candidates.length) throw Error("未找到已安装的金衡。请查看 docs/mac-monitor.md 的安装步骤。");

  function current() {
    const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(id);
    if (Number(apps.count) > 1) throw Error("检测到多份金衡，未执行操作。请从各自菜单栏退出多余实例。");
    if (Number(apps.count) === 0) return null;
    const app = apps.objectAtIndex(0);
    const release = candidates.find(item => item.path === resolve(app.bundleURL.path));
    if (!release) throw Error("运行中的金衡不在安装目录，未执行操作。");
    return {app, release};
  }

  function waitFor(target) {
    for (let i = 0; i < 100; i++) {
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.15));
      const active = current();
      if (!target && !active) return null;
      if (target && active && active.app.finishedLaunching) {
        if (active.release !== target) throw Error("实际启动路径与选定版本不符，请检查安装目录。");
        return active;
      }
    }
    throw Error("等待菜单栏状态更新超时，请检查应用和 startup.log。");
  }

  let active = current();
  const stopped = command === "stop" && active && active.release;
  const home = ObjC.unwrap($(lock).stringByDeletingLastPathComponent);
  const list = home + "/launcher-exclusions.json";
  const label = item => item.version + "（构建 " + item.build + "）";
  const same = (x, y) => x.path === y.path && x.version === y.version && x.build === y.build;
  let disabled = [];
  if (command !== "stop" && $.NSFileManager.defaultManager.fileExistsAtPath(list)) {
    try {
      disabled = readJSON(list);
      const numeric = value => typeof value === "string" && /^\d+(\.\d+)*$/.test(value);
      if (!Array.isArray(disabled) || !disabled.every(x => x && typeof x.path === "string" &&
          x.path.startsWith("/") && numeric(x.version) && numeric(x.build))) throw Error();
    } catch (_) {
      throw Error("安装版排除记录损坏，未选择版本。请检查 " + list);
    }
  }
  if (command === "exclude" || command === "restore") {
    if (active || serviceBusy(lock)) throw Error("请先停止菜单栏和后台服务，再调整候选版本。");
    const item = candidates.find(x => x.path === resolve($(requested).stringByExpandingTildeInPath));
    if (!item) throw Error("未找到指定安装版，请核对完整路径。");
    disabled = disabled.filter(x => !same(x, item));
    if (command === "exclude") disabled.push({path:item.path, version:item.version, build:item.build});
    if (!$.NSFileManager.defaultManager.createDirectoryAtPathWithIntermediateDirectoriesAttributesError(
        home, true, $({NSFilePosixPermissions:448}), null)) throw Error("无法创建工作目录。");
    saveJSON(list, disabled);
    return (command === "exclude" ? "已排除 " : "已恢复候选 ") + label(item) + " · " + item.path +
           " · 未启动应用或还原数据库";
  }
  const excluded = candidates.filter(item => disabled.some(x => same(x, item)));
  const eligible = candidates.filter(item => !excluded.includes(item));
  const target = latestInstalled(eligible, active && eligible.includes(active.release) && active.release);
  const launch = command === "start" || command === "restart";
  if (launch && !target) throw Error("全部安装版均已排除，请先用 app restore 恢复候选。");
  if (launch && target.protocol && target.protocol !== "1") throw Error("无法核对该版本的后台协议，未执行切换。");
  const switching = active && target !== active.release;
  if (launch && (!active || switching || command === "restart")) {
    // Validate the selected copy before ending the running one.
    const check = $.NSTask.alloc.init;
    check.launchPath = "/usr/bin/codesign";
    check.arguments = ["--verify", "--deep", "--strict", target.path];
    check.launch;
    check.waitUntilExit;
    if (check.terminationStatus !== 0) throw Error("最新安装版签名校验失败，未执行切换。");
  }
  if (active && (command === "stop" || command === "restart" || (launch && switching))) {
    if (!active.app.terminate) throw Error("应用未接受正常退出请求，请在菜单栏中退出。");
    active = waitFor(null);
    waitForServiceExit(lock);
  } else if (!active && launch) {
    waitForServiceExit(lock);
  }
  if (!active && launch) {
    if (!$.NSWorkspace.sharedWorkspace.launchApplication(target.path))
      throw Error("无法启动 " + target.path);
    active = waitFor(target);
  }
  let health = "";
  if (launch && target.protocol === "1") {
    waitForBackend(active, current, home, lock, polls);
    health = " · 后台已就绪";
  } else if (launch) health = " · 旧版后台就绪未验证";
  if (command === "stop" && !stopped) return "AurumDesk · 菜单栏已停止";
  const release = active ? active.release : stopped || target;
  const state = active ? "菜单栏运行中 PID " + active.app.processIdentifier : "菜单栏已停止";
  const update = active && target && active.release !== target ? " · 可切换至 " + label(target) : "";
  const skipped = excluded.map(item => " · 已排除 " + label(item) + " " + item.path).join("");
  if (!release) return "全部安装版均已排除 · " + state + skipped;
  return "AurumDesk " + label(release) + " · " + state + health + " · " + release.path + update + skipped;
}
