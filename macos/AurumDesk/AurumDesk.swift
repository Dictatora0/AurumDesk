import SwiftUI
import ServiceManagement
import Network
import UserNotifications
import IOKit.ps
import IOKit.pwr_mgt

struct Endpoint: Decodable, Equatable {
    let pid: Int32
    let port: Int
    let token: String
    var host: String { "http://127.0.0.1:\(port)" }
}

struct Quote: Decodable, Equatable {
    let price: Double?
    let state: String
    let ts: Double?
    let contract: String?
    var status: String {
        ["closed":"休市", "missing":"暂无报价", "stale":"已停更", "live":"更新中",
         "error":"采集失败", "unavailable":"暂不可比"][state] ?? state
    }
    func value(for key: String) -> String {
        guard let price, state != "unavailable" else { return "—" }
        return String(format:key == "USD/CNY" ? "%.4f" : "%.2f", price)
    }
}

struct Notice: Decodable, Equatable {
    let id: Int
    let created: Double
    let status: String
    var label: String {
        ["pending":"等待提交", "sending":"提交中", "submitted":"已提交", "denied":"权限被拒",
         "unknown":"回执未知", "failed":"提交失败", "expired":"已过期"][status] ?? status
    }
}

struct MenuTask: Decodable, Equatable, Identifiable {
    let id: Int
    let at: Double
    let symbol: String
}

struct Markets: Decodable, Equatable {
    let collection: String
    let tasks: [MenuTask]
    let latest_notice: Notice?
    let items: [String: Quote]
    let start: String
    let end: String
    let spread: Double?
    let notify: Bool
}
struct Job: Decodable { let pid: Int32?; let markets: Markets?; let id: Int?; let attempt: Int?; let title: String?; let body: String?; let plan_id: Int? }
struct Ticket: Decodable { let ticket: String }
private enum ServiceError: Error { case busy }

