// Model tests: compiled with app/Sources/Model.swift by scripts/test.sh (top-level code needs main.swift).
import Foundation

var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) {
    if !ok { failures += 1; print("FAIL line \(line): \(what)") }
}

let newFields = """
"five_hour_threshold":95,"seven_day_threshold":95,"credits_allowed":false,"strict":true,"data_issue":null,
 "protection_blocking":false,"paid_usd":null,"provider":"claude","account_id":"default",
"""

/// A current-contract status by default; `legacy: true` drops the protection fields like an older guard.
func status(_ extra: String = "", windows: String = "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":75.0,\"resets_at\":1000,\"expired\":false}]",
            fields: String? = nil, legacy: Bool = false) -> GuardStatus {
    let json = """
    {"version":3,"now":100,"threshold":95,\(legacy ? "" : (fields ?? newFields))"paused":false,"paused_until":null,"source":"t3","data_ts":40,
     "windows":\(windows),"using_overage":false,"would_block":false,"blocking":false,"reasons":[],
     "resume_at":null,"heartbeat":{"ts":90,"event":"PreToolUse","session_id":"s","cwd":"/","decision":"allow","source":"t3"},
     "last_block":null\(extra)}
    """
    return try! GuardStatus.decode(Data(json.utf8))
}

func patched(_ s: GuardStatus, paused: Bool = false, until: Double? = nil, blocking: Bool = false,
             protection: Bool = false) -> GuardStatus {
    var obj = try! JSONSerialization.jsonObject(with: JSONEncoder().encode(s)) as! [String: Any]
    obj["paused"] = paused; obj["paused_until"] = until ?? NSNull(); obj["blocking"] = blocking
    obj["protection_blocking"] = protection
    return try! GuardStatus.decode(JSONSerialization.data(withJSONObject: obj))
}

// Decoding a real `--status` payload passed on the command line (from the Python guard).
if CommandLine.arguments.count > 1 {
    let data = FileManager.default.contents(atPath: CommandLine.arguments[1])!
    do { _ = try GuardStatus.decode(data) } catch { check(false, "real status decode: \(error)") }
}

