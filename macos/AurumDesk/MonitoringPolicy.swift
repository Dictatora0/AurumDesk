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
