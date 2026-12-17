// A notification with actions, for pretty-paste-link's error announcements: "Show error log" (also what a click on the notification
// does), "Show config" and "Dismiss". It takes no keyboard focus, unlike a dialog. `osascript` cannot do this: its banners belong to
// Script Editor, and clicking one opens that.
//
// usage: pretty-paste-link-notify --message TEXT [--title T] [--subtitle S] [--log PATH] [--config PATH] [--wait SECONDS]
//        pretty-paste-link-notify --alert --message TEXT [--log PATH] [--config PATH] [--settings] [--wait SECONDS]
//        pretty-paste-link-notify --status
// The first line printed on stdout says how posting went: "asking" (macOS is showing its permission question), then "posted";
// "denied" (notifications are off for this app: macOS asks only once, afterwards only System Settings can change it);
// or "error: ...". --alert shows a window instead (with up to four buttons, which AppleScript's dialog cannot) and prints nothing.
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

let settingsURL = "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=local.pretty-paste-link.notify"

func say(_ line: String) {   // one status line for the program that started us, then flush (it may stop reading at once)
    print(line)
    fflush(stdout)
}

func argument(_ name: String) -> String? {
    let a = CommandLine.arguments
    guard let i = a.firstIndex(of: name), i + 1 < a.count else { return nil }
    return a[i + 1]
}

signal(SIGPIPE, SIG_IGN)   // whoever started us may have stopped reading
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

func post(_ message: String) {
    var actions: [UNNotificationAction] = []
    if argument("--log") != nil { actions.append(UNNotificationAction(identifier: "log", title: "Show error log", options: [])) }
    if argument("--config") != nil { actions.append(UNNotificationAction(identifier: "config", title: "Show config", options: [])) }
    actions.append(UNNotificationAction(identifier: "dismiss", title: "Dismiss", options: []))
    center.setNotificationCategories([UNNotificationCategory(identifier: "error", actions: actions, intentIdentifiers: [], options: [.customDismissAction])])
    let content = UNMutableNotificationContent()
    content.title = argument("--title") ?? "pretty-paste-link"
    if let s = argument("--subtitle") { content.subtitle = s }
    content.body = message
    content.categoryIdentifier = "error"
    var info: [String: String] = [:]
    if let l = argument("--log") { info["log"] = l }
    if let c = argument("--config") { info["config"] = c }
    content.userInfo = info
    center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)) { error in
        if let error = error {
            say("error: \(error.localizedDescription)")
            exit(1)
        }
        say("posted")
    }
}

func showAlert(_ message: String) {
    // The first button added is the rightmost and the default one (Return): OK, so a stray key press only dismisses it.
    let alert = NSAlert()
    alert.messageText = argument("--title") ?? "pretty-paste-link"
    alert.informativeText = message
    alert.addButton(withTitle: "OK")
    var others: [String] = []
    if argument("--log") != nil { alert.addButton(withTitle: "Show log"); others.append("log") }
    if argument("--config") != nil { alert.addButton(withTitle: "Open config"); others.append("config") }
    if CommandLine.arguments.contains("--settings") { alert.addButton(withTitle: "Notification settings"); others.append("settings") }
    // runModal's loop only runs timers scheduled for the .common modes
    let timer = Timer(timeInterval: wait, repeats: false) { _ in NSApp.abortModal() }
    RunLoop.main.add(timer, forMode: .common)
    app.activate(ignoringOtherApps: true)
    let r = alert.runModal().rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
    timer.invalidate()
    guard r >= 1, r - 1 < others.count else { exit(0) }
    switch others[r - 1] {
    case "log": if let p = argument("--log") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: p)]) }
    case "config": if let p = argument("--config") { NSWorkspace.shared.open(URL(fileURLWithPath: p)) }
    default: if let u = URL(string: settingsURL) { NSWorkspace.shared.open(u) }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { exit(0) }
}

if let message = argument("--message") {
    if CommandLine.arguments.contains("--alert") {
        DispatchQueue.main.async { showAlert(message) }
    } else {
        center.getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .notDetermined:
                say("asking")   // macOS shows its permission question now, once per app, and remembers the answer
                center.requestAuthorization(options: [.alert, .sound]) { granted, error in
                    if granted { post(message) } else { say("denied"); exit(0) }
                }
            case .denied:
                say("denied")
                exit(0)
            default:
                post(message)
            }
        }
    }
} else {
    wait = 5   // started by macOS for a click: just handle it
}
DispatchQueue.main.asyncAfter(deadline: .now() + wait) { exit(0) }
app.run()
