// Model tests: compiled with app/Sources/Model.swift by scripts/test.sh (top-level code needs main.swift).
import Foundation

var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) {
    if !ok { failures += 1; print("FAIL line \(line): \(what)") }
}

func status(_ extra: String = "", windows: String = "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":75.0,\"resets_at\":1000,\"expired\":false}]") -> GuardStatus {
    let json = """
    {"version":2,"now":100,"threshold":95,"paused":false,"paused_until":null,"source":"t3","data_ts":40,
     "windows":\(windows),"using_overage":false,"would_block":false,"blocking":false,"reasons":[],
     "resume_at":null,"heartbeat":{"ts":90,"event":"PreToolUse","session_id":"s","cwd":"/","decision":"allow","source":"t3"},
     "last_block":null\(extra)}
    """
    return try! GuardStatus.decode(Data(json.utf8))
}

func patched(_ s: GuardStatus, paused: Bool = false, until: Double? = nil, blocking: Bool = false) -> GuardStatus {
    var obj = try! JSONSerialization.jsonObject(with: JSONEncoder().encode(s)) as! [String: Any]
    obj["paused"] = paused; obj["paused_until"] = until ?? NSNull(); obj["blocking"] = blocking
    return try! GuardStatus.decode(JSONSerialization.data(withJSONObject: obj))
}

// Decoding a real `--status` payload passed on the command line (from the Python guard).
if CommandLine.arguments.count > 1 {
    let data = FileManager.default.contents(atPath: CommandLine.arguments[1])!
    do { _ = try GuardStatus.decode(data) } catch { check(false, "real status decode: \(error)") }
}

let s = status()
check(s.state == .ok, "60-79% is ok when threshold 95 (75 < 80)")
check(s.menuBarTitle == "75%", "title \(s.menuBarTitle)")
check(s.heartbeat?.decision == "allow", "heartbeat decoded")
check(status(windows: "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":80.0,\"resets_at\":1000,\"expired\":false}]").state == .warning, "80 is warning (threshold-15)")
check(patched(s, blocking: true).state == .blocking, "blocking")
check(patched(s, paused: true, until: 500).state == .paused, "timed pause")
check(patched(s, paused: true, until: nil).state == .pausedIndefinitely, "open-ended pause")
check(patched(s, paused: true, until: nil).menuBarTitle == "Paused", "paused title")
check(patched(s, paused: true, until: 500, blocking: true).state == .blocking, "timed pause + overage shows blocking")
check(status(windows: "[]").state == .noData, "no windows")
check(status(windows: "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":99.0,\"resets_at\":50,\"expired\":true}]").peakPct == nil, "expired ignored in peak")
check(s.sourceLabel == "T3 Code", "source label")
check(Fmt.span(0) == "now" && Fmt.span(59) == "1m" && Fmt.span(3600 + 14 * 60) == "1h14m" && Fmt.span(86400 * 3 + 3600 * 4) == "3d4h", "span")
check(Fmt.ago(95, now: 100) == "just now" && Fmt.ago(0, now: 300) == "5m ago", "ago")

print(failures == 0 ? "Swift model tests: all passed" : "Swift model tests: \(failures) failed")
exit(failures == 0 ? 0 : 1)
