import Foundation
import Security

/// Settings shared by the app and the share extension through the App Group:
/// the server URL in shared UserDefaults, the token in the Keychain using the
/// App Group as its access group (no extra keychain entitlement needed).
enum AppConfig {
    static var appGroupID: String {
        Bundle.main.object(forInfoDictionaryKey: "ReadcastAppGroup") as? String ?? "group.readcast"
    }

    static var defaults: UserDefaults {
        UserDefaults(suiteName: appGroupID) ?? .standard
    }

    static var containerURL: URL {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: appGroupID)
            ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
    }

    private static let serverKey = "serverURL"
    private static let tokenAccount = "readcast.api-token"

    static var serverURL: URL? {
        get { defaults.string(forKey: serverKey).flatMap(URL.init(string:)) }
        set { defaults.set(newValue?.absoluteString, forKey: serverKey) }
    }

    static var token: String? {
        get { Keychain.read(account: tokenAccount, group: appGroupID) }
        set {
            if let newValue, !newValue.isEmpty {
                Keychain.write(newValue, account: tokenAccount, group: appGroupID)
            } else {
                Keychain.delete(account: tokenAccount, group: appGroupID)
            }
        }
    }

    static var serverConfig: ServerConfig? {
        guard let url = serverURL, let token, !token.isEmpty else { return nil }
        return ServerConfig(baseURL: url, token: token)
    }
}

struct ServerConfig: Equatable {
    let baseURL: URL
    let token: String
}

enum Keychain {
    private static func query(account: String, group: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "readcast",
            kSecAttrAccount as String: account,
            kSecAttrAccessGroup as String: group,
        ]
    }

    static func read(account: String, group: String) -> String? {
        var q = query(account: account, group: group)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func write(_ value: String, account: String, group: String) {
        let data = Data(value.utf8)
        let q = query(account: account, group: group)
        let update = [kSecValueData as String: data]
        if SecItemUpdate(q as CFDictionary, update as CFDictionary) == errSecItemNotFound {
            var add = q
            add[kSecValueData as String] = data
            // Readable after first unlock, so the share extension and background
            // playback can use it while the phone is locked.
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            SecItemAdd(add as CFDictionary, nil)
        }
    }

    static func delete(account: String, group: String) {
        SecItemDelete(query(account: account, group: group) as CFDictionary)
    }
}
