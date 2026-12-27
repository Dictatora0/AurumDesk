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
        var requests = DashboardRequests()
        let target = Dashboard.notification(42)
        precondition(target.location == "/?open=menu&view=notification&id=42#")
        precondition(Dashboard.clicked(["notification":42, "plan":9]) == target)
        precondition(Dashboard.clicked(["plan":9]) == .legacy(9))
        precondition(Dashboard.clicked([:]) == .legacy(nil))
        precondition(Dashboard.clicked(["notification":-2]) == .legacy(nil))
        precondition(Dashboard.clicked(["notification":"2&redirect=other"]) == .legacy(nil))
        precondition(Dashboard.today.location == "/?open=menu&view=today#")
        requests.add(target, now:0)
        requests.add(target, now:2)
        precondition(requests.begin(ready:false, now:4) == nil)
        precondition(requests.begin(ready:true, now:5) == target)
        precondition(requests.begin(ready:true, now:5) == nil)
        requests.finish(opened:true)
        precondition(requests.begin(ready:true, now:6) == nil)
        requests.add(.event(7), now:10)
        precondition(requests.begin(ready:true, now:11) == .event(7))
        requests.finish(opened:false)
        precondition(requests.begin(ready:true, now:13) == .event(7))
        requests.finish(opened:true)
        requests.add(target, now:15)
        precondition(requests.begin(ready:false, now:50) == nil)
        precondition(requests.retry == [target])
        requests.retryTimedOut(now:51)
        precondition(requests.begin(ready:true, now:52) == target)
        requests.finish(opened:true)
        precondition(requests.retry.isEmpty)
        print("Mac policy checks passed")
    }
}