func patchedLegacy(blocking: Bool, until: Double?) -> GuardStatus {
    var obj = try! JSONSerialization.jsonObject(with: JSONEncoder().encode(status(legacy: true))) as! [String: Any]
    for k in ["five_hour_threshold", "seven_day_threshold", "credits_allowed", "strict", "protection_blocking"] { obj.removeValue(forKey: k) }
    obj["paused"] = until != nil; obj["paused_until"] = until ?? NSNull(); obj["blocking"] = blocking
    return try! GuardStatus.decode(JSONSerialization.data(withJSONObject: obj))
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
{"version":3,"now":1000,"threshold":95,\(newFields)"paused":false,"paused_until":null,"source":"t3","data_ts":40,
 "windows":[],"using_overage":false,"would_block":false,"blocking":false,"reasons":[],"resume_at":null,
 "heartbeat":null,
 "last_block":{"ts":990,"event":"PreToolUse","decision":"block","scope":"chat","session_id":"c1","title":null},
 "sessions":[
  {"session_id":"c1","title":"Refactor billing","first_prompt":null,"cwd":"/w/c1","cost_usd":5.31,
   "rules":{"no_credits":false,"budget_usd":5.0,"exempt":false},"first_seen":1,"last_seen":960,
   "blocked":true,"block_reason":"chat budget reached: est. $5.31 / $5.00"},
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
// Settling: c1 is stopped, c2 has never been seen, the rest are idle past an hour at now=4000.
let idleJSON = chatsJSON.replacingOccurrences(of: "\"now\":1000", with: "\"now\":4000")
check(try! GuardStatus.decode(Data(idleJSON.utf8)).idleChats.map(\.sessionId) == ["abcdef123456", "abcdef123456x"], "idle chats")
check(cs.idleChats.isEmpty, "nothing idle within the hour")
check(GuardCommand.settle("c1") == ["--session", "c1", "--settle"], "settle args")
check(GuardCommand.settleIdle() == ["--settle-idle", "3600"], "settle idle args")
check(GuardCommand.usageApi(false) == ["--usage-api", "off"], "usage api args")
check(cs.usageApi == nil && cs.usageApiError == nil, "older guard has no usage check")
let api = status(",\"usage_api\":true,\"usage_api_error\":\"usage API returned HTTP 401\"")
check(api.usageApi == true && api.usageApiError == "usage API returned HTTP 401", "usage check decoded")
check(try! GuardStatus.decode(JSONEncoder().encode(api)) == api, "usage check round trip")
check(cs.sessions.count == 4, "four chats")
check(cs.sessions[0].displayName == "Refactor billing", "title wins")
check(cs.sessions[1].displayName == "fix the flaky test", "first prompt next")
check(cs.sessions[2].displayName == "proj", "folder next")
check(cs.sessions[3].displayName == "abcdef12", "short id last")
check(cs.sessions[0].rules.budgetUsd == 5.0 && cs.sessions[1].rules.noCredits && cs.sessions[1].rules.exempt, "rules decoded")
check(cs.sessions[0].hasRules && !cs.sessions[2].hasRules, "hasRules")
check(cs.blockedChats.map(\.sessionId) == ["c1"], "blocked chats")
check(cs.lastBlock?.scope == "chat" && cs.lastBlock?.sessionId == "c1", "chat block decoded")
check(cs.blockNotificationBody == "Refactor billing: chat budget reached: est. $5.31 / $5.00.", "notification names chat: \(cs.blockNotificationBody)")
check(Fmt.money(3.4) == "$3.40" && Fmt.money(0.07) == "$0.07", "money")
check(try! GuardStatus.decode(JSONEncoder().encode(cs)) == cs, "chats round trip")
let g = status()
check(g.blockNotificationBody == "Claude was stopped earlier and can run again.", "global notification, no longer blocking: \(g.blockNotificationBody)")
check(patched(g, blocking: true).blockNotificationBody == "Plan usage reached the stop level.", "global notification while blocking")

// ---- Protection contract (per-window levels, credits, strict, data issue, paid, provider)

let nf = { (over: String) in
    """
    "five_hour_threshold":\(over),"seven_day_threshold":98,"credits_allowed":true,"strict":false,
     "data_issue":"No usage reading yet","protection_blocking":false,"paid_usd":4.2,"provider":"claude","account_id":"default",
    """
}
let p = status(fields: nf("90"))
check(p.fiveHourThreshold == 90 && p.sevenDayThreshold == 98, "independent levels decoded")
check(p.threshold(for: .fiveHour) == 90 && p.threshold(for: .sevenDay) == 98, "per-window lookup")
check(p.threshold(forName: "other") == 95, "unknown window uses legacy level")
check(p.creditsAllowed && !p.strict && p.paidUsd == 4.2 && p.dataIssue == "No usage reading yet", "flags decoded")
check(!p.legacyContract && s.paidUsd == nil && s.dataIssue == nil && !s.creditsAllowed && s.strict, "defaults decode")
check(p.contextLabel == "Claude · Default account" && s.contextLabel == "Claude · Default account", "context label")
check(try! GuardStatus.decode(JSONEncoder().encode(p)) == p, "protection round trip")

// A warning follows each window's own level: 5h at 80% is near 90 (>=75) but 7d at 80% is far from 98 (<83).
let win = "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":80.0,\"resets_at\":1000,\"expired\":false},{\"name\":\"seven_day\",\"label\":\"7d\",\"used_pct\":70.0,\"resets_at\":2000,\"expired\":false}]"
check(status(windows: win, fields: nf("90")).state == .warning, "5h near its own level")
check(status(windows: win, fields: nf("98")).state == .ok, "80% / 70% is ok at 98/98")
let lowSeven = nf("98").replacingOccurrences(of: "\"seven_day_threshold\":98", with: "\"seven_day_threshold\":80")
check(status(windows: win, fields: lowSeven).state == .warning, "7d at 70% is near its own 80% level")
check(status(windows: win).reading(for: .sevenDay)?.usedPct == 70 && status().reading(for: .sevenDay) == nil, "reading lookup")

// Thresholds stay editable with no reading: menu choices and CLI args don't depend on readings.
let empty = status(windows: "[]", fields: nf("85"))
check(empty.state == .noData && empty.reading(for: .fiveHour) == nil && empty.threshold(for: .fiveHour) == 85, "levels without readings")
check(Fmt.thresholdChoices(current: 95) == [80, 85, 90, 95, 98] && Fmt.thresholdChoices(current: 92) == [80, 85, 90, 92, 95, 98], "choices")
check(GuardCommand.threshold(.fiveHour, 90, legacy: false) == ["--five-hour", "90"], "five-hour args")
check(GuardCommand.threshold(.sevenDay, 98, legacy: false) == ["--seven-day", "98"], "seven-day args")
check(GuardCommand.threshold(.sevenDay, 98, legacy: true) == ["--threshold", "98"], "legacy threshold args")
check(GuardCommand.credits(allowed: true) == ["--credits", "allow"] && GuardCommand.credits(allowed: false) == ["--credits", "block"], "credits args")
check(GuardCommand.strict(true) == ["--strict", "on"] && GuardCommand.strict(false) == ["--strict", "off"], "strict args")

// Legacy guard: no protection fields.
let old = status(legacy: true)
check(old.legacyContract, "legacy flagged")
check(old.fiveHourThreshold == 95 && old.sevenDayThreshold == 95 && !old.creditsAllowed && old.strict && old.paidUsd == nil, "legacy defaults")
check(old.provider == "claude" && old.accountId == "default", "legacy provider/account")
check(!old.protectionBlocking, "legacy not blocking has no protection stop")
let oldTimed = patchedLegacy(blocking: true, until: 500)
check(oldTimed.protectionBlocking && oldTimed.isProtectionStop, "legacy timed pause + block is a protection stop")
check(!patchedLegacy(blocking: true, until: nil).protectionBlocking, "legacy plain block is an early stop")
check(oldTimed.protectionSummary == "Still stops Claude before paid credits are used.", "legacy timed-pause summary")
check(patchedLegacy(blocking: false, until: nil).protectionSummary == "Claude can run into paid credits.", "legacy off summary")

// Pause / off affect early stops only: the messages say what still applies.
let timed = patched(p, paused: true, until: 500)
check(timed.state == .paused && timed.stateTitle == "Early stops paused", "timed pause title \(timed.stateTitle)")
check(timed.pauseMessage.contains("paused until") && timed.pauseMessage.contains("Paid credits are allowed and strict mode is off"), "pause + credits allowed + strict off: \(timed.pauseMessage)")
let offProtected = patched(status(), paused: true, until: nil)
check(offProtected.state == .pausedIndefinitely && offProtected.stateTitle == "Early stops off", "off title")
check(offProtected.pauseMessage == "Early stops are off. Credit and strict protection still apply.", offProtected.pauseMessage)
check(patched(status(fields: nf("95").replacingOccurrences(of: "\"strict\":false", with: "\"strict\":true").replacingOccurrences(of: "\"credits_allowed\":true", with: "\"credits_allowed\":false")), paused: true, until: nil).protectionSummary == "Credit and strict protection still apply.", "summary credits blocked + strict")

// Protection stops are labelled as such and say Pause won't lift them.
let ps = patched(s, paused: true, until: 500, blocking: true, protection: true)
check(ps.state == .blocking && ps.isProtectionStop && ps.stateTitle == "Protection stop", "protection stop title")
check(ps.blockingMessage.hasSuffix("Pause and Off don't lift this."), ps.blockingMessage)
let es = patched(s, blocking: true)
check(es.stateTitle == "Stopping Claude" && !es.isProtectionStop, "early stop title")
check(!es.blockingMessage.contains("Pause and Off"), "early stop message")
check(ps.blockNotificationTitle == "Usage Guard protection stopped Claude" && es.blockNotificationTitle == "Usage Guard stopped Claude", "notification titles")
check(ps.blockNotificationBody.contains("Pause and Off don't lift this.") && !es.blockNotificationBody.contains("Pause and Off"), "notification bodies")
check(es.blockNotificationBody == "Plan usage reached the stop level.", es.blockNotificationBody)
check(s.blockNotificationBody == "Claude was stopped earlier and can run again.", "notification when no longer blocking")
let stale = patched(s, blocking: true)
check(!stale.blockingMessage.contains("Resumes"), "no resume text without a resume time")

// Missing data guidance, including first use.
let first = status(windows: "[]", fields: nf("95"))   // source "t3" in the helper, so build a first-use payload
let firstUseJSON = """
{"version":3,"now":100,"threshold":95,\(newFields)"paused":false,"paused_until":null,"source":null,"data_ts":null,
 "windows":[],"using_overage":false,"would_block":false,"blocking":false,"reasons":[],"resume_at":null,
 "heartbeat":null,"last_block":null}
"""
let fu = try! GuardStatus.decode(Data(firstUseJSON.utf8))
let g1 = fu.dataGuidance
check(g1?.headline == "No usage reading yet", "first use headline")
check(g1?.steps.first?.hasPrefix("First use:") == true, "first use step")
check(g1?.steps.contains { $0.contains("possible charges") && $0.contains("!guard refresh") } == true, "recovery step")
check(g1?.steps.contains { $0.contains("Stop levels") } == true, "levels stay editable note")
check(g1?.steps.contains { $0.contains("unchecked") } == false, "strict on: no unchecked warning")
check(first.dataGuidance?.steps.first?.hasPrefix("First use:") == false, "not first use once a source exists")
check(first.dataGuidance?.steps.contains { $0.contains("unchecked") } == true, "strict off, no data: warns")
check(status().dataGuidance == nil, "readings fine: no guidance")
let issue = status(fields: nf("95").replacingOccurrences(of: "\"No usage reading yet\"", with: "\"Usage log unreadable\""))
check(issue.dataGuidance?.headline == "Usage log unreadable", "data_issue text used")
let expired = status(windows: "[{\"name\":\"five_hour\",\"label\":\"5h\",\"used_pct\":99.0,\"resets_at\":50,\"expired\":true}]")
check(expired.dataGuidance?.headline == "Waiting for a new reading" && expired.dataGuidance?.steps.first?.contains("has reset") == true, "expired window guidance")
let strictStop = patched(fu, blocking: true, protection: true)
check(strictStop.blockingMessage.contains("Pause and Off don't lift this."), "strict stop banner says Pause won't lift it")
check(strictStop.dataGuidance?.steps.contains { $0.contains("unchecked") } == false, "strict on: no unchecked warning while stopped")

// Paid vs estimated: paid is its own field; chat costs are estimates.
check(Fmt.budget(5) == "$5" && Fmt.budget(7.5) == "$7.50" && Fmt.percent(94.6) == "95%", "budget/percent format")

// Accessibility summary.
check(s.accessibilitySummary == "Usage Guard, armed, 5-hour 75 percent", s.accessibilitySummary)
check(patched(s, paused: true, until: nil).accessibilitySummary.hasPrefix("Usage Guard, early stops off"), "summary when off")

// Provider/account future-proofing: no fake switching, just labels.
let other = status(fields: nf("95").replacingOccurrences(of: "\"provider\":\"claude\"", with: "\"provider\":\"codex\"")
                                   .replacingOccurrences(of: "\"account_id\":\"default\"", with: "\"account_id\":\"work\""))
check(other.contextLabel == "Codex · work", other.contextLabel)

// Every shipped fixture must decode and carry the new contract (except the legacy one).
let fixtureDir = "tests/fixtures"
for name in (try? FileManager.default.contentsOfDirectory(atPath: fixtureDir))?.sorted() ?? [] where name.hasSuffix(".json") {
    guard let data = FileManager.default.contents(atPath: fixtureDir + "/" + name) else { continue }
    do {
        let f = try GuardStatus.decode(data)
        check(f.legacyContract == (name == "legacy.json"), "\(name) legacy flag \(f.legacyContract)")
        check(f.provider == "claude" && f.accountId == "default", "\(name) provider/account")
        check(f.paidUsd == nil || name == "paid-known.json", "\(name) paid_usd stays unknown unless the fixture says otherwise")
        if f.isProtectionStop { check(f.blocking, "\(name) protection stop implies blocking") }
    } catch { check(false, "\(name) decode: \(error)") }
}

print(failures == 0 ? "Swift model tests: all passed" : "Swift model tests: \(failures) failed")
exit(failures == 0 ? 0 : 1)
