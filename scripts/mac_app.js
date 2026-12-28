// Run with macOS JavaScript for Automation. Do not send events to a bare app name:
// it can start a stopped app, or target a build copy with the same bundle ID.
ObjC.import("AppKit");

function run(argv) {
  const command = argv[0] || "status";
  if (argv.length > 1 || !["start","stop","restart","status"].includes(command))
    throw Error("用法：./manage.sh app start|stop|restart|status");

  const id = "local.goldprice.monitor";
  const home = ObjC.unwrap($.NSHomeDirectory());
  const locations = [home+"/Applications/GoldPrice.app",home+"/Applications/AurumDesk.app",
                     "/Applications/AurumDesk.app","/Applications/GoldPrice.app"];
  const unwrapPath = path => ObjC.unwrap(path.stringByResolvingSymlinksInPath);
  const candidates = locations.filter(path => {
    const bundle = $.NSBundle.bundleWithPath(path);
    return bundle && ObjC.unwrap(bundle.bundleIdentifier) === id;
  }).map(path => unwrapPath($(path)));
  if (!candidates.length) throw Error("未找到已安装的金衡。请查看 docs/mac-monitor.md 的安装步骤。");

  function current() {
    const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(id);
    if (apps.count > 1) throw Error("检测到多份金衡，未执行操作。请从各自菜单栏退出多余实例。");
    if (Number(apps.count) === 0) return null;
    const app = apps.objectAtIndex(0);
    if (!candidates.includes(unwrapPath(app.bundleURL.path)))
      throw Error("运行中的金衡不在安装目录，未执行操作。");
    return app;
  }
  function waitFor(running) {
    for (let i=0; i<100; i++) {
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.15));
      const app = current();
      if (!!app === running && (!app || app.finishedLaunching)) return app;
    }
    throw Error("等待菜单栏状态更新超时，请检查应用和 startup.log。");
  }

  let app = current();
  const path = app ? unwrapPath(app.bundleURL.path) : candidates[0];
  const version = ObjC.unwrap($.NSBundle.bundleWithPath(path).objectForInfoDictionaryKey("CFBundleShortVersionString"));
  if (app && (command === "stop" || command === "restart")) {
    if (!app.terminate) throw Error("应用未接受正常退出请求，请在菜单栏中退出。");
    app = waitFor(false);
  }
  if (!app && (command === "start" || command === "restart")) {
    if (!$.NSWorkspace.sharedWorkspace.launchApplication(path)) throw Error("无法启动 "+path);
    app = waitFor(true);
  }
  return "AurumDesk "+version+" · "+(app ? "菜单栏运行中 PID "+app.processIdentifier : "菜单栏已停止")+" · "+path;
}
