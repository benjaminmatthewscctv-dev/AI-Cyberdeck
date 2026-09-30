import Foundation
import CallKit

/// iOS Call Directory Extension.
///
/// iOS never tells an app about a live incoming call. Instead the app writes a
/// sorted list of numbers with labels into this extension, and iOS shows the
/// label ("Security Center: reported scam") on the incoming-call screen, or
/// blocks the number outright if it is in the blocking list.
///
/// The list is refreshed by the app via CXCallDirectoryManager.reloadExtension
/// after `sync()`. The shared App Group container is where the app leaves the
/// numbers; the extension reads them here.
final class CallDirectoryHandler: CXCallDirectoryProvider {
    private let group = "group.com.guardian.securitycenter"

    override func beginRequest(with context: CXCallDirectoryExtensionContext) {
        context.delegate = self
        let store = UserDefaults(suiteName: group)
        let blocked = (store?.array(forKey: "blocked") as? [Int64] ?? []).sorted()
        let labelled = (store?.dictionary(forKey: "labelled") as? [String: String] ?? [:])
            .compactMap { k, v in Int64(k).map { ($0, v) } }
            .sorted { $0.0 < $1.0 }

        if context.isIncremental { context.removeAllBlockingEntries(); context.removeAllIdentificationEntries() }
        for n in blocked { context.addBlockingEntry(withNextSequentialPhoneNumber: n) }
        for (n, label) in labelled { context.addIdentificationEntry(withNextSequentialPhoneNumber: n, label: label) }
        context.completeRequest()
    }
}

extension CallDirectoryHandler: CXCallDirectoryExtensionContextDelegate {
    func requestFailed(for extensionContext: CXCallDirectoryExtensionContext, withError error: Error) {}
}