@MainActor
final class Monitor: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    #if AURUMDESK_REHEARSAL
    // Test-only builds live next to their synthetic database. A production
    // binary has no runtime override for this path or for its service.
    let home = Bundle.main.bundleURL.deletingLastPathComponent()
    #else
    // Keep the original data directory and bundle ID across the rename.
    let home = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/GoldPrice")
    #endif
    var endpoint: Endpoint?
    var process: Process?
    var timer: Timer?
    var checking = false
    private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        return URLSession(configuration:config)
    }()
    private let shanghaiClock: DateFormatter = {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier:"en_US_POSIX")
        fmt.timeZone = TimeZone(identifier:"Asia/Shanghai")
        fmt.dateFormat = "HH:mm"
        return fmt
    }()
    private let quoteClock: DateFormatter = {
        let clock = DateFormatter()
        clock.locale = Locale(identifier:"zh_CN")
        clock.timeZone = TimeZone(identifier:"Asia/Shanghai")
        clock.dateFormat = "MM-dd HH:mm:ss"
        return clock
    }()
    private var lastLoginCheck = Date.distantPast
    @Published var needsLoginApproval = false
    private let pathMonitor = NWPathMonitor()
    private var transitions = TransitionBuffer()
    private var pendingReceipt: (peer: Endpoint, path: String)?
    private var requests = DashboardRequests()
    @Published private(set) var canRetry = false
    private var firstPowerCheck = true
    private var transitionCount = 0
    @Published var network = "unknown"
    var restarts = 0
    var assertion: IOPMAssertionID = 0
    var stamp = Date.distantPast
    @Published var markets: Markets?
    @Published var status = "正在连接…"
    @Published var permission = "pending"
    @Published var powered = false
    @Published var keepingAwake = false
    @Published var login = false
    @Published var overnight = UserDefaults.standard.bool(forKey:"overnight") {
        didSet {
            UserDefaults.standard.set(overnight,forKey:"overnight")
            transitions.append(overnight ? "overnight_on" : "overnight_off")
            updatePower()
        }
    }

    var permissionLabel: String {
        let label = ["authorized":"已授权", "denied":"权限被拒", "pending":"等待授权"][permission] ?? "待确认"
        return "系统通知 · " + label + (markets?.notify == false ? "（应用内已关闭）" : "")
    }

    func label(_ key: String) -> String {
        let name = ["Au99.99":"Au", "XAU/USD":"现货", "XAU/CNY":"折算", "USD/CNY":"汇率", "GC":"期金"][key] ?? "Au"
        guard let q = markets?.items[key] else { return name + " —" }
        return name + " " + q.value(for:key) + (q.state == "live" ? "" : " ·")
    }

    func time(_ ts: Double?) -> String {
        guard let ts else { return "暂无时间" }
        return quoteClock.string(from:Date(timeIntervalSince1970:ts))
    }

    override init() {
        super.init()
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        try? FileManager.default.createDirectory(at:home,withIntermediateDirectories:true,
                                                attributes:[.posixPermissions:0o700])
        transitions.append("start")
        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didWakeNotification, NSWorkspace.willSleepNotification,
                     NSWorkspace.screensDidSleepNotification, NSWorkspace.screensDidWakeNotification] {
            workspace.addObserver(self,selector:#selector(workspaceChanged(_:)),name:name,object:nil)
        }
        pathMonitor.pathUpdateHandler = { [weak self] path in
            let available = path.status == .satisfied
            Task { @MainActor in self?.networkChanged(available) }
        }
        pathMonitor.start(queue: DispatchQueue(label:"local.goldprice.path"))
        NotificationCenter.default.addObserver(self,selector:#selector(shutdown),
            name:NSApplication.willTerminateNotification,object:nil)
        #if !AURUMDESK_REHEARSAL
        if !UserDefaults.standard.bool(forKey:"loginConfigured") {
            setLogin(true)
        }
        refreshLogin()
        Task {
            let settings = await center.notificationSettings()
            if settings.authorizationStatus == .notDetermined {
                _ = try? await center.requestAuthorization(options:[.alert,.sound])
            }
        }
        #endif
        tick()
        timer = Timer.scheduledTimer(withTimeInterval:3, repeats:true) { [weak self] _ in
            Task { @MainActor in self?.tick() }
        }
    }

    func setLogin(_ value: Bool) {
        #if !AURUMDESK_REHEARSAL
        do {
            if value { try SMAppService.mainApp.register() }
            else { try SMAppService.mainApp.unregister() }
            UserDefaults.standard.set(true,forKey:"loginConfigured")
        } catch { status = "请检查系统登录项" }
        refreshLogin()
        #endif
    }

    private func refreshLogin() {
        let state = SMAppService.mainApp.status
        if login != (state == .enabled) { login = state == .enabled }
        if needsLoginApproval != (state == .requiresApproval) {
            needsLoginApproval = state == .requiresApproval
        }
        lastLoginCheck = Date()
    }

    func launch() {
        if process?.isRunning == true { return }
        guard restarts < 4 else { status = "后台启动失败，请检查日志"; return }
        restarts += 1
        let child = Process()
        child.executableURL = Bundle.main.resourceURL!.appendingPathComponent("service/AurumDeskService")
        child.currentDirectoryURL = home
        var env = ProcessInfo.processInfo.environment
        for name in ["DATABASE_PATH","GOLDPRICE_LEGACY","GOLDPRICE_OFFLINE","GOLDPRICE_PREVIEW","GOLDPRICE_HOME","PYTHONPATH","PYTHONHOME"] {
            env.removeValue(forKey:name)
        }
        env["GOLDPRICE_ENV_FILE"] = ""
        #if AURUMDESK_REHEARSAL
        env["GOLDPRICE_HOME"] = home.path
        env["DATABASE_PATH"] = home.appendingPathComponent("monitor.db").path
        env["GOLDPRICE_OFFLINE"] = "1"
        env["ENABLE_NOTIFICATION"] = "false"
        #endif
        env["GOLDPRICE_PARENT"] = String(ProcessInfo.processInfo.processIdentifier)
        child.environment = env
        let log = home.appendingPathComponent("startup.log")
        if !FileManager.default.fileExists(atPath:log.path) {
            FileManager.default.createFile(atPath:log.path,contents:nil)
        }
        if let handle = try? FileHandle(forWritingTo:log) {
            _ = try? handle.seekToEnd()
            child.standardError = handle
            child.standardOutput = handle
        }
        do { try child.run(); process = child }
        catch { status = "无法启动后台服务" }
    }

    func request<T:Decodable>(_ path:String, _ type:T.Type, post:Bool = false, events:[MacTransition]? = nil) async throws -> T {
        guard let peer = endpoint, let url = URL(string:peer.host+path) else {throw URLError(.badURL)}
        var req = URLRequest(url:url, cachePolicy:.reloadIgnoringLocalCacheData,timeoutInterval:4)
        req.setValue("Bearer "+peer.token, forHTTPHeaderField:"Authorization")
        if post { req.httpMethod = "POST" }
        if let events {
            req.setValue("application/json",forHTTPHeaderField:"Content-Type")
            req.httpBody = try JSONEncoder().encode(events)
        }
        let (data,res) = try await session.data(for:req)
        if (res as? HTTPURLResponse)?.statusCode == 503 { throw ServiceError.busy }
        guard (res as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        return try JSONDecoder().decode(type,from:data)
    }

    // Retry the attempt-specific receipt, never the system notification.
    private func flushReceipt() async throws {
        guard let receipt = pendingReceipt else { return }
        if receipt.peer == endpoint {
            _ = try await request(receipt.path, Job.self, post:true)
        }
        pendingReceipt = nil
    }

    func tick() {
        updatePower()
        openPending()
        guard !checking else {return}
        checking = true
        Task {
            defer { checking = false }
            do {
                if endpoint == nil {
                    let info = try Data(contentsOf:home.appendingPathComponent("monitor.instance"))
                    endpoint = try JSONDecoder().decode(Endpoint.self,from:info)
                }
                guard let peer = endpoint else { throw URLError(.badURL) }
                try await flushReceipt()
                if abs(Date().timeIntervalSince(lastLoginCheck)) >= 30 { refreshLogin() }
                let center = UNUserNotificationCenter.current()
                let auth = await center.notificationSettings()
                let allowed: String
                switch auth.authorizationStatus {
                case .authorized,.provisional: allowed = "authorized"
                case .denied: allowed = "denied"
                default: allowed = "pending"
                }
                if permission != allowed { permission = allowed }
                let power = keepingAwake ? "awake" : (powered ? "idle" : "battery")
                let flags = "pid=\(peer.pid)&permission=\(permission)&power=\(power)&login=\(login)&overnight=\(overnight)&network=\(network)"
                let batch = transitions.pending
                let generation = transitionCount
                let job = try await request("/native/claim?"+flags,Job.self,post:true,events:batch)
                guard job.pid == peer.pid, let latest = job.markets else {
                    throw URLError(.badServerResponse)
                }
                stamp = Date()
                restarts = 0
                LauncherProbe.respond(home:home, child:process, servicePID:peer.pid)
                if generation == transitionCount && latest != markets { markets = latest }
                if status != latest.collection { status = latest.collection }
                openPending()
                transitions.acknowledge(batch)
                if let id = job.id, let title = job.title, let body = job.body {
                    let result: String
                    if generation != transitionCount {
                        // An in-flight response may contain a pre-sleep price.
                        result = "unknown"
                    } else if permission == "authorized" {
                        let content = UNMutableNotificationContent()
                        content.title = title
                        content.body = body
                        content.userInfo = ["notification": id]
                        if let plan = job.plan_id { content.userInfo["plan"] = plan }
                        content.sound = .default
                        do {
                            try await center.add(UNNotificationRequest(identifier:"GoldPrice-\(id)",content:content,trigger:nil))
                            result = "submitted"
                        } catch { result = "failed" }
                    } else { result = permission == "denied" ? "denied" : "failed" }
                    let attempt = job.attempt.map { "&attempt=\($0)" } ?? ""
                    pendingReceipt = (peer, "/native/ack/\(id)?result="+result+attempt)
                    try await flushReceipt()
                }
            } catch ServiceError.busy {
                // The service is alive. Keep this batch for the next poll.
                if abs(Date().timeIntervalSince(stamp)) > 15 { markets = nil }
                status = "数据库正忙，稍后自动重试"
            } catch {
                endpoint = nil
                markets = nil
                status = "正在恢复连接…"
                launch()
            }
        }
    }

    func updatePower() {
        var ac = false
        if let info = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
           let source = IOPSGetProvidingPowerSourceType(info)?.takeUnretainedValue() {
            ac = source as String == kIOPSACPowerValue
        }
        if firstPowerCheck || ac != powered {
            transitions.append(ac ? "ac" : "battery")
            firstPowerCheck = false
        }
        if powered != ac { powered = ac }
        if ac, overnight, let m=markets, MonitoringPolicy.stayAwake(at:shanghaiClock.string(from:Date()), start:m.start,
                end:m.end, ac:ac, enabled:overnight, secondsSinceContact:Date().timeIntervalSince(stamp)) {
            if !keepingAwake {
                keepingAwake = IOPMAssertionCreateWithName(kIOPMAssertionTypePreventUserIdleSystemSleep as CFString,
                    IOPMAssertionLevel(kIOPMAssertionLevelOn),"AurumDesk 夜间监控" as CFString,&assertion)==kIOReturnSuccess
                if keepingAwake { transitions.append("assert_on") }
            }
        } else { releasePower() }
    }

    func releasePower() {
        if keepingAwake && IOPMAssertionRelease(assertion) == kIOReturnSuccess {
            keepingAwake = false
            transitions.append("assert_off")
        }
    }

    @objc private func workspaceChanged(_ note:Notification) {
        switch note.name {
        case NSWorkspace.willSleepNotification:
            transitionCount += 1
            transitions.append("sleep")
        case NSWorkspace.didWakeNotification:
            transitionCount += 1
            transitions.append("wake")
            markets = nil
            stamp = .distantPast
        case NSWorkspace.screensDidSleepNotification: transitions.append("screen_off")
        case NSWorkspace.screensDidWakeNotification: transitions.append("screen_on")
        default: return
        }
        tick()
    }

    private func networkChanged(_ available:Bool) {
        let next = available ? "online" : "offline"
        if next == network { return }
        if !available || network == "offline" {
            transitionCount += 1
            transitions.append(available ? "reconnected" : "offline")
        }
        network = next
        tick()
    }

    @objc func shutdown() {
        pathMonitor.cancel()
        timer?.invalidate()
        releasePower()
        if process?.isRunning == true { process?.terminate() }
    }

    func dashboard(_ target: Dashboard = .monitor) {
        requests.add(target, now:Date.timeIntervalSinceReferenceDate)
        if endpoint == nil { restarts = 0; tick() }
        else { openPending() }
    }

    func retryDashboards() {
        requests.retryTimedOut(now:Date.timeIntervalSinceReferenceDate)
        restarts = 0
        tick()
    }

    private func openPending() {
        let target = requests.begin(ready:markets != nil && endpoint != nil,
                                    now:Date.timeIntervalSinceReferenceDate)
        let timedOut = !requests.retry.isEmpty
        if canRetry != timedOut { canRetry = timedOut }
        guard let target, let peer = endpoint else { return }
        Task {
            var opened = false
            if let ticket = try? await request("/native/ticket", Ticket.self, post:true),
               peer == endpoint, let url = URL(string:peer.host + target.location + ticket.ticket) {
                opened = NSWorkspace.shared.open(url)
            }
            requests.finish(opened:opened)
            if opened { openPending() }
        }
    }

    nonisolated func userNotificationCenter(_ center:UNUserNotificationCenter,
        didReceive response:UNNotificationResponse) async {
        let target = Dashboard.clicked(response.notification.request.content.userInfo)
        await dashboard(target)
    }

    nonisolated func userNotificationCenter(_ center:UNUserNotificationCenter,
        willPresent notification:UNNotification) async -> UNNotificationPresentationOptions { [.banner,.sound] }
}

