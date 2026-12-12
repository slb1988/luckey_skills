// Direct AppKit menu/list accessibility only. No keystrokes, paste, coordinate input or activation.
import AppKit
import ApplicationServices
import Foundation

struct Request: Decodable {
    let pid: Int32
    let groups: [String]
    let probe: Bool
}
var attempted: Int?
func finish(_ state: String, _ index: Int? = nil) -> Never {
    let uncertain = attempted != nil && index == nil
    var result: [String: Any] = ["state": uncertain ? "pressed_unconfirmed" : state]
    if let index = index ?? attempted { result["index"] = index }
    if let data = try? JSONSerialization.data(withJSONObject: result) {
        FileHandle.standardOutput.write(data)
    }
    exit(0)
}

func get(_ node: AXUIElement, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(node, name as CFString, &v) == .success else { return nil }
    return v
}
func single(_ node: AXUIElement, _ name: String) -> AXUIElement? {
    guard let v = get(node,name), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
    return (v as! AXUIElement)
}
func many(_ node: AXUIElement, _ name: String) -> [AXUIElement] {
    return get(node,name) as? [AXUIElement] ?? []
}
func text(_ node: AXUIElement, _ name: String) -> String {
    return get(node,name) as? String ?? ""
}
func role(_ node: AXUIElement) -> String { text(node, "AXRole") }

guard let req = try? JSONDecoder().decode(Request.self, from: FileHandle.standardInput.readDataToEndOfFile()),
      !req.groups.isEmpty, req.groups.count <= 800, Set(req.groups).count == req.groups.count,
      req.groups.allSatisfy({ $0.range(of: #"^[0-9]{1,30}@chatroom\z"#, options: .regularExpression) != nil }),
      AXIsProcessTrusted() else { finish("blocked") }
let clients = NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat")
guard clients.count == 1, let client = clients.first, client.processIdentifier == req.pid,
      client.bundleURL?.path == "/Applications/WeChat.app" else { finish("blocked") }
let app = AXUIElementCreateApplication(req.pid)

func listRows() -> [AXUIElement] {
    guard !client.isHidden, !client.isTerminated,
          let win = single(app,"AXMainWindow"), role(win) == "AXWindow",
          ["微信","WeChat"].contains(text(win,"AXTitle")),
          get(win,"AXMinimized") as? Bool == false, get(win,"AXModal") as? Bool != true,
          many(win,"AXSheets").isEmpty,
          let focus = single(app,"AXFocusedWindow"), CFEqual(win,focus) else { finish("no_window") }
    var stack = [win], seen = Set<AXUIElement>(), lists = [AXUIElement]()
    let labels = Set(["聊天列表","会话列表","Chats","Chat list","Conversation list"])
    while let e = stack.popLast() {
        if !seen.insert(e).inserted { continue }
        guard seen.count < 600 else { finish("blocked") }
        if ["AXList","AXTable","AXOutline"].contains(role(e)) {
            if ["AXTitle","AXDescription"].contains(where: { labels.contains(text(e,$0)) }) {
                lists.append(e)
            }
        } else if ["AXWindow","AXGroup","AXSplitGroup","AXScrollArea"].contains(role(e)) {
            stack.append(contentsOf: many(e,"AXChildren"))
        }
    }
    guard lists.count == 1 else { finish("no_list") }
    let rows = many(lists[0],"AXVisibleRows")
    return rows.isEmpty ? many(lists[0],"AXVisibleChildren") : rows
}

func indexOf(_ group: String, in rows: [AXUIElement]) -> Int? {
    let hits = rows.indices.filter { text(rows[$0],"AXIdentifier") == group }
    guard hits.count == 1 else { return nil }
    let row = rows[hits[0]]
    var pid: pid_t = 0
    var actions: CFArray?
    guard role(row) == "AXRow", AXUIElementGetPid(row,&pid) == .success, pid == req.pid,
          get(row,"AXEnabled") as? Bool == true, get(row,"AXSelected") as? Bool == false,
          AXUIElementCopyActionNames(row,&actions) == .success,
          (actions as? [String] ?? []).contains("AXPress") else { return nil }
    return hits[0]
}

let rows = listRows()
guard let i = req.groups.indices.first(where: { indexOf(req.groups[$0], in: rows) != nil }) else {
    finish("no_exact_row")
}
if req.probe { finish("ready") }
let current = listRows()
guard let slot = indexOf(req.groups[i], in:current),
      let prior = indexOf(req.groups[i], in:rows), CFEqual(rows[prior],current[slot]) else { finish("blocked") }
attempted = i
guard AXUIElementPerformAction(current[slot], "AXPress" as CFString) == .success else { finish("press_failed",i) }
Thread.sleep(forTimeInterval:0.5)
let chosen = listRows().filter { get($0,"AXSelected") as? Bool == true }
finish(chosen.count == 1 && text(chosen[0],"AXIdentifier") == req.groups[i] ? "selected" : "pressed_unconfirmed",i)
