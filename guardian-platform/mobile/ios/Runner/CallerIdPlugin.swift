import Flutter
import UIKit
import CallKit

/// iOS half of the "securitycenter/callerid" channel. Register from AppDelegate:
///   CallerIdPlugin.register(with: self.registrar(forPlugin: "CallerIdPlugin")!)
public class CallerIdPlugin: NSObject, FlutterPlugin {
    static let group = "group.com.guardian.securitycenter"
    static let ext = "com.guardian.securitycenter.CallDirectory"

    public static func register(with registrar: FlutterPluginRegistrar) {
        let channel = FlutterMethodChannel(name: "securitycenter/callerid", binaryMessenger: registrar.messenger())
        registrar.addMethodCallDelegate(CallerIdPlugin(), channel: channel)
    }

    public func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
        let store = UserDefaults(suiteName: Self.group)
        switch call.method {
        case "isEnabled":
            CXCallDirectoryManager.sharedInstance.getEnabledStatusForExtension(withIdentifier: Self.ext) { status, _ in
                result(status == .enabled)
            }
        case "requestRole":
            CXCallDirectoryManager.sharedInstance.openSettings(completionHandler: nil)
            result(nil)
        case "mark":
            guard let a = call.arguments as? [String: Any], let n = a["number"] as? String, let c = a["category"] as? String,
                  let num = Self.e164(n) else { result(nil); return }
            var blocked = store?.array(forKey: "blocked") as? [Int64] ?? []
            var labelled = store?.dictionary(forKey: "labelled") as? [String: String] ?? [:]
            blocked.removeAll { $0 == num }; labelled.removeValue(forKey: String(num))
            if c == "scam" { blocked.append(num) } else if c != "safe" && c != "unknown" { labelled[String(num)] = "Security Center: reported \(c)" }
            store?.set(blocked, forKey: "blocked"); store?.set(labelled, forKey: "labelled")
            result(nil)
        case "flaggedNumbers":
            let b = (store?.array(forKey: "blocked") as? [Int64] ?? []).map(String.init)
            let l = Array((store?.dictionary(forKey: "labelled") as? [String: String] ?? [:]).keys)
            result(b + l)
        case "reload":
            CXCallDirectoryManager.sharedInstance.reloadExtension(withIdentifier: Self.ext) { err in result(err == nil) }
        default:
            result(FlutterMethodNotImplemented)
        }
    }

    static func e164(_ s: String) -> Int64? {
        var d = s.filter { $0.isNumber }
        if d.count == 10 { d = "1" + d }
        return Int64(d)
    }
}