@main
struct AurumDeskApp: App {
    @StateObject var model = Monitor()
    @AppStorage("primaryQuote") private var primary = "Au99.99"
    private let symbols = ["Au99.99","XAU/USD","USD/CNY","XAU/CNY","GC"]
    private let labels = ["Au99.99":"国内 Au99.99", "XAU/USD":"国际现货", "USD/CNY":"美元汇率",
                          "XAU/CNY":"折算价", "GC":"纽约期金"]

    var body: some Scene {
        MenuBarExtra {
            Text("AurumDesk 金衡 · " + model.status)
            Text(model.permissionLabel)
            if model.canRetry {
                Button("打开超时 · 重试上次操作") { model.retryDashboards() }
            }
            Divider()
            Text("黄金行情 · 北京时间")
            ForEach(symbols, id:\.self) { key in
                if let quote = model.markets?.items[key] {
                    Button("\(labels[key] ?? key)   \(quote.value(for:key))   \(model.time(quote.ts)) · \(quote.status)") {
                        model.dashboard()
                    }
                }
            }
            if let spread = model.markets?.spread { Text(String(format:"内外价差   %+.2f 元/克",spread)) }
            Picker("菜单栏主价", selection:$primary) {
                ForEach(symbols, id:\.self) { key in Text(labels[key] ?? key).tag(key) }
            }
            Divider()
            Button("今日") { model.dashboard(.today) }.keyboardShortcut("t")
            ForEach(model.markets?.tasks ?? []) { item in
                Button("待办 · \(labels[item.symbol] ?? item.symbol)   \(model.time(item.at)) · #\(item.id)") {
                    model.dashboard(.event(item.id))
                }
            }
            if let notice = model.markets?.latest_notice {
                Button("最近通知 · \(notice.label)   \(model.time(notice.created))") {
                    model.dashboard(.notification(notice.id))
                }
            }
            Button("打开个人账本") {model.dashboard(.ledger)}.keyboardShortcut("l")
            Button("黄金 ETF 与联接基金") {model.dashboard(.funds)}
            Button("周报与复盘") {model.dashboard(.review)}
            Button("打开行情看板") {model.dashboard()}.keyboardShortcut("o")
            Toggle("登录时启动",isOn:Binding(get:{model.login},set:{model.setLogin($0)}))
            if model.needsLoginApproval {
                Button("在系统设置中允许登录项") {SMAppService.openSystemSettingsLoginItems()}
            }
            Toggle("接电时夜间持续监控",isOn:$model.overnight)
            Text(model.keepingAwake ? "夜间监控已生效" : model.powered ? "已接电 · 正常睡眠策略" : "电池供电 · 正常睡眠策略")
            Button("测试本机通知") { Task { _ = try? await model.request("/api/v2/test",Job.self,post:true) } }
            Button("通知设置") {
                NSWorkspace.shared.open(URL(string:"x-apple.systempreferences:com.apple.Notifications-Settings.extension")!)
            }
            Button("查看本地日志") { NSWorkspace.shared.open(model.home) }
            Divider()
            Button("退出 AurumDesk") { NSApp.terminate(nil) }.keyboardShortcut("q")
        } label: {Text(model.label(primary))}
    }
}
