// Model tests: compiled with app/Sources/Model.swift by scripts/test.sh (top-level code needs main.swift).
import Foundation

var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) {
    if !ok { failures += 1; print("FAIL line \(line): \(what)") }
}

func status(_ extra: String = "", windows: String = "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":75.0,\"resets_at\":1000,\"expired\":false}]") -> GuardStatus {
    let json = """
    {"version":3,"now":100,"threshold":95,"paused":false,"paused_until":null,"source":"t3","data_ts":40,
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

// Chats (per-chat rules)
check(s.sessions.isEmpty, "no sessions key decodes to empty")
let chatsJSON = """
{"version":3,"now":1000,"threshold":95,"paused":false,"paused_until":null,"source":"t3","data_ts":40,
 "windows":[],"using_overage":false,"would_block":false,"blocking":false,"reasons":[],"resume_at":null,
 "heartbeat":null,
 "last_block":{"ts":990,"event":"PreToolUse","decision":"block","scope":"chat","session_id":"c1","title":null},
 "sessions":[
  {"session_id":"c1","title":"Refactor billing","first_prompt":null,"cwd":"/w/c1","cost_usd":5.31,
   "rules":{"no_credits":false,"budget_usd":5.0,"exempt":false},"first_seen":1,"last_seen":960,
   "blocked":true,"block_reason":"chat budget reached: $5.31 spent of $5.00"},
  {"session_id":"c2","title":null,"first_prompt":"fix the flaky test","cwd":null,"cost_usd":0.0,
   "rules":{"no_credits":true,"budget_usd":null,"exempt":true},"first_seen":1,"last_seen":null,
   "blocked":false,"block_reason":null},
  {"session_id":"abcdef123456","title":null,"first_prompt":null,"cwd":"/Users/me/work/proj","cost_usd":0.07,
   "rules":{"no_credits":false,"budget_usd":null,"exempt":false},"first_seen":1,"last_seen":5,
   "blocked":false,"block_reason":null},
  {"session_id":"abcdef123456x","title":null,"first_prompt":null,"cwd":null,"cost_usd":0.0,
   "rules":{"no_credits":false,"budget_usd":null,"exempt":false},"first_seen":1,"last_seen":5,
   "blocked":false,"block_reason":null}]}
"""
let cs = try! GuardStatus.decode(Data(chatsJSON.utf8))
check(cs.sessions.count == 4, "four chats")
check(cs.sessions[0].displayName == "Refactor billing", "title wins")
check(cs.sessions[1].displayName == "fix the flaky test", "first prompt next")
check(cs.sessions[2].displayName == "proj", "folder next")
check(cs.sessions[3].displayName == "abcdef12", "short id last")
check(cs.sessions[0].rules.budgetUsd == 5.0 && cs.sessions[1].rules.noCredits && cs.sessions[1].rules.exempt, "rules decoded")
check(cs.sessions[0].hasRules && !cs.sessions[2].hasRules, "hasRules")
check(cs.blockedChats.map(\.sessionId) == ["c1"], "blocked chats")
check(cs.lastBlock?.scope == "chat" && cs.lastBlock?.sessionId == "c1", "chat block decoded")
check(cs.blockNotificationBody == "Refactor billing: chat budget reached: $5.31 spent of $5.00.", "notification names chat: \(cs.blockNotificationBody)")
check(Fmt.money(3.4) == "$3.40" && Fmt.money(0.07) == "$0.07", "money")
check(try! GuardStatus.decode(JSONEncoder().encode(cs)) == cs, "chats round trip")
let g = status()
check(g.blockNotificationBody == "Plan usage reached the threshold.", "global notification: \(g.blockNotificationBody)")

print(failures == 0 ? "Swift model tests: all passed" : "Swift model tests: \(failures) failed")
exit(failures == 0 ? 0 : 1)
