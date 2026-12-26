import SwiftUI
import ServiceManagement
import Network
import UserNotifications
import IOKit.ps
import IOKit.pwr_mgt

struct Endpoint: Decodable {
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
    var value: String {
        guard let price, state != "unavailable" else { return "—" }
        return String(format:"%.2f",price)
    }
}

struct Notice: Decodable, Equatable {
    let title: String
    let status: String
    var label: String {
        ["pending":"等待提交", "sending":"提交中", "submitted":"已提交", "denied":"权限被拒",
         "unknown":"回执未知", "failed":"提交失败", "expired":"已过期"][status] ?? status
    }
}

struct Markets: Decodable, Equatable {
    let latest_notice: Notice?
    let items: [String: Quote]
    let start: String
    let end: String
    let spread: Double?
    let notify: Bool
}
struct Job: Decodable { let pid: Int32?; let markets: Markets?; let id: Int?; let title: String?; let body: String?; let view: String?; let plan_id: Int? }
struct Ticket: Decodable { let ticket: String }

@MainActor
final class Monitor: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    // Keep the original data directory and bundle ID across the rename.
    let home = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/GoldPrice")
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
    private var lastLoginCheck = Date.distantPast
    @Published var needsLoginApproval = false
    private let pathMonitor = NWPathMonitor()
    private var transitions = TransitionBuffer()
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

    var label: String {
        guard let q = markets?.items["Au99.99"] else { return "Au —" }
        return "Au " + q.value + (q.state == "live" ? "" : " ·")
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
        tick()
        timer = Timer.scheduledTimer(withTimeInterval:3, repeats:true) { [weak self] _ in
            Task { @MainActor in self?.tick() }
        }
    }

    func setLogin(_ value: Bool) {
        do {
            if value { try SMAppService.mainApp.register() }
            else { try SMAppService.mainApp.unregister() }
            UserDefaults.standard.set(true,forKey:"loginConfigured")
        } catch { status = "请检查系统登录项" }
        refreshLogin()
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
        for name in ["DATABASE_PATH","GOLDPRICE_LEGACY","GOLDPRICE_OFFLINE","GOLDPRICE_HOME","PYTHONPATH","PYTHONHOME"] {
            env.removeValue(forKey:name)
        }
        env["GOLDPRICE_ENV_FILE"] = ""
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
        guard (res as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        return try JSONDecoder().decode(type,from:data)
    }

    func tick() {
        updatePower()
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
                if generation == transitionCount && latest != markets { markets = latest }
                let nextStatus = !latest.notify ? "通知已关闭" : (permission=="authorized" ? "本机监控中" :
                    (permission=="denied" ? "通知权限被拒" : "等待通知授权"))
                if status != nextStatus { status = nextStatus }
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
                        if job.view == "ledger", let plan = job.plan_id {
                            content.userInfo = ["plan": plan]
                        } else if job.view == "funds" {
                            content.userInfo = ["funds": true]
                        }
                        content.sound = .default
                        do {
                            try await center.add(UNNotificationRequest(identifier:"GoldPrice-\(id)",content:content,trigger:nil))
                            result = "submitted"
                        } catch { result = "failed" }
                    } else { result = permission == "denied" ? "denied" : "failed" }
                    _ = try await request("/native/ack/\(id)?result="+result,Job.self,post:true)
                }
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

    func dashboard(ledger: Bool = false, plan: Int? = nil, funds: Bool = false, review: Bool = false) {
        let suffix = plan.map { "&plan=\($0)" } ?? ""
        let location = review ? "/?open=menu&view=review#" : funds ? "/?open=menu&view=funds#" : ledger ? "/?open=menu&view=ledger" + suffix + "#" : "/?open=menu#"
        Task {
            if let ticket = try? await request("/native/ticket",Ticket.self,post:true),
               let peer = endpoint, let url = URL(string:peer.host+location+ticket.ticket) {
                NSWorkspace.shared.open(url)
            } else { restarts = 0; tick() }
        }
    }

    nonisolated func userNotificationCenter(_ center:UNUserNotificationCenter,
        didReceive response:UNNotificationResponse) async {
        let plan = response.notification.request.content.userInfo["plan"] as? Int
        let funds = response.notification.request.content.userInfo["funds"] as? Bool == true
        await dashboard(ledger: plan != nil, plan: plan, funds: funds)
    }

    nonisolated func userNotificationCenter(_ center:UNUserNotificationCenter,
        willPresent notification:UNNotification) async -> UNNotificationPresentationOptions { [.banner,.sound] }
}

@main
struct AurumDeskApp: App {
    @StateObject var model = Monitor()
    var body: some Scene {
        MenuBarExtra {
            Text("AurumDesk 金衡  ·  "+model.status)
            if model.network == "offline" { Text("网络断开 · 等待恢复后新报价") }
            Divider()
            ForEach(["Au99.99","XAU/USD","XAU/CNY","USD/CNY","GC"],id:\.self) { key in
                if let quote = model.markets?.items[key] {
                    Text("\(quote.contract?.isEmpty == false ? quote.contract! : key)    \(key == "USD/CNY" && quote.price != nil ? String(format:"%.4f",quote.price!) : quote.value)    \(quote.status)")
                    if key == "Au99.99", let ts = quote.ts {
                        Text(Date(timeIntervalSince1970:ts).formatted(date:.abbreviated,time:.standard))
                    }
                }
            }
            if let spread = model.markets?.spread { Text(String(format:"内外价差   %+.2f 元/克",spread)) }
            Divider()
            if let notice = model.markets?.latest_notice {
                Text("最近通知　\(notice.title)　\(notice.label)")
            }
            Button("打开个人账本") {model.dashboard(ledger:true)}.keyboardShortcut("l")
            Button("黄金 ETF 与联接基金") {model.dashboard(funds:true)}
            Button("周报与复盘") {model.dashboard(review:true)}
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
        } label: {Text(model.label)}
    }
}
