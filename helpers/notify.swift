// A notification with actions, for pretty-paste's error announcements: "Show error log" (also what a click on the notification
// does), "Show config" and "Dismiss". It takes no keyboard focus, unlike a dialog. `osascript` cannot do this: its banners belong to
// Script Editor, and clicking one opens that.
//
// usage: pretty-paste-notify --message TEXT [--title T] [--subtitle S] --log PATH [--config PATH] [--wait SECONDS]
// macOS starts the program again, with no arguments, when you click a notification after it has exited; it then only handles that click.
import AppKit
import UserNotifications

final class Delegate: NSObject, UNUserNotificationCenterDelegate {
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .list])   // show it even while this program is the active one
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        switch response.actionIdentifier {
        case "config":
            if let p = info["config"] as? String { NSWorkspace.shared.open(URL(fileURLWithPath: p)) }
        case "dismiss", UNNotificationDismissActionIdentifier:
            break
        default:   // a click on the notification itself, or "Show error log"
            if let p = info["log"] as? String { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: p)]) }
        }
        done()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { exit(0) }
    }
}

func argument(_ name: String) -> String? {
    let a = CommandLine.arguments
    guard let i = a.firstIndex(of: name), i + 1 < a.count else { return nil }
    return a[i + 1]
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)   // no Dock icon, no menu bar
let center = UNUserNotificationCenter.current()
let delegate = Delegate()
center.delegate = delegate   // must be set at start-up, or a click that relaunched us is lost

if CommandLine.arguments.contains("--status") {   // diagnostics: 0 not asked yet, 1 denied, 2 allowed, 3 provisional, 4 ephemeral
    center.getNotificationSettings { s in
        print("authorizationStatus=\(s.authorizationStatus.rawValue) alertSetting=\(s.alertSetting.rawValue) alertStyle=\(s.alertStyle.rawValue)")
        exit(0)
    }
    app.run()
}

var wait = Double(argument("--wait") ?? "") ?? 60
if let message = argument("--message") {
    var actions = [UNNotificationAction(identifier: "log", title: "Show error log", options: [])]
    if argument("--config") != nil { actions.append(UNNotificationAction(identifier: "config", title: "Show config", options: [])) }
    actions.append(UNNotificationAction(identifier: "dismiss", title: "Dismiss", options: []))
    center.setNotificationCategories([UNNotificationCategory(identifier: "error", actions: actions, intentIdentifiers: [], options: [.customDismissAction])])
    center.requestAuthorization(options: [.alert, .sound]) { granted, error in
        guard granted else {
            FileHandle.standardError.write(Data("pretty-paste-notify: notifications are not allowed (\(error?.localizedDescription ?? "denied")): System Settings > Notifications\n".utf8))
            exit(3)
        }
        let content = UNMutableNotificationContent()
        content.title = argument("--title") ?? "pretty-paste"
        if let s = argument("--subtitle") { content.subtitle = s }
        content.body = message
        content.categoryIdentifier = "error"
        var info: [String: String] = [:]
        if let l = argument("--log") { info["log"] = l }
        if let c = argument("--config") { info["config"] = c }
        content.userInfo = info
        center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)) { error in
            if let error = error {
                FileHandle.standardError.write(Data("pretty-paste-notify: \(error.localizedDescription)\n".utf8))
                exit(1)
            }
        }
    }
} else {
    wait = 5   // started by macOS for a click: just handle it
}
DispatchQueue.main.asyncAfter(deadline: .now() + wait) { exit(0) }
app.run()
