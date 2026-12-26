import Foundation

@main
struct CheckPolicy {
    static func main() {
        let data = ["23:00", "00:00", "06:59", "07:00", "22:59"]
        let observed = data.map { MonitoringPolicy.stayAwake(at:$0, start:"23:00", end:"07:00",
                                             ac:true, enabled:true, secondsSinceContact:1) }
        precondition(observed == [true,true,true,false,false])
        for (ac,enabled,elapsed) in [(false,true,1.0),(true,false,1.0),(true,true,30.0),(true,true,-1.0)] {
            precondition(!MonitoringPolicy.stayAwake(at:"23:01", start:"23:00", end:"07:00",
                                           ac:ac, enabled:enabled, secondsSinceContact:elapsed))
        }
        precondition(!MonitoringPolicy.stayAwake(at:"23:00", start:"23:00", end:"23:00",
                                               ac:true, enabled:true, secondsSinceContact:0))
        var queue = TransitionBuffer()
        for _ in 0..<75 { queue.append("screen_off") }
        let batch = queue.pending
        precondition(batch.count == 64)
        queue.append("wake")
        queue.acknowledge(batch)
        precondition(queue.pending.map(\.kind) == ["wake"])
        print("Mac policy checks passed")
    }
}
