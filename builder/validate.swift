// Compiles the lists with Safari's own engine (WebKit), as the app does.
//   swiftc -O builder/validate.swift -o validate && ./validate <dist dir>
// Checks every list alone, ads with every language on (ads + all region-*),
// and the usual full blocker (ads + privacy + annoyances), as the app joins them.
import Foundation
import WebKit

let dir = URL(fileURLWithPath: CommandLine.arguments[1])
let manifest = try! JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent("manifest.json"))) as! [String: Any]
let lists = manifest["lists"] as! [String: [String: Any]]

func rules(_ key: String) -> [Any] {
    let file = lists[key]!["file"] as! String
    return try! JSONSerialization.jsonObject(with: Data(contentsOf: dir.appendingPathComponent(file))) as! [Any]
}

var jobs: [(String, [Any])] = lists.keys.sorted().map { ($0, rules($0)) }
jobs.append(("ClearPage (ads + every language)", rules("ads") + lists.keys.filter { $0.hasPrefix("region-") }.sorted().flatMap(rules)))
jobs.append(("ClearPage (ads + privacy + annoyances)", rules("ads") + rules("privacy") + rules("annoyances")))

var failed = false
func next(_ index: Int) {
    guard index < jobs.count else { exit(failed ? 1 : 0) }
    let (name, list) = jobs[index]
    let json = String(data: try! JSONSerialization.data(withJSONObject: list), encoding: .utf8)!
    WKContentRuleListStore.default().compileContentRuleList(forIdentifier: "check-\(index)", encodedContentRuleList: json) { compiled, error in
        if compiled != nil { print("OK   \(name): \(list.count) rules") }
        else { print("FAIL \(name): \(error!)"); failed = true }
        WKContentRuleListStore.default().removeContentRuleList(forIdentifier: "check-\(index)") { _ in next(index + 1) }
    }
}
DispatchQueue.main.async { next(0) }
RunLoop.main.run()
