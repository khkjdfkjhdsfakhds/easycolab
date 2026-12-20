import AppKit
@preconcurrency import UserNotifications

// MARK: - macOS 原生系统通知中心通知（仅在申请到云端显卡时触发）

@MainActor
final class EasyColabNotificationManager: NSObject, UNUserNotificationCenterDelegate {
    static let shared = EasyColabNotificationManager()

    private static let gpuAllocatedCategoryId = "EASYCOLAB_GPU_ALLOCATED"
    private static let openWindowActionId = "EASYCOLAB_OPEN_WINDOW"

    private override init() {
        super.init()
    }

    func configureOnLaunch() {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        let openAction = UNNotificationAction(
            identifier: Self.openWindowActionId,
            title: L("查看窗口", "Open Window"),
            options: [.foreground]
        )
        let category = UNNotificationCategory(
            identifier: Self.gpuAllocatedCategoryId,
            actions: [openAction],
            intentIdentifiers: [],
            options: []
        )
        center.setNotificationCategories([category])
        ensureAuthorizationRequested()
    }

    func ensureAuthorizationRequested() {
        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { settings in
            guard settings.authorizationStatus == .notDetermined else { return }
            center.requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
        }
    }

    func notifyGPUAllocated(gpuDisplayName: String, endpoint: String, round: Int?) {
        let trimmedEp = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        let shortTag = trimmedEp.isEmpty ? "" : String(trimmedEp.suffix(6))
        let tagSuffix = shortTag.isEmpty ? "" : " (#\(shortTag))"
        let cleanGPU = gpuDisplayName.trimmingCharacters(in: .whitespacesAndNewlines)
        let gpuText = cleanGPU.isEmpty ? "Colab GPU" : cleanGPU

        let title = L("已申请到云端显卡", "Cloud GPU Allocated")
        let body: String
        if let r = round, r > 1 {
            body = L(
                "第 \(r) 轮已分配 \(gpuText)\(tagSuffix)，已开始计费并正在启动服务。",
                "Round \(r): \(gpuText)\(tagSuffix) allocated. Billing started; booting server."
            )
        } else {
            body = L(
                "已分配 \(gpuText)\(tagSuffix)，已开始计费并正在启动服务。",
                "\(gpuText)\(tagSuffix) allocated. Billing started; booting server."
            )
        }

        if !NSApp.isActive {
            NSApp.requestUserAttention(.criticalRequest)
        }

        let categoryId = Self.gpuAllocatedCategoryId
        let center = UNUserNotificationCenter.current()

        @Sendable func postNativeNotification() {
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = body
            content.sound = .default
            content.categoryIdentifier = categoryId
            content.interruptionLevel = .timeSensitive

            let reqId = "easycolab.gpu.\(trimmedEp.isEmpty ? "vm" : trimmedEp).\(UUID().uuidString)"
            let request = UNNotificationRequest(identifier: reqId, content: content, trigger: nil)
            center.add(request) { _ in }
        }

        center.getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .authorized, .provisional:
                postNativeNotification()
            case .notDetermined:
                center.requestAuthorization(options: [.alert, .sound, .badge]) { granted, _ in
                    if granted {
                        postNativeNotification()
                    }
                }
            default:
                break
            }
        }
    }

    private func activateMainWindow() {
        NSApp.unhide(nil)
        NSApp.activate(ignoringOtherApps: true)
        if let win = NSApp.windows.first(where: { !($0 is NSPanel) }) {
            if win.isMiniaturized {
                win.deminiaturize(nil)
            }
            win.makeKeyAndOrderFront(nil)
        }
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound, .list])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        Task { @MainActor in
            self.activateMainWindow()
            completionHandler()
        }
    }
}
