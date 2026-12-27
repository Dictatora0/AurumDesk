import Foundation

enum MonitoringPolicy {
    static func stayAwake(at clock:String, start:String, end:String, ac:Bool, enabled:Bool,
                          secondsSinceContact:TimeInterval) -> Bool {
        guard ac, enabled, secondsSinceContact >= 0, secondsSinceContact < 30 else {return false}
        return start < end ? clock >= start && clock < end
            : start > end && (clock >= start || clock < end)
    }
}

struct MacTransition: Encodable {
    let id = UUID().uuidString
    let kind: String
    let at = Int(Date().timeIntervalSince1970)
}

struct TransitionBuffer {
    private(set) var pending: [MacTransition] = []

    mutating func append(_ kind:String) {
        pending.append(MacTransition(kind:kind))
        if pending.count > 64 { pending.removeFirst(pending.count - 64) }
    }

    mutating func acknowledge(_ batch:[MacTransition]) {
        let received = Set(batch.map(\.id))
        pending.removeAll { received.contains($0.id) }
    }
}

enum Dashboard: Equatable {
    case monitor, ledger, funds, review, today
    case notification(Int), event(Int), legacy(Int?)

    static func clicked(_ info: [AnyHashable:Any]) -> Dashboard {
        if let id = info["notification"] as? Int, id > 0 { return .notification(id) }
        if let plan = info["plan"] as? Int, plan > 0 { return .legacy(plan) }
        return .legacy(nil)
    }

    var location: String {
        let view: String
        switch self {
        case .monitor: view = "monitor"
        case .ledger: view = "ledger"
        case .funds: view = "funds"
        case .review: view = "review"
        case .today: view = "today"
        case .notification(let id): view = "notification&id=\(id)"
        case .event(let id): view = "event&id=\(id)"
        case .legacy(let plan): view = "legacy" + (plan.map { "&plan=\($0)" } ?? "")
        }
        return "/?open=menu&view=\(view)#"
    }
}

// Keep only destinations in memory. Tickets are fetched after reconnect, never cached.
struct DashboardRequests {
    private var queue: [(target: Dashboard, expires: TimeInterval)] = []
    private var opening = false
    private(set) var retry: [Dashboard] = []

    mutating func add(_ target: Dashboard, now: TimeInterval) {
        guard !queue.contains(where: { $0.target == target }) else { return }
        retry.removeAll { $0 == target }
        queue.append((target, now + 20))
    }

    mutating func begin(ready: Bool, now: TimeInterval) -> Dashboard? {
        guard !opening else { return nil }
        while let first = queue.first, first.expires <= now {
            retry.append(queue.removeFirst().target)
        }
        guard ready, let first = queue.first else { return nil }
        opening = true
        return first.target
    }

    mutating func finish(opened: Bool) {
        if opening && opened { queue.removeFirst() }
        opening = false
    }

    mutating func retryTimedOut(now: TimeInterval) {
        for target in retry { add(target, now: now) }
    }
}
