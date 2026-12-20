import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - 核心视图模型 (ViewModel)

final class SameOriginAdminRedirect: NSObject, URLSessionTaskDelegate {
    static func permits(_ target: URL?, from origin: URL?) -> Bool {
        guard let target, let origin, let host = origin.host, !host.isEmpty,
              target.scheme?.lowercased() == "https", origin.scheme?.lowercased() == "https",
              target.user == nil, target.password == nil, origin.user == nil, origin.password == nil else { return false }
        return target.host?.lowercased() == host.lowercased() && (target.port ?? 443) == (origin.port ?? 443)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        guard let original = task.originalRequest, Self.permits(request.url, from: original.url) else {
            completionHandler(nil)
            return
        }
        var redirected = request
        redirected.setValue(original.value(forHTTPHeaderField: "Authorization"), forHTTPHeaderField: "Authorization")
        completionHandler(redirected)
    }
}

@MainActor
class StudioViewModel: ObservableObject {
    var cachedBridgePythonBin: String? = nil

    var bridgeScript: String { LocalRuntimePaths.resolveBundledOrRepoFile("colab_bridge.py") }
    var localCanvasProxyScript: String { LocalRuntimePaths.resolveBundledOrRepoFile("local_canvas_proxy.py") }
    var appPyPath: String { LocalRuntimePaths.resolveBundledOrRepoFile("app.py") }

    @Published var maskServerURL: Bool = UserDefaults.standard.bool(forKey: "maskServerURL") {
        didSet { UserDefaults.standard.set(maskServerURL, forKey: "maskServerURL") }
    }

    func maskedURLDisplay(_ rawURL: String) -> String {
        let trimmed = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard maskServerURL, !trimmed.isEmpty else { return trimmed }
        if let u = URL(string: trimmed), let scheme = u.scheme, let host = u.host {
            let parts = host.split(separator: ".")
            let suffix = parts.count >= 2 ? parts.suffix(2).joined(separator: ".") : host
            return "\(scheme)://••••••••••••.\(suffix)"
        }
        return "https://••••••••••••"
    }

    static func normalizeServerURL(_ rawURL: String) -> String {
        var raw = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while raw.hasSuffix("/") { raw.removeLast() }
        return raw
    }

    private static func savedAdminPassword(for address: String) -> String {
        let normalized = normalizeServerURL(address)
        guard !normalized.isEmpty else { return "" }
        let passwords = UserDefaults.standard.dictionary(forKey: "adminPasswordsByURL") as? [String: String]
        return passwords?[normalized] ?? passwords?[address] ?? ""
    }

    @Published var colabServerURL: String = UserDefaults.standard.string(forKey: "colabServerURL") ?? "" {
        didSet {
            let normalizedOld = Self.normalizeServerURL(oldValue)
            let normalizedNew = Self.normalizeServerURL(colabServerURL)
            if normalizedOld != normalizedNew {
                let saved = Self.savedAdminPassword(for: colabServerURL)
                if !saved.isEmpty {
                    adminPassword = saved
                } else if !normalizedOld.isEmpty || normalizedNew.isEmpty {
                    adminPassword = ""
                } else if !adminPassword.isEmpty {
                    var passwords = UserDefaults.standard.dictionary(forKey: "adminPasswordsByURL") as? [String: String] ?? [:]
                    passwords[normalizedNew] = adminPassword
                    UserDefaults.standard.set(passwords, forKey: "adminPasswordsByURL")
                }
                if !isSwitchingActiveCard {
                    remoteApiKeySynced = false
                    remoteIdleSynced = false
                    remoteContextSynced = false
                    remoteComfyProfileSynced = false
                    isSwitchingComfyProfile = false
                    localComfySwitchGeneration += 1
                    remoteComfySwitching = false
                    remoteSwitchTargetProfile = ""
                    clearPendingComfyStart(bumpGeneration: true)
                    lastRemoteSwitchSeq = 0
                    lastRemoteStatusSeq = 0
                    lastRemoteActiveProfile = nil
                    lastSyncedRemotePrewarmGroups = nil
                    remoteSimpAIMainPort = 28186
                    remoteSimpAIComfyPort = 8187
                    remoteForgeNeoPort = 27861
                    lastIdleSyncAttemptAt = .distantPast
                    lastContextSyncAttemptAt = .distantPast
                    lastComfyProfileSyncAttemptAt = .distantPast
                    if let matched = managedCardsByEndpoint.values.first(where: { Self.normalizeServerURL($0.serverURL) == normalizedNew }) {
                        selectedInstanceEndpoint = matched.endpoint
                    } else if let selEp = selectedInstanceEndpoint,
                              let selConn = managedCardsByEndpoint[selEp],
                              Self.normalizeServerURL(selConn.serverURL) != normalizedNew {
                        selectedInstanceEndpoint = nil
                    }
                    syncActiveLocalCanvasProxyPort()
                }
            }
            UserDefaults.standard.set(colabServerURL, forKey: "colabServerURL")
        }
    }

    @Published var adminPassword = StudioViewModel.savedAdminPassword(
        for: UserDefaults.standard.string(forKey: "colabServerURL") ?? ""
    ) {
        didSet {
            let key = normalizedBaseURL
            guard !key.isEmpty else { return }
            if !isSwitchingActiveCard,
               let ep = currentManagedOrSelectedEndpoint(),
               var conn = managedCardsByEndpoint[ep],
               Self.normalizeServerURL(conn.serverURL) == key,
               conn.adminPassword != adminPassword {
                conn.adminPassword = adminPassword
                managedCardsByEndpoint[ep] = conn
                persistManagedCards()
            }
            guard adminPassword != Self.savedAdminPassword(for: key) else { return }
            var passwords = UserDefaults.standard.dictionary(forKey: "adminPasswordsByURL") as? [String: String] ?? [:]
            passwords[key] = adminPassword.isEmpty ? nil : adminPassword
            if colabServerURL != key {
                passwords.removeValue(forKey: colabServerURL)
            }
            UserDefaults.standard.set(passwords, forKey: "adminPasswordsByURL")
            syncLocalCanvasProxyTargetIfNeeded()
        }
    }
    @Published var hfToken: String = UserDefaults.standard.string(forKey: "hfToken") ?? "" {
        didSet { UserDefaults.standard.set(hfToken, forKey: "hfToken") }
    }
    @Published var localConfigHasHFToken: Bool = false
    @Published var localConfigHFTokenSource: String = ""
    @Published var comfyHFModelRepo: String = UserDefaults.standard.string(forKey: "comfyHFModelRepo") ?? "" {
        didSet { UserDefaults.standard.set(comfyHFModelRepo, forKey: "comfyHFModelRepo") }
    }

    var hasEffectiveHFToken: Bool {
        !hfToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || localConfigHasHFToken
    }

    var hfTokenPillTitle: String {
        if !hfToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return L("HF Token 已填", "HF Token Set")
        }
        if localConfigHasHFToken {
            return L("HF Token 已自动读取", "HF Token (Local Config)")
        }
        return L("HF Token 未填", "HF Token Empty")
    }

    // 默认初始文案（支持中英文双向无损切换）
    static let defaultGpuNameZh = "未连接 Colab 服务端"
    static let defaultGpuNameEn = "Colab Server Disconnected"
    static let defaultModelNameZh = "未加载"
    static let defaultModelNameEn = "Not Loaded"
    static let defaultComfyStatusZh = "尚未启动云端 ComfyUI 工作台"
    static let defaultComfyStatusEn = "Cloud ComfyUI Studio Not Started"
    static let defaultComfyPersistZh = "Google Drive 自动软链持久化"
    static let defaultComfyPersistEn = "Google Drive Auto-Symlink Persistence"
    static let defaultReadyStatusZh = "就绪：可在左侧一键唤醒云端实例，部署后免密打开 ComfyUI 节点画布。"
    static let defaultReadyStatusEn = "Ready: wake a cloud GPU instance on the left, then open your ComfyUI canvas without password prompts."
    static let defaultWelcomeLinesZh: [String] = [
        "欢迎使用 EasyColab ComfyUI 云端工作台",
        "支持一键唤醒 Colab GPU 实例、多工作区持久化（全能整合 / Qwen 2.1 / MiniMax H3 / SDXL），并支持本机浏览器直接免密打开全屏画布。"
    ]
    static let defaultWelcomeLinesEn: [String] = [
        "Welcome to EasyColab ComfyUI Cloud Studio",
        "Supports 1-click Colab GPU wake, Drive workspaces (All-in-One / Qwen 2.1 / MiniMax H3 / SDXL), and direct passwordless canvas access from this Mac."
    ]
    static let clearedConsoleLineZh = "已清空历史输出，正在监听云端实时日志..."
    static let clearedConsoleLineEn = "Cleared log history. Listening for live cloud logs..."

    // Colab CLI 唤醒与真实账本状态
    @Published var cliLoggedIn: Bool = false
    @Published var accountEmail: String = ""
    @Published var savedGoogleAccounts: [SavedGoogleAccountItem] = []
    @Published var isSwitchingGoogleAccount: Bool = false
    @Published var showOAuthCodeInput: Bool = false
    @Published var oauthCodeText: String = ""
    @Published var officialCUBalance: Double? = nil

    func displaySavedAccountLabel(_ email: String) -> String {
        let raw = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return L("已连接", "Connected") }
        if maskServerURL, let atIdx = raw.firstIndex(of: "@") {
            let prefix = String(raw[..<atIdx].prefix(2))
            let domain = String(raw[atIdx...])
            return "\(prefix)•••\(domain)"
        }
        return raw
    }

    func compactSavedAccountLabel(_ item: SavedGoogleAccountItem) -> String {
        let label = displaySavedAccountLabel(item.email)
        if let bal = item.last_known_balance {
            return "\(label) · \(String(format: "%.1f", bal)) CU"
        }
        return label
    }

    var displayAccountLabel: String {
        guard cliLoggedIn else { return L("未绑定", "Unbound") }
        let raw = accountEmail.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return L("已连接", "Connected") }
        return displaySavedAccountLabel(raw)
    }
    @Published var officialBurnRate: Double? = nil
    @Published var activeVMCount: Int = 0
    @Published var activeCloudSessions: [BridgeSessionItem] = []
    @Published var selectedInstanceEndpoint: String? = nil {
        didSet { syncActiveLocalCanvasProxyPort() }
    }
    @Published var managedCardsByEndpoint: [String: ManagedCardConnection] = [:]
    @Published var releasingEndpoints: Set<String> = []
    @Published var pendingReleaseSession: BridgeSessionItem? = nil
    @Published var wakeGPUChoice: String = {
        let saved = UserDefaults.standard.string(forKey: "wakeGPUChoiceV2") ?? "G4"
        return ColabGPUSpec.normalizeChoice(saved)
    }() {
        didSet {
            let normalized = ColabGPUSpec.normalizeChoice(wakeGPUChoice)
            if wakeGPUChoice != normalized {
                wakeGPUChoice = normalized
                return
            }
            UserDefaults.standard.set(normalized, forKey: "wakeGPUChoiceV2")
        }
    }
    @Published var gpuPreferences: [GPUPreferenceItem] = {
        let key = "easycolab.macos.gpu_preferences.v1"
        if let data = UserDefaults.standard.data(forKey: key),
           let decoded = try? JSONDecoder().decode([GPUPreferenceItem].self, from: data) {
            return ColabGPUSpec.normalizedGPUPreferences(decoded)
        }
        return ColabGPUSpec.defaultGPUPreferences()
    }()
    @Published var isAutoFallbackWake: Bool = false
    @Published var autoWakeRound: Int = 0
    @Published var isWakingColab: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var isDisconnecting: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }

    // 远端 GPU 与多模型驻留状态
    @Published var isConnected: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var gpuName: String = L(StudioViewModel.defaultGpuNameZh, StudioViewModel.defaultGpuNameEn) {
        didSet { let c = stripEmoji(gpuName); if c != gpuName { gpuName = c } }
    }
    @Published var vramFreeGB: Double = 0.0
    @Published var vramTotalGB: Double = 0.0
    @Published var vramUsedGB: Double = 0.0
    @Published var ramTotalGB: Double = 0.0
    @Published var ramUsedGB: Double = 0.0
    @Published var ramFreeGB: Double = 0.0
    @Published var diskTotalGB: Double = 0.0
    @Published var diskUsedGB: Double = 0.0
    @Published var diskFreeGB: Double = 0.0
    @Published var shmTotalGB: Double = 0.0
    @Published var shmUsedGB: Double = 0.0
    @Published var shmFreeGB: Double = 0.0
    @Published var driveTotalGB: Double = 0.0
    @Published var driveUsedGB: Double = 0.0
    @Published var driveFreeGB: Double = 0.0
    @Published var vramHistoryPct: [Double] = []
    @Published var ramHistoryPct: [Double] = []
    @Published var diskHistoryPct: [Double] = []
    @Published var combinedTelemetryChartMode: Bool = false
    @Published var selectedModelId: String = "comfyui_studio"
    @Published var customModels: [OpenModelSpec] = []
    @Published var showAddCustomModelSheet: Bool = false
    @Published var customRepoInput: String = ""
    @Published var customIncludePatternInput: String = ""
    @Published var customDisplayNameInput: String = ""
    @Published var customModalityInput: String = "auto"
    @Published var isRegisteringCustomModel: Bool = false
    @Published var customModelErrorMessage: String = ""
    @Published var trendingHFModels: [HFTrendingModelItem] = []
    @Published var trendingHFCategory: String = "all"
    @Published var isLoadingTrendingHF: Bool = false
    @Published var activeHFModelDetail: HFModelDetailInfo? = nil
    @Published var isLoadingHFModelDetail: Bool = false
    @Published var hfModelDetailErrorMessage: String = ""
    @Published var showHFModelDetailOverlay: Bool = false
    @Published var loadedModelId: String? = nil
    @Published var loadedModelIds: [String] = []
    @Published var loadedModelsDetail: [LoadedModelSummary] = []
    @Published var modelLoaded: Bool = false
    @Published var isUnloadingModel: Bool = false
    @Published var currentModelName: String = L(StudioViewModel.defaultModelNameZh, StudioViewModel.defaultModelNameEn) {
        didSet { let c = stripEmoji(currentModelName); if c != currentModelName { currentModelName = c } }
    }

    // 算力额度账本
    @Published var totalBudgetCU: Double = {
        UserDefaults.standard.double(forKey: "totalBudgetCU")
    }() {
        didSet { UserDefaults.standard.set(totalBudgetCU, forKey: "totalBudgetCU") }
    }
    @Published var uptimeSeconds: Int = 0
    @Published var cuBurnRatePerHour: Double = 0.0
    @Published var sessionCUUsed: Double = 0.0
    @Published var idleTimeoutMinutes: Int = {
        if UserDefaults.standard.object(forKey: "idleTimeoutMinutes") == nil { return 30 }
        let saved = UserDefaults.standard.integer(forKey: "idleTimeoutMinutes")
        return [0, 15, 30, 60].contains(saved) ? saved : 30
    }() {
        didSet {
            UserDefaults.standard.set(idleTimeoutMinutes, forKey: "idleTimeoutMinutes")
        }
    }
    @Published var idleRemainingSeconds: Int = 1800
    var remoteIdleSynced: Bool = false
    @Published var drivePersisted: Bool = false
    @Published var bf16ShardsCount: Int = 0
    @Published var liveConsoleLines: [String] = (
        LanguageManager.shared.isEN ? StudioViewModel.defaultWelcomeLinesEn : StudioViewModel.defaultWelcomeLinesZh
    )

    // 当前选中模型的权重明细
    @Published var modelFiles: [ModelFileItem] = []
    @Published var downloadedCount: Int = 0
    @Published var totalFileCount: Int = 0
    @Published var allDownloaded: Bool = false
    @Published var totalDiskSizeGB: Double = 0.0
    @Published var isDownloadingWeights: Bool = false
    @Published var isLoadingModel: Bool = false

    // ComfyUI 云端工作台与 Google Drive 软链持久化状态
    @Published var comfyRunning: Bool = false
    @Published var comfyStarting: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var comfySyncingDrive: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var comfyDownloadingWeight: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var comfyInstallingPackId: String = ""
    @Published var isSwitchingComfyProfile: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    var localComfySwitchGeneration: Int = 0
    @Published var remoteComfySwitching: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var remoteSwitchTargetProfile: String = ""
    var isComfyWorkspaceSwitching: Bool {
        isSwitchingComfyProfile || remoteComfySwitching
    }
    func isSwitchingAwayFromProfile(_ expectedProfile: String) -> Bool {
        if isSwitchingComfyProfile { return true }
        if remoteComfySwitching {
            let target = remoteSwitchTargetProfile.trimmingCharacters(in: .whitespacesAndNewlines)
            if !target.isEmpty
                && Self.normalizeComfyWorkspaceProfile(target) != Self.normalizeComfyWorkspaceProfile(expectedProfile) {
                return true
            }
        }
        return false
    }
    var pendingComfyStartProfile: String? = nil
    var pendingComfyStartRequestedAt: Date? = nil
    var pendingComfyStartBaseSwitchSeq: Int = 0
    var pendingComfyStartAwaitingServerAck: Bool = false
    var localComfyStartGeneration: Int = 0
    var lastRemoteSwitchSeq: Int = 0
    var lastRemoteStatusSeq: Int = 0
    var lastRemoteActiveProfile: String? = nil

    func beginPendingComfyStart(_ profile: String) -> Int {
        localComfyStartGeneration += 1
        pendingComfyStartProfile = profile
        pendingComfyStartRequestedAt = Date()
        pendingComfyStartBaseSwitchSeq = lastRemoteSwitchSeq
        pendingComfyStartAwaitingServerAck = true
        return localComfyStartGeneration
    }

    func clearPendingComfyStart(bumpGeneration: Bool = false) {
        if bumpGeneration {
            localComfyStartGeneration += 1
        }
        pendingComfyStartProfile = nil
        pendingComfyStartRequestedAt = nil
        pendingComfyStartBaseSwitchSeq = 0
        pendingComfyStartAwaitingServerAck = false
    }
    var lastSyncedRemotePrewarmGroups: [String]? = nil
    @Published var comfyPresetPacks: [ComfyPresetPackItem] = DEFAULT_COMFY_PRESET_PACKS
    @Published var comfyProgress: Double = 0.0
    @Published var comfyStatusMessage: String = L(StudioViewModel.defaultComfyStatusZh, StudioViewModel.defaultComfyStatusEn) {
        didSet { let c = stripEmoji(comfyStatusMessage); if c != comfyStatusMessage { comfyStatusMessage = c } }
    }
    @Published var comfyPublicURL: String = ""
    @Published var simpaiComfyURL: String = ""
    @Published var simpaiComfyReady: Bool = false
    @Published var forgeNeoRunning: Bool = false
    @Published var forgeNeoStarting: Bool = false
    @Published var forgeNeoURL: String = ""
    @Published var forgeNeoStatus: String = ""
    @Published var isTogglingForgeNeo: Bool = false
    @Published var isSyncingSimpAIState: Bool = false
    @Published var comfyQueueRunning: Int = 0
    @Published var comfyQueuePending: Int = 0
    @Published var comfyPersistenceLabel: String = L(StudioViewModel.defaultComfyPersistZh, StudioViewModel.defaultComfyPersistEn)
    @Published var comfyDrivePersisted: Bool = false
    @Published var comfyPersistRoot: String = "/content/drive/MyDrive/EasyColab_ComfyUI"
    @AppStorage("comfyWorkspaceProfile") var comfyWorkspaceProfile: String = "sdxl"
    @AppStorage("autoStartComfyOnWake") var autoStartComfyOnWake: Bool = true
    @Published var prewarmComfyModelsOnStart: Bool = {
        if UserDefaults.standard.object(forKey: "prewarmComfyModelsOnStart") == nil { return true }
        return UserDefaults.standard.bool(forKey: "prewarmComfyModelsOnStart")
    }() {
        didSet { UserDefaults.standard.set(prewarmComfyModelsOnStart, forKey: "prewarmComfyModelsOnStart") }
    }
    @Published var comfyPrewarmState: String = "idle"
    @Published var comfyPrewarmMessage: String = ""
    @Published var isTriggeringComfyPrewarm: Bool = false
    @Published var isFreeingComfyVRAM: Bool = false
    @Published var allInOnePrewarmGroups: Set<String> = {
        if let saved = UserDefaults.standard.stringArray(forKey: "allInOnePrewarmGroupsV1") {
            return Set(saved.filter { StudioViewModel.allInOnePrewarmGroupOrder.contains($0) })
        }
        return ["qwen21"]
    }() {
        didSet {
            let ordered = StudioViewModel.allInOnePrewarmGroupOrder.filter { allInOnePrewarmGroups.contains($0) }
            UserDefaults.standard.set(ordered, forKey: "allInOnePrewarmGroupsV1")
        }
    }
    @Published var comfyLastSyncTS: Int = 0
    var remoteComfyProfileSynced: Bool = false
    var lastComfyProfileSyncAttemptAt: Date = .distantPast

    static let builtInComfyWorkspaceProfiles: [String] = ["simpai", "allinone", "sdxl", "h3", "qwen21"]
    static let allInOnePrewarmGroupOrder: [String] = ["qwen21", "sdxl", "h3_image", "h3_video"]

    var orderedAllInOnePrewarmGroups: [String] {
        Self.allInOnePrewarmGroupOrder.filter { allInOnePrewarmGroups.contains($0) }
    }

    func toggleAllInOnePrewarmGroup(_ groupId: String) {
        guard Self.allInOnePrewarmGroupOrder.contains(groupId) else { return }
        if allInOnePrewarmGroups.contains(groupId) {
            allInOnePrewarmGroups.remove(groupId)
        } else {
            allInOnePrewarmGroups.insert(groupId)
        }
    }

    var allInOneDefaultWorkflowPreview: String {
        let selected = orderedAllInOnePrewarmGroups
        if selected.isEmpty || selected.contains("qwen21") {
            return L("Qwen 2.1 双线工作流（默认）", "Qwen 2.1 Dual Workflow (Default)")
        }
        if selected.contains("h3_image") {
            return L("MiniMax H3 图像工作流（按显存自动匹配）", "MiniMax H3 Image Workflow (Auto GPU Tier)")
        }
        if selected.contains("h3_video") {
            return L("MiniMax H3 单图生有声视频工作流（按显存自动匹配）", "MiniMax H3 I2V+Audio Workflow (Auto GPU Tier)")
        }
        return L("SDXL 基础工作流", "SDXL Base Workflow")
    }

    static func normalizeComfyWorkspaceProfile(_ profile: String?) -> String {
        let raw = (profile ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if raw.isEmpty {
            return "sdxl"
        }
        if ["simpai", "simpai_studio", "simpai-studio", "simpleai"].contains(raw) {
            return "simpai"
        }
        if ["allinone", "all_in_one", "all-in-one", "merged", "unified", "all"].contains(raw) {
            return "allinone"
        }
        if ["h3", "h3_image", "minimax_h3", "minimax-h3"].contains(raw) {
            return "h3"
        }
        if ["qwen21", "qwen2.1", "qwen2_1", "qwen_21", "qwen-21", "qwen_2.1", "qwen-2.1", "qwen-image-2.1", "qwen_image_21", "qwen_image_2.1", "qwen-image-21", "qwenimage21"].contains(raw) {
            return "qwen21"
        }
        if ["sdxl", "default", "comfyui", "sdxl_main", "main"].contains(raw) {
            return "sdxl"
        }
        // Preserve valid dynamic backend/manifest profile IDs instead of coercing to "sdxl"
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz0123456789_-")
        if raw.count <= 48,
           let first = raw.unicodeScalars.first,
           CharacterSet.alphanumerics.contains(first),
           raw.unicodeScalars.allSatisfy({ allowed.contains($0) }) {
            return raw
        }
        return "sdxl"
    }

    static func defaultComfyPersistRoot(for profile: String) -> String {
        let normalized = normalizeComfyWorkspaceProfile(profile)
        switch normalized {
        case "simpai":
            return "/content/drive/MyDrive/EasyColab_SimpAI"
        case "allinone":
            return "/content/drive/MyDrive/EasyColab_AllInOne"
        case "h3":
            return "/content/drive/MyDrive/EasyColab_H3"
        case "qwen21":
            return "/content/drive/MyDrive/EasyColab_Qwen21"
        case "sdxl":
            return "/content/drive/MyDrive/EasyColab_ComfyUI"
        default:
            return "/content/drive/MyDrive/EasyColab_\(normalized)"
        }
    }

    var isSimpAIProfileSelected: Bool {
        Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile) == "simpai"
    }

    var isSimpAIEmbeddedComfyReady: Bool {
        comfyRunning && !isComfyWorkspaceSwitching && simpaiComfyReady
    }

    var sshMainDisplayPort: Int {
        sshForwardPorts["simpai_main"] ?? 8186
    }

    var sshComfyDisplayPort: Int {
        sshForwardPorts["simpai_comfy"] ?? 8187
    }
    @Published var comfyCustomNodesCount: Int = 0
    @Published var comfyModelsCount: Int = 0
    @Published var comfyWorkflowsCount: Int = 0
    @Published var comfyRecentOutputs: [ComfyOutputMediaItem] = []
    @Published var comfyUnloadOthersOnStart: Bool = false
    @Published var comfyWeightSourceInput: String = ""
    @Published var comfyWeightFilenameInput: String = ""
    @Published var comfyWeightSubfolder: String = "diffusion_models"
    @Published var comfyPullingOutputRelPath: String? = nil
    @Published var modelTaskProgress: Double = 0.0

    @Published var selectedPrecision: String = "bf16"
    @Published var selectedOffload: String = "disk"

    // 任务模式与生成参数
    @Published var taskModeId: String = "comfy_canvas"
    @Published var visualPrompt: String = PRESET_TEMPLATES[0].visual
    @Published var negativePrompt: String = ""
    @Published var soundscapePrompt: String = PRESET_TEMPLATES[0].soundscape
    @Published var musicPrompt: String = PRESET_TEMPLATES[0].music
    @Published var firstFrameImage: NSImage? = nil
    @Published var lastFrameImage: NSImage? = nil
    @Published var selectedVideoResolution: ResolutionOption = VIDEO_RESOLUTIONS[0]
    @Published var selectedImageResolution: ResolutionOption = IMAGE_RESOLUTIONS[0]
    @Published var numFrames: Double = 124
    @Published var inferenceSteps: Double = 35
    @Published var fps: Double = 24
    @Published var seed: Int = 42
    @Published var randomizeSeed: Bool = true
    @Published var batchCount: Int = 1
    @Published var denoisingStrength: Double = 0.70

    // Qwen3.8-27B / GGUF 对话与双协议 API 网关专属参数（支持最高 256K 上下文）
    @Published var contextLengthK: Int = {
        let saved = UserDefaults.standard.integer(forKey: "qwenContextLengthK")
        if saved >= 4 && saved <= 256 { return saved }
        return 32
    }() {
        didSet {
            let clamped = contextLengthK.clamped(to: 4...256)
            if contextLengthK != clamped {
                contextLengthK = clamped
                return
            }
            UserDefaults.standard.set(clamped, forKey: "qwenContextLengthK")
        }
    }
    @Published var loadedContextLengthTokens: Int = 0
    var remoteContextSynced: Bool = false

    var contextLengthTokens: Int {
        contextLengthK.clamped(to: 4...256) * 1024
    }

    @Published var enableThinking: Bool = true {
        didSet {
            // 自动对齐 Unsloth Qwen3.8 官方推荐混合思考采样表
            if enableThinking {
                temperature = 1.0
                topP = 0.95
                presencePenalty = 0.0
            } else {
                temperature = 0.7
                topP = 0.80
                presencePenalty = 1.5
            }
        }
    }
    @Published var reasoningEffort: String = {
        let saved = UserDefaults.standard.string(forKey: "reasoningEffort") ?? "medium"
        return ["low", "medium", "high", "xhigh"].contains(saved) ? saved : "medium"
    }() {
        didSet {
            UserDefaults.standard.set(reasoningEffort, forKey: "reasoningEffort")
        }
    }
    @Published var maxNewTokens: Double = 16384
    @Published var temperature: Double = 1.0
    @Published var topP: Double = 0.95
    @Published var presencePenalty: Double = 0.0
    @Published var chatHistory: [ChatTurnItem] = []

    let apiKeyEnabled = true
    @Published var apiAccessKey: String = {
        if let saved = UserDefaults.standard.string(forKey: "apiAccessKey"), !saved.isEmpty {
            return saved
        }
        let generated = "sk-colab-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(20).lowercased()
        UserDefaults.standard.set(generated, forKey: "apiAccessKey")
        return generated
    }() {
        didSet {
            UserDefaults.standard.set(apiAccessKey, forKey: "apiAccessKey")
        }
    }
    @Published var apiRequestCount: Int = 0
    @Published var remoteApiKeySynced: Bool = false

    // 任务进度与生成耗时状态
    @Published var isGenerating: Bool = false {
        didSet { syncMacOSRuntimeActivityAssertion() }
    }
    @Published var progressValue: Double = 0.0
    @Published var currentJobElapsed: Double = 0.0
    @Published var lastCompletedElapsed: Double? = nil
    @Published var mediaElapsedMap: [String: Double] = (
        UserDefaults.standard.dictionary(forKey: "mediaElapsedSecondsMap") as? [String: Double]
    ) ?? [:] {
        didSet {
            UserDefaults.standard.set(mediaElapsedMap, forKey: "mediaElapsedSecondsMap")
        }
    }
    @Published var statusMessage: String = L(StudioViewModel.defaultReadyStatusZh, StudioViewModel.defaultReadyStatusEn) {
        didSet { let c = stripEmoji(statusMessage); if c != statusMessage { statusMessage = c } }
    }

    var displayGpuName: String { localizeServerText(gpuName) }
    var displayCurrentModelName: String { localizeServerText(currentModelName) }
    var displayComfyStatusMessage: String { localizeServerText(comfyStatusMessage) }
    var displayComfyPersistenceLabel: String { localizeServerText(comfyPersistenceLabel) }
    var displayStatusMessage: String { localizeServerText(statusMessage) }

    // 多媒体预览与本地历史记录
    @Published var currentMediaURL: URL? = nil
    @Published var currentPreviewImage: NSImage? = nil
    @Published var player: AVPlayer? = nil
    @Published var localMediaItems: [LocalMediaItem] = []
    @Published var showColabGuideSheet: Bool = false
    @Published var guideInitialStep: Int = 0
    @Published var showDisconnectConfirm: Bool = false
    @Published var openingBrowserServiceKey: String? = nil

    var languageObserver: NSObjectProtocol? = nil

    func toggleLanguage() {
        LanguageManager.shared.toggle()
    }

    func syncLocalizedDynamicTexts() {
        let isEN = LanguageManager.shared.isEN
        if gpuName == Self.defaultGpuNameZh || gpuName == Self.defaultGpuNameEn {
            gpuName = isEN ? Self.defaultGpuNameEn : Self.defaultGpuNameZh
        }
        if currentModelName == Self.defaultModelNameZh || currentModelName == Self.defaultModelNameEn {
            currentModelName = isEN ? Self.defaultModelNameEn : Self.defaultModelNameZh
        }
        if comfyStatusMessage == Self.defaultComfyStatusZh || comfyStatusMessage == Self.defaultComfyStatusEn {
            comfyStatusMessage = isEN ? Self.defaultComfyStatusEn : Self.defaultComfyStatusZh
        }
        if comfyPersistenceLabel == Self.defaultComfyPersistZh || comfyPersistenceLabel == Self.defaultComfyPersistEn {
            comfyPersistenceLabel = isEN ? Self.defaultComfyPersistEn : Self.defaultComfyPersistZh
        }
        if statusMessage == Self.defaultReadyStatusZh || statusMessage == Self.defaultReadyStatusEn {
            statusMessage = isEN ? Self.defaultReadyStatusEn : Self.defaultReadyStatusZh
        }
        if liveConsoleLines == Self.defaultWelcomeLinesZh || liveConsoleLines == Self.defaultWelcomeLinesEn {
            liveConsoleLines = isEN ? Self.defaultWelcomeLinesEn : Self.defaultWelcomeLinesZh
        } else if liveConsoleLines == [Self.clearedConsoleLineZh] || liveConsoleLines == [Self.clearedConsoleLineEn] {
            liveConsoleLines = [isEN ? Self.clearedConsoleLineEn : Self.clearedConsoleLineZh]
        }
        for tpl in PRESET_TEMPLATES where tpl.visualZh != tpl.visualEn {
            if visualPrompt == tpl.visualZh || visualPrompt == tpl.visualEn {
                visualPrompt = tpl.visual
                break
            }
        }
    }

    func openOnboardingGuide(step: Int = 0) {
        guideInitialStep = max(0, min(3, step))
        showColabGuideSheet = true
    }

    var heartbeatTask: Task<Void, Never>? = nil
    var generationTimerTask: Task<Void, Never>? = nil
    var generationStartedAt: Date? = nil
    var consecutiveStatusFailures: Int = 0
    var isShowingDisconnectStatusBanner: Bool = false
    private var inFlightSilentStatusTask: Task<Void, Never>? = nil
    private var inFlightSilentStatusBase: String = ""
    private var inFlightSilentStatusToken: UUID? = nil
    var lastTelemetrySampleDate: Date = .distantPast
    let maxTelemetrySamples: Int = 48

    var isBusyRemoteTransition: Bool {
        isGenerating || comfyStarting || isComfyWorkspaceSwitching || isDownloadingWeights || isLoadingModel
    }

    static func isDisconnectOrErrorBanner(_ msg: String) -> Bool {
        let lower = msg.lowercased()
        let markers = [
            "连接中断", "已重置本地常驻状态", "无法连接至 colab", "连接失败", "云端 colab 推理服务已停止",
            "disconnected from colab", "unable to reach colab", "connection failed", "cloud colab server has stopped"
        ]
        return markers.contains { lower.contains($0) }
    }

    func connectedStatusSummaryMessage() -> String {
        if activeModelSpec.modality == .comfyUI {
            if isSimpAIProfileSelected {
                if comfyRunning && (!comfyPublicURL.isEmpty || sshForwardActive) {
                    return L(
                        "已连接 \(gpuName) | SimpAI 全能工作台在线就绪，可直接在浏览器打开使用。",
                        "Connected to \(gpuName) | SimpAI Studio is online and ready."
                    )
                }
                return L(
                    "已连接 \(gpuName) | \(comfyStatusMessage)",
                    "Connected to \(gpuName) | \(localizeServerText(comfyStatusMessage))"
                )
            }
            if comfyRunning && !comfyPublicURL.isEmpty {
                return L(
                    "已连接 \(gpuName) | ComfyUI 画布在线就绪，可直接在浏览器打开。",
                    "Connected to \(gpuName) | ComfyUI canvas is online and ready."
                )
            }
            return L(
                "已连接 \(gpuName) | \(comfyStatusMessage)",
                "Connected to \(gpuName) | \(localizeServerText(comfyStatusMessage))"
            )
        }
        if isSelectedModelLoadedInVRAM {
            return L(
                "已连接 \(gpuName) | \(activeModelSpec.name) 已驻留显存，可立即开始生成！",
                "Connected to \(gpuName) | \(activeModelSpec.name) is in VRAM and ready to generate!"
            )
        }
        if allDownloaded {
            return L(
                "已连接 \(gpuName) | \(activeModelSpec.name) 权重已就绪 (\(String(format: "%.1f", totalDiskSizeGB)) GB)，请点击「加载到显存」。",
                "Connected to \(gpuName) | \(activeModelSpec.name) weights ready (\(String(format: "%.1f", totalDiskSizeGB)) GB). Click 'Load to VRAM'."
            )
        }
        return L(
            "已连接 \(gpuName) | \(activeModelSpec.name) 权重进度 \(downloadedCount)/\(totalFileCount)，请先点击「下载权重」。",
            "Connected to \(gpuName) | \(activeModelSpec.name) weights \(downloadedCount)/\(totalFileCount). Click 'Download Weights' first."
        )
    }

    // macOS 防 App Nap 休眠断言与常驻外部 Runtime Proxy 保活守护进程状态
    var runtimeActivityToken: NSObjectProtocol? = nil
    var activeWakeProcess: Process? = nil
    var activeWakeToken: UUID = UUID()
    var wakeObtainedURLThisRun: Bool = false
    var wakeReceivedErrorThisRun: Bool = false
    var keepaliveDaemonProcess: Process? = nil
    var keepaliveDaemonStdinPipe: Pipe? = nil
    var keepaliveDaemonStdoutPipe: Pipe? = nil
    var isStartingKeepaliveDaemon: Bool = false
    @Published var keepaliveProxyWSConnected: Bool = false

    // 本机仅限 127.0.0.1 的 ComfyUI/SimpAI 自动免密中转代理池（按 endpoint + 角色隔离，互不抢占端口与浏览器 Origin）
    enum LocalProxyServiceRole: String, CaseIterable {
        case comfy = "comfy"
        case simpaiMain = "simpai_main"
        case simpaiComfy = "simpai_comfy"
        case forgeNeo = "forge_neo"
        case filebrowser = "filebrowser"

        var basePreferredPort: Int {
            switch self {
            case .comfy: return 18189
            case .simpaiMain: return 18210
            case .simpaiComfy: return 18230
            case .forgeNeo: return 18250
            case .filebrowser: return 18270
            }
        }
    }

    final class LocalCanvasProxySlot {
        let endpointKey: String
        let role: LocalProxyServiceRole
        var process: Process? = nil
        var stdinPipe: Pipe? = nil
        var stdoutPipe: Pipe? = nil
        var isStarting: Bool = false
        var isClosed: Bool = false
        var isConfigInFlight: Bool = false
        var pendingConfigLocks: [CheckedContinuation<Void, Never>] = []
        var port: Int? = nil
        var preferredPort: Int? = nil
        var lastTargetKey: String = ""
        var startWaiters: [(id: UUID, cont: CheckedContinuation<Int?, Never>)] = []
        var configWaiters: [(id: UUID, cont: CheckedContinuation<Bool, Never>)] = []

        init(endpointKey: String, role: LocalProxyServiceRole) {
            self.endpointKey = endpointKey
            self.role = role
        }
    }

    var localCanvasProxySlots: [String: LocalCanvasProxySlot] = [:]
    var recentlyTerminatedProxyPorts: [Int: Date] = [:]
    var recentlyTerminatedProxyProcsBySlot: [String: Process] = [:]
    var localCanvasProxyGeneration: Int = 0
    @Published var localCanvasProxyPortsByEndpoint: [String: Int] = [:] {
        didSet { syncActiveLocalCanvasProxyPort() }
    }
    @Published var localCanvasProxyPort: Int? = nil
    @Published var simpaiMainProxyPort: Int? = nil
    @Published var simpaiComfyProxyPort: Int? = nil
    @Published var forgeNeoProxyPort: Int? = nil

    @Published var sshForwardActive: Bool = false
    @Published var sshForwardPorts: [String: Int] = [:]
    @Published var sshForwardStatusNote: String = ""
    @Published var isStartingSSHForward: Bool = false
    var sshForwardProcess: Process? = nil
    var sshForwardStdoutPipe: Pipe? = nil
    var sshForwardEndpoint: String = ""
    var sshForwardPortsSpec: String = ""
    var sshForwardAttemptedEndpoint: String = ""
    var sshForwardHardBlockedEndpoint: String = ""
    var sshForwardLastAttemptAt: Date = .distantPast
    var sshForwardCooldownSeconds: TimeInterval = 30.0
    var sshForwardActiveToken = UUID()
    var remoteSimpAIMainPort: Int = 28186
    var remoteSimpAIComfyPort: Int = 8187
    var remoteForgeNeoPort: Int = 27861

    var desiredSimpAISSHForwardPortsSpec: String {
        let mainP = (1...65535).contains(remoteSimpAIMainPort) ? remoteSimpAIMainPort : 28186
        let comfyP = (1...65535).contains(remoteSimpAIComfyPort) ? remoteSimpAIComfyPort : 8187
        let forgeP = (1...65535).contains(remoteForgeNeoPort) ? remoteForgeNeoPort : 27861
        return "simpai_main=8186:\(mainP),simpai_comfy=8187:\(comfyP),forge_neo=7861:\(forgeP)"
    }

    var cardSnapshotsByEndpoint: [String: CardRuntimeSnapshot] = [:]
    var isSwitchingActiveCard: Bool = false
    var wakeCapturedEndpoint: String? = nil
    var wakeCapturedGPUChoice: String? = nil
    var wakeCapturedDisplayName: String? = nil
    var wakeNotifiedAllocatedThisRun: Bool = false
    var wakeIsAttachingExistingThisRun: Bool = false
    var consecutiveIdleZeroTicks: Int = 0
    var idleAutoReleaseInFlight: Bool = false
    var lastIdleSyncAttemptAt: Date = .distantPast
    var lastContextSyncAttemptAt: Date = .distantPast
    var lastLocalInteractionAt: Date = Date()
    var lastRemoteTouchSentAt: Date = .distantPast
    var localEventMonitor: Any? = nil
    var appTerminateObserver: NSObjectProtocol? = nil

    func syncMacOSRuntimeActivityAssertion() {
        let shouldHold = isConnected
            || isWakingColab
            || isDisconnecting
            || isGenerating
            || isDownloadingWeights
            || isLoadingModel
            || comfyStarting
            || isSwitchingComfyProfile
            || remoteComfySwitching
            || comfyDownloadingWeight
            || comfySyncingDrive
            || forgeNeoStarting
            || isTogglingForgeNeo
            || isSyncingSimpAIState
        if shouldHold {
            if runtimeActivityToken == nil {
                runtimeActivityToken = ProcessInfo.processInfo.beginActivity(
                    options: [.userInitiated],
                    reason: "EasyColab active cloud GPU session keepalive & telemetry"
                )
            }
        } else if let token = runtimeActivityToken {
            ProcessInfo.processInfo.endActivity(token)
            runtimeActivityToken = nil
        }
    }

    func recordTelemetrySample(force: Bool = false) {
        let now = Date()
        if !force && now.timeIntervalSince(lastTelemetrySampleDate) < 0.85 {
            return
        }
        lastTelemetrySampleDate = now

        if vramTotalGB > 0 {
            let pct = min(1.0, max(0.0, vramUsedGB / vramTotalGB))
            if vramHistoryPct.isEmpty {
                vramHistoryPct = Array(repeating: pct, count: 14)
            } else {
                vramHistoryPct.append(pct)
                if vramHistoryPct.count > maxTelemetrySamples {
                    vramHistoryPct.removeFirst(vramHistoryPct.count - maxTelemetrySamples)
                }
            }
        }

        if ramTotalGB > 0 {
            let pct = min(1.0, max(0.0, ramUsedGB / ramTotalGB))
            if ramHistoryPct.isEmpty {
                ramHistoryPct = Array(repeating: pct, count: 14)
            } else {
                ramHistoryPct.append(pct)
                if ramHistoryPct.count > maxTelemetrySamples {
                    ramHistoryPct.removeFirst(ramHistoryPct.count - maxTelemetrySamples)
                }
            }
        }

        if diskTotalGB > 0 {
            let pct = min(1.0, max(0.0, diskUsedGB / diskTotalGB))
            if diskHistoryPct.isEmpty {
                diskHistoryPct = Array(repeating: pct, count: 14)
            } else {
                diskHistoryPct.append(pct)
                if diskHistoryPct.count > maxTelemetrySamples {
                    diskHistoryPct.removeFirst(diskHistoryPct.count - maxTelemetrySamples)
                }
            }
        }
    }

    func applyLiveTelemetrySnapshot(_ snap: LiveTelemetrySnapshot) {
        if let g = snap.gpu_name, !g.isEmpty { gpuName = g }
        if let vf = snap.vram_free_gb { vramFreeGB = vf }
        if let vt = snap.vram_total_gb { vramTotalGB = vt }
        if let vu = snap.vram_used_gb { vramUsedGB = vu }
        if let cr = snap.cu_burn_rate_per_hour { cuBurnRatePerHour = cr }
        if let rt = snap.ram_total_gb, rt > 0 { ramTotalGB = rt }
        if let ru = snap.ram_used_gb { ramUsedGB = ru }
        if let rf = snap.ram_free_gb { ramFreeGB = rf }
        if let dt = snap.disk_total_gb, dt > 0 { diskTotalGB = dt }
        if let du = snap.disk_used_gb { diskUsedGB = du }
        if let df = snap.disk_free_gb { diskFreeGB = df }
        if let st = snap.shm_total_gb { shmTotalGB = st }
        if let su = snap.shm_used_gb { shmUsedGB = su }
        if let sf = snap.shm_free_gb { shmFreeGB = sf }
        if let gt = snap.drive_total_gb, gt > 0 { driveTotalGB = gt }
        if let gu = snap.drive_used_gb { driveUsedGB = gu }
        if let gf = snap.drive_free_gb { driveFreeGB = gf }
        recordTelemetrySample()
    }

    func elapsedForMedia(_ url: URL?) -> Double? {
        guard let url else { return nil }
        return mediaElapsedMap[url.lastPathComponent]
    }

    var activeGenerationToken = UUID()

    func stripConsoleProgressBars() {
        if let sepIdx = liveConsoleLines.firstIndex(where: { $0.contains("实时下载/采样进度流") }) {
            liveConsoleLines = Array(liveConsoleLines.prefix(sepIdx))
        }
    }

    func startLiveGenerationTimer() {
        generationTimerTask?.cancel()
        generationStartedAt = Date()
        currentJobElapsed = 0.0
        generationTimerTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 200_000_000)
                guard let self, self.isGenerating, let started = self.generationStartedAt else { break }
                let localElapsed = Date().timeIntervalSince(started)
                if localElapsed > self.currentJobElapsed {
                    self.currentJobElapsed = localElapsed
                }
            }
        }
    }

    func stopLiveGenerationTimer() {
        generationTimerTask?.cancel()
        generationTimerTask = nil
        generationStartedAt = nil
    }

    func clearActiveCardRuntimeFields(
        defaultGPUName: String? = nil,
        initialComfyURL: String = "",
        clearConsoleToLines: [String]? = nil
    ) {
        isConnected = false
        gpuName = defaultGPUName ?? L(Self.defaultGpuNameZh, Self.defaultGpuNameEn)
        currentModelName = L(Self.defaultModelNameZh, Self.defaultModelNameEn)
        modelLoaded = false
        loadedModelId = nil
        loadedModelIds = []
        loadedModelsDetail = []
        isGenerating = false
        isLoadingModel = false
        isDownloadingWeights = false
        isUnloadingModel = false
        isSwitchingComfyProfile = false
        localComfySwitchGeneration += 1
        remoteComfySwitching = false
        remoteSwitchTargetProfile = ""
        clearPendingComfyStart(bumpGeneration: true)
        lastRemoteSwitchSeq = 0
        lastRemoteStatusSeq = 0
        lastRemoteActiveProfile = nil
        lastSyncedRemotePrewarmGroups = nil
        comfyRunning = !initialComfyURL.isEmpty
        comfyStarting = false
        comfyPrewarmState = "idle"
        comfyPrewarmMessage = ""
        isTriggeringComfyPrewarm = false
        isFreeingComfyVRAM = false
        comfySyncingDrive = false
        comfyDownloadingWeight = false
        comfyInstallingPackId = ""
        comfyPublicURL = initialComfyURL
        simpaiComfyURL = ""
        simpaiComfyReady = false
        forgeNeoRunning = false
        forgeNeoStarting = false
        forgeNeoURL = ""
        forgeNeoStatus = ""
        remoteSimpAIMainPort = 28186
        remoteSimpAIComfyPort = 8187
        remoteForgeNeoPort = 27861
        isTogglingForgeNeo = false
        isSyncingSimpAIState = false
        comfyQueueRunning = 0
        comfyQueuePending = 0
        comfyProgress = 0.0
        comfyStatusMessage = L(Self.defaultComfyStatusZh, Self.defaultComfyStatusEn)
        comfyPersistenceLabel = L(Self.defaultComfyPersistZh, Self.defaultComfyPersistEn)
        comfyDrivePersisted = false
        let normalizedProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
        if comfyWorkspaceProfile != normalizedProfile {
            comfyWorkspaceProfile = normalizedProfile
        }
        comfyPersistRoot = Self.defaultComfyPersistRoot(for: normalizedProfile)
        comfyCustomNodesCount = 0
        comfyModelsCount = 0
        comfyWorkflowsCount = 0
        comfyLastSyncTS = 0
        comfyRecentOutputs = []
        comfyPullingOutputRelPath = nil
        comfyPresetPacks = DEFAULT_COMFY_PRESET_PACKS
        drivePersisted = false
        bf16ShardsCount = 0
        progressValue = 0.0
        modelTaskProgress = 0.0
        vramUsedGB = 0.0
        vramFreeGB = 0.0
        vramTotalGB = 0.0
        ramTotalGB = 0.0
        ramUsedGB = 0.0
        ramFreeGB = 0.0
        diskTotalGB = 0.0
        diskUsedGB = 0.0
        diskFreeGB = 0.0
        shmTotalGB = 0.0
        shmUsedGB = 0.0
        shmFreeGB = 0.0
        driveTotalGB = 0.0
        driveUsedGB = 0.0
        driveFreeGB = 0.0
        vramHistoryPct = []
        ramHistoryPct = []
        diskHistoryPct = []
        lastTelemetrySampleDate = .distantPast
        uptimeSeconds = 0
        cuBurnRatePerHour = 0.0
        sessionCUUsed = 0.0
        idleRemainingSeconds = idleTimeoutMinutes > 0 ? idleTimeoutMinutes * 60 : -1
        loadedContextLengthTokens = 0
        remoteContextSynced = false
        remoteIdleSynced = false
        remoteComfyProfileSynced = false
        remoteApiKeySynced = false
        lastIdleSyncAttemptAt = .distantPast
        lastContextSyncAttemptAt = .distantPast
        lastComfyProfileSyncAttemptAt = .distantPast
        modelFiles = activeModelSpec.defaultFiles
        downloadedCount = 0
        totalFileCount = activeModelSpec.defaultFiles.count
        allDownloaded = false
        totalDiskSizeGB = 0.0
        if let lines = clearConsoleToLines {
            liveConsoleLines = lines
        }
    }

    func resetAllRemoteRuntimeFields(stopAllProxies: Bool = true) {
        stopKeepaliveDaemon()
        stopSSHForward()
        if stopAllProxies {
            stopAllLocalCanvasProxies()
        }
        stopLiveGenerationTimer()
        activeGenerationToken = UUID()
        consecutiveIdleZeroTicks = 0
        idleAutoReleaseInFlight = false
        clearActiveCardRuntimeFields()
        syncMacOSRuntimeActivityAssertion()
    }

    func resetStaleRemoteRuntimeState(
        reason: String,
        alwaysShowReason: Bool = false,
        refreshUsage: Bool = true,
        stopAllProxies: Bool = false
    ) {
        let hadActiveState = isConnected
            || !loadedModelsDetail.isEmpty
            || !loadedModelIds.isEmpty
            || modelLoaded
            || isGenerating
            || isLoadingModel
            || isDownloadingWeights
            || comfyRunning
            || comfyStarting
            || isSwitchingComfyProfile
            || remoteComfySwitching
            || comfyDownloadingWeight
            || comfySyncingDrive
            || !comfyInstallingPackId.isEmpty
            || vramTotalGB > 0

        if !stopAllProxies {
            self.stopAllProxies(forEndpoint: proxyEndpointKey(for: nil))
        }
        resetAllRemoteRuntimeFields(stopAllProxies: stopAllProxies)

        if (hadActiveState || alwaysShowReason) && !reason.isEmpty {
            isShowingDisconnectStatusBanner = true
            statusMessage = reason
        }
        if hadActiveState && refreshUsage && cliLoggedIn && !isWakingColab && !isDisconnecting {
            Task { [weak self] in
                await self?.refreshOfficialColabAccountUsage()
            }
        }
    }

    func clearLocalLoadedModelRecord(_ modelId: String) {
        if modelId == "all" {
            loadedModelIds = []
            loadedModelsDetail = []
            loadedModelId = nil
            modelLoaded = false
            loadedContextLengthTokens = 0
        } else {
            loadedModelIds.removeAll { $0 == modelId }
            loadedModelsDetail.removeAll { $0.id == modelId }
            if loadedModelId == modelId {
                loadedModelId = loadedModelIds.first
            }
            modelLoaded = loadedModelIds.contains(selectedModelId)
            if !isQwenLoadedInVRAM {
                loadedContextLengthTokens = 0
            }
        }
    }

    let localSaveDir: URL = {
        let moviesDir = FileManager.default.urls(for: .moviesDirectory, in: .userDomainMask).first!
        let dir = moviesDir.appendingPathComponent("EasyColab", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }()

    let legacySaveDirs: [URL] = {
        let moviesDir = FileManager.default.urls(for: .moviesDirectory, in: .userDomainMask).first!
        return [
            moviesDir.appendingPathComponent("Aevix", isDirectory: true),
            moviesDir.appendingPathComponent("Colab_AI_Studio", isDirectory: true),
            moviesDir.appendingPathComponent("MiniMax_H3_Videos", isDirectory: true)
        ]
    }()

    var allAvailableModels: [OpenModelSpec] {
        OPEN_MODEL_CATALOG + customModels
    }

    var sidebarModels: [OpenModelSpec] {
        OPEN_MODEL_CATALOG.filter { $0.modality == .comfyUI }
    }

    var activeModelSpec: OpenModelSpec {
        allAvailableModels.first(where: { $0.id == selectedModelId }) ?? OPEN_MODEL_CATALOG[0]
    }

    var activeModeItem: TaskModeItem {
        activeModelSpec.modes.first(where: { $0.id == taskModeId }) ?? activeModelSpec.modes[0]
    }

    var isSelectedModelLoadedInVRAM: Bool {
        loadedModelIds.contains(selectedModelId) || (modelLoaded && loadedModelId == selectedModelId)
    }

    var isMiniMaxH3ImageModel: Bool {
        selectedModelId == "minimax_h3_image" || activeModelSpec.repoId.lowercased() == "minimaxai/minimax-h3-image"
    }

    var isComfyStudioSelected: Bool {
        selectedModelId == "comfyui_studio" || selectedModelId == "comfyui" || activeModelSpec.modality == .comfyUI
    }

    var activeImageResolutions: [ResolutionOption] {
        isMiniMaxH3ImageModel ? MINIMAX_H3_IMAGE_RESOLUTIONS : IMAGE_RESOLUTIONS
    }

    var isQwenLoadedInVRAM: Bool {
        loadedModelIds.contains("qwen38_27b")
            || loadedModelIds.contains("qwen38_27b_gguf")
            || (modelLoaded && (loadedModelId == "qwen38_27b" || loadedModelId == "qwen38_27b_gguf"))
            || customModels.contains(where: { $0.modality == .llmVLM && loadedModelIds.contains($0.id) })
    }

    let customModelsDefaultsKey = "easycolab.macos.custom_models.v1"
    let managedCardsDefaultsKey = "easycolab.macos.managed_cards.v1"
    let gpuPreferencesDefaultsKey = "easycolab.macos.gpu_preferences.v1"

    var orderedGPUPreferenceRows: [(pref: GPUPreferenceItem, spec: ColabGPUSpec)] {
        gpuPreferences.compactMap { pref in
            guard let spec = ColabGPUSpec.spec(for: pref.id) else { return nil }
            return (pref: pref, spec: spec)
        }
    }

    var enabledGPUSpecs: [ColabGPUSpec] {
        orderedGPUPreferenceRows.compactMap { row in
            row.pref.enabled ? row.spec : nil
        }
    }

    var autoGPUQueueSummary: String {
        enabledGPUSpecs.map(\.compactShortName).joined(separator: " → ")
    }

    func persistGPUPreferences() {
        let normalized = ColabGPUSpec.normalizedGPUPreferences(gpuPreferences)
        if gpuPreferences != normalized {
            gpuPreferences = normalized
        }
        if let data = try? JSONEncoder().encode(normalized) {
            UserDefaults.standard.set(data, forKey: gpuPreferencesDefaultsKey)
        }
        ensureWakeGPUChoiceIsEnabled()
    }

    func ensureWakeGPUChoiceIsEnabled() {
        let enabledIds = enabledGPUSpecs.map(\.id)
        let current = ColabGPUSpec.normalizeChoice(wakeGPUChoice)
        if !enabledIds.contains(current), let first = enabledIds.first {
            wakeGPUChoice = first
        } else if wakeGPUChoice != current {
            wakeGPUChoice = current
        }
    }

    func moveGPUPreference(id: String, direction: Int) {
        guard direction == -1 || direction == 1 else { return }
        var list = ColabGPUSpec.normalizedGPUPreferences(gpuPreferences)
        guard let idx = list.firstIndex(where: { $0.id == id }) else { return }
        let target = idx + direction
        guard target >= 0 && target < list.count else { return }
        list.swapAt(idx, target)
        gpuPreferences = list
        persistGPUPreferences()
    }

    func setGPUPreferenceEnabled(id: String, enabled: Bool) {
        var list = ColabGPUSpec.normalizedGPUPreferences(gpuPreferences)
        guard let idx = list.firstIndex(where: { $0.id == id }) else { return }
        if !enabled {
            let enabledCount = list.filter(\.enabled).count
            if enabledCount <= 1 && list[idx].enabled {
                return
            }
        }
        list[idx].enabled = enabled
        gpuPreferences = list
        persistGPUPreferences()
    }

    func resetGPUPreferences() {
        gpuPreferences = ColabGPUSpec.defaultGPUPreferences()
        persistGPUPreferences()
        if let first = enabledGPUSpecs.first {
            wakeGPUChoice = first.id
        }
    }

    init(skipAutoServices: Bool = false) {
        let normalizedProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
        if comfyWorkspaceProfile != normalizedProfile {
            comfyWorkspaceProfile = normalizedProfile
        }
        comfyPersistRoot = Self.defaultComfyPersistRoot(for: normalizedProfile)
        if skipAutoServices {
            return
        }
        refreshLocalHFTokenDetection()
        loadPersistedCustomModels()
        loadPersistedManagedCards()
        ensureWakeGPUChoiceIsEnabled()
        refreshLocalMedia()
        startBackgroundTelemetryLoop()
        localEventMonitor = NSEvent.addLocalMonitorForEvents(
            matching: [.keyDown, .leftMouseDown, .rightMouseDown, .scrollWheel]
        ) { [weak self] event in
            self?.lastLocalInteractionAt = Date()
            return event
        }
        appTerminateObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.willTerminateNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.stopActiveWakeProcess()
                self?.stopKeepaliveDaemon()
                self?.stopSSHForward()
                self?.stopAllLocalCanvasProxies()
            }
        }
        languageObserver = NotificationCenter.default.addObserver(
            forName: .easyColabLanguageDidChange,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.syncLocalizedDynamicTexts()
                self.objectWillChange.send()
            }
        }
        Task {
            await refreshOfficialColabAccountUsage()
        }
    }

    deinit {
        if let localEventMonitor {
            NSEvent.removeMonitor(localEventMonitor)
        }
        if let appTerminateObserver {
            NotificationCenter.default.removeObserver(appTerminateObserver)
        }
        if let languageObserver {
            NotificationCenter.default.removeObserver(languageObserver)
        }
    }

    func switchSelectedModel(_ spec: OpenModelSpec) {
        guard selectedModelId != spec.id else { return }
        selectedModelId = spec.id
        taskModeId = spec.modes[0].id
        inferenceSteps = spec.defaultSteps
        selectedPrecision = "bf16"
        modelFiles = spec.defaultFiles
        downloadedCount = 0
        totalFileCount = spec.defaultFiles.count
        allDownloaded = false
        totalDiskSizeGB = 0.0
        modelLoaded = loadedModelIds.contains(spec.id) || (loadedModelId == spec.id)
        if spec.modality == .image {
            let targetResList = (spec.id == "minimax_h3_image" || spec.repoId.lowercased() == "minimaxai/minimax-h3-image")
                ? MINIMAX_H3_IMAGE_RESOLUTIONS
                : IMAGE_RESOLUTIONS
            if !targetResList.contains(selectedImageResolution), let firstRes = targetResList.first {
                selectedImageResolution = firstRes
            }
        }

        // 自动填入匹配该模态的首条示例提示词（若当前框还是另一模态的默认模板）
        if let sample = PRESET_TEMPLATES.first(where: {
            $0.category == spec.modality || (spec.modality == .video && $0.category == .videoAudio)
        }) {
            visualPrompt = sample.visual
            soundscapePrompt = sample.soundscape
            musicPrompt = sample.music
        }

        if spec.modality == .comfyUI {
            if isConnected {
                statusMessage = comfyRunning && !comfyPublicURL.isEmpty
                    ? L("ComfyUI 云端节点工作台正在运行，可一键在浏览器打开全屏画布。", "ComfyUI Cloud Node Studio is running. Open the fullscreen canvas in your browser.")
                    : L("已切换至 ComfyUI 节点工作台，点击「一键拉起云端 ComfyUI」即可挂载 Google Drive 软链并开通画布。", "Switched to ComfyUI Node Studio. Click 'Deploy & Open Cloud ComfyUI' to mount Google Drive symlinks and launch the canvas.")
            } else {
                statusMessage = L("已切换至 ComfyUI 节点工作台，唤醒并连接 G4 实例后即可一键部署并持久化到 Google Drive。", "Switched to ComfyUI Node Studio. Wake & connect a G4 instance to deploy and persist to Google Drive.")
            }
            return
        }

        if isConnected {
            Task {
                await notifyRemoteSelectModel(spec.id)
            }
        } else {
            statusMessage = L(
                "已切换至 \(spec.name) (\(spec.repoId))，连接 Colab 后即可一键下载并加载至显存。",
                "Switched to \(spec.name) (\(spec.repoId)). Connect to Colab to download & load into VRAM."
            )
        }
    }

    func notifyRemoteSelectModel(_ modelId: String) async {
        let base = normalizedBaseURL
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/select_model") else { return }
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: ["model_id": modelId],
                timeout: 20
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if isSelectedModelLoadedInVRAM {
                statusMessage = L(
                    "\(activeModelSpec.name) 已驻留 GPU 显存，可直接开始推理！",
                    "\(activeModelSpec.name) is resident in GPU VRAM and ready for inference!"
                )
            } else if allDownloaded {
                statusMessage = L(
                    "\(activeModelSpec.name) 权重已在磁盘就绪，请点击左侧「加载到显存」。",
                    "\(activeModelSpec.name) weights are ready on disk. Click 'Load to VRAM' on the left."
                )
            } else {
                statusMessage = L(
                    "已切换至 \(activeModelSpec.name) | 权重进度 \(downloadedCount)/\(totalFileCount)，请先点击「下载权重」。",
                    "Switched to \(activeModelSpec.name) | Weights \(downloadedCount)/\(totalFileCount). Click 'Download Weights' first."
                )
            }
        } catch {
            statusMessage = L(
                "切换远端模型状态失败: \(error.localizedDescription)",
                "Failed to sync selected model with Colab: \(error.localizedDescription)"
            )
        }
    }

    enum AdminAPIError: LocalizedError {
        case missingServerURL
        case insecureOrInvalidURL(String)
        case missingPassword
        case unauthorized(Int)
        case httpStatus(Int, String)

        var errorDescription: String? {
            switch self {
            case .missingServerURL:
                return L("请先填入 Colab 服务端地址", "Please enter a Colab Server URL first")
            case .insecureOrInvalidURL:
                return L(
                    "服务端地址格式无效或未使用 HTTPS 安全连接（需以 https:// 开头）",
                    "Invalid Server URL or non-HTTPS scheme (must start with https://)"
                )
            case .missingPassword:
                return L(
                    "请先在左侧填入「管理密码」后再连接或操作",
                    "Please enter the Management Password on the left before connecting"
                )
            case .unauthorized(let code):
                return L(
                    "管理密码错误或鉴权未通过 (HTTP \(code))，请核对左侧「管理密码」",
                    "Invalid management password or unauthorized (HTTP \(code)). Check Management Password on the left."
                )
            case .httpStatus(let code, let detail):
                if !detail.isEmpty {
                    return L("服务端返回错误 (HTTP \(code)): \(detail)", "Server error (HTTP \(code)): \(detail)")
                }
                return L("服务端返回异常状态 (HTTP \(code))", "Server returned unexpected HTTP status (\(code))")
            }
        }
    }

    static func extractServerErrorDetail(from data: Data) -> String {
        guard !data.isEmpty else { return "" }
        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            for key in ["action_message", "detail", "message", "error"] {
                if let s = obj[key] as? String {
                    let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmed.isEmpty { return trimmed }
                }
            }
        }
        return ""
    }

    var adminSession = URLSession(configuration: .ephemeral, delegate: SameOriginAdminRedirect(), delegateQueue: nil)

    func adminRequest(_ url: URL) throws -> URLRequest {
        let base = normalizedBaseURL
        guard !base.isEmpty, let origin = URL(string: base) else {
            throw AdminAPIError.missingServerURL
        }
        guard SameOriginAdminRedirect.permits(url, from: origin) else {
            throw AdminAPIError.insecureOrInvalidURL(url.absoluteString)
        }
        guard !adminPassword.isEmpty else {
            throw AdminAPIError.missingPassword
        }
        var request = URLRequest(url: url)
        let encoded = Data("easycolab:\(adminPassword)".utf8).base64EncodedString()
        request.setValue("Basic " + encoded, forHTTPHeaderField: "Authorization")
        return request
    }

    func performAdminData(
        url: URL,
        method: String = "POST",
        jsonBody: Any? = nil,
        timeout: TimeInterval = 30
    ) async throws -> Data {
        var req = try adminRequest(url)
        req.httpMethod = method
        req.timeoutInterval = timeout
        if let jsonBody {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: jsonBody)
        }
        let (data, resp) = try await adminSession.data(for: req)
        let statusCode = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if statusCode == 401 || statusCode == 403 {
            throw AdminAPIError.unauthorized(statusCode)
        }
        guard (200..<300).contains(statusCode) else {
            let detail = Self.extractServerErrorDetail(from: data)
            throw AdminAPIError.httpStatus(statusCode, detail)
        }
        return data
    }

    func performAdminJSON<T: Decodable>(
        _ type: T.Type = T.self,
        url: URL,
        method: String = "POST",
        jsonBody: Any? = nil,
        timeout: TimeInterval = 30
    ) async throws -> T {
        let data = try await performAdminData(url: url, method: method, jsonBody: jsonBody, timeout: timeout)
        return try JSONDecoder().decode(T.self, from: data)
    }

    var normalizedBaseURL: String {
        Self.normalizeServerURL(colabServerURL)
    }

    var formattedUptime: String {
        let h = uptimeSeconds / 3600
        let m = (uptimeSeconds % 3600) / 60
        let s = uptimeSeconds % 60
        return String(format: "%02d:%02d:%02d", h, m, s)
    }

    var formattedIdleRemaining: String {
        if idleTimeoutMinutes <= 0 || idleRemainingSeconds < 0 {
            return L("已关闭自动休眠", "Auto-sleep disabled")
        }
        let m = idleRemainingSeconds / 60
        let s = idleRemainingSeconds % 60
        return L(
            "\(m)分\(String(format: "%02d", s))秒后自动释放实例",
            "Auto-release in \(m)m \(String(format: "%02d", s))s"
        )
    }

    var displayRemainingCU: Double? {
        guard cliLoggedIn, let official = officialCUBalance else { return nil }
        return max(0.0, official)
    }

    var displayRemainingCUText: String {
        guard let bal = displayRemainingCU else { return "-- CU" }
        return "\(fmt(bal)) CU"
    }

    var displayBurnRate: Double {
        if let rate = officialBurnRate, rate > 0 || !isConnected { return rate }
        return cuBurnRatePerHour
    }


    func checkColabStatus(silent: Bool = false) async {
        let base = normalizedBaseURL
        if silent, let existing = inFlightSilentStatusTask, inFlightSilentStatusBase == base {
            await existing.value
            return
        }
        if silent {
            let token = UUID()
            let task = Task { @MainActor [weak self] in
                guard let self else { return }
                await self.performCheckColabStatus(silent: true)
            }
            inFlightSilentStatusTask = task
            inFlightSilentStatusBase = base
            inFlightSilentStatusToken = token
            await task.value
            if inFlightSilentStatusToken == token {
                inFlightSilentStatusTask = nil
                inFlightSilentStatusBase = ""
                inFlightSilentStatusToken = nil
            }
            return
        }
        await performCheckColabStatus(silent: false)
    }

    private func performCheckColabStatus(silent: Bool) async {
        let base = normalizedBaseURL
        let requestBase = base
        let now = Date()
        let shouldTouchActivity = !silent || (
            now.timeIntervalSince(lastLocalInteractionAt) < 30.0
            && now.timeIntervalSince(lastRemoteTouchSentAt) >= 20.0
        )
        let touchSuffix = shouldTouchActivity ? "&touch=1" : ""
        guard !base.isEmpty,
              let url = URL(string: "\(base)/minimax_api/status?model_id=\(selectedModelId)\(touchSuffix)") else {
            if !silent {
                statusMessage = L(
                    "请先填入服务地址，或点击左侧「唤醒实例并部署」。",
                    "Please enter a Server URL, or click 'Wake & Deploy' on the left."
                )
            }
            isConnected = false
            return
        }
        if shouldTouchActivity {
            lastRemoteTouchSentAt = now
        }

        if !silent {
            isShowingDisconnectStatusBanner = false
            statusMessage = L(
                "正在同步 Colab GPU 显存与 \(activeModelSpec.name) 权重状态...",
                "Syncing Colab GPU VRAM & \(activeModelSpec.name) weight status..."
            )
        }
        let busy = isBusyRemoteTransition
        let failureLimit = busy ? 8 : 5
        do {
            var req = try adminRequest(url)
            req.timeoutInterval = busy ? 28 : (silent ? 20 : 22)
            let (data, resp) = try await adminSession.data(for: req)
            guard requestBase == normalizedBaseURL else { return }
            let statusCode = (resp as? HTTPURLResponse)?.statusCode ?? 0

            if statusCode == 401 || statusCode == 403 {
                consecutiveStatusFailures += 1
                if !silent || consecutiveStatusFailures >= 3 {
                    consecutiveStatusFailures = 0
                    resetStaleRemoteRuntimeState(
                        reason: AdminAPIError.unauthorized(statusCode).localizedDescription,
                        alwaysShowReason: !silent,
                        refreshUsage: !silent
                    )
                }
                return
            }

            if statusCode == 404 {
                // 生成视频或切区/拉起高负载期间单次 404 可能为 Gradio FRP 隧道瞬断，需连续多次确认才判定进程已停止
                consecutiveStatusFailures += (busy ? 1 : 2)
                if !silent || consecutiveStatusFailures >= 6 {
                    consecutiveStatusFailures = 0
                    resetStaleRemoteRuntimeState(
                        reason: L(
                            "云端 Colab 推理服务已停止（可能因显存溢出或实例释放），已自动重置本地显存状态；请点击左侧「唤醒实例并部署」重新启动。",
                            "Cloud Colab server has stopped (OOM or runtime released). Local VRAM state reset; click 'Wake & Deploy' on the left to restart."
                        ),
                        alwaysShowReason: !silent
                    )
                }
                return
            }

            guard statusCode == 200 else {
                consecutiveStatusFailures += 1
                let detail = Self.extractServerErrorDetail(from: data)
                if !silent || consecutiveStatusFailures >= failureLimit {
                    consecutiveStatusFailures = 0
                    let reason = detail.isEmpty
                        ? L(
                            "无法连接至 Colab 服务端 (HTTP \(statusCode))，实例可能已关闭或网络中断。",
                            "Unable to reach Colab server (HTTP \(statusCode)). Runtime may be stopped or network disconnected."
                        )
                        : L(
                            "Colab 服务端返回错误 (HTTP \(statusCode)): \(detail)",
                            "Colab server returned error (HTTP \(statusCode)): \(detail)"
                        )
                    resetStaleRemoteRuntimeState(
                        reason: reason,
                        alwaysShowReason: !silent
                    )
                }
                return
            }

            consecutiveStatusFailures = 0
            let wasConnected = isConnected
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            guard requestBase == normalizedBaseURL else { return }
            applyStatusResponse(decoded)

            if !silent || !wasConnected || isShowingDisconnectStatusBanner || Self.isDisconnectOrErrorBanner(statusMessage) {
                isShowingDisconnectStatusBanner = false
                statusMessage = connectedStatusSummaryMessage()
            }
        } catch {
            guard requestBase == normalizedBaseURL else { return }
            consecutiveStatusFailures += 1
            let busyAtCatch = isBusyRemoteTransition
            let catchFailureLimit = busyAtCatch ? 8 : 5
            if !silent {
                consecutiveStatusFailures = 0
                resetStaleRemoteRuntimeState(
                    reason: L(
                        "连接失败: \(error.localizedDescription)",
                        "Connection failed: \(error.localizedDescription)"
                    ),
                    alwaysShowReason: true,
                    refreshUsage: false
                )
            } else if consecutiveStatusFailures >= catchFailureLimit && isConnected {
                consecutiveStatusFailures = 0
                resetStaleRemoteRuntimeState(
                    reason: L(
                        "与 Colab 服务端连接中断，已重置本地常驻状态；可点击「连接」重试或「唤醒实例并部署」。",
                        "Disconnected from Colab server; local VRAM state reset. Click 'Connect' to retry or 'Wake & Deploy'."
                    )
                )
            }
        }
    }

    func updateIdleTimeoutConfig(_ minutes: Int, silent: Bool = false) async {
        idleTimeoutMinutes = minutes
        consecutiveIdleZeroTicks = 0
        idleAutoReleaseInFlight = false
        remoteIdleSynced = false
        lastIdleSyncAttemptAt = Date()
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/config_idle") else { return }
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: ["idle_timeout_minutes": minutes],
                timeout: 15
            )
            guard base == normalizedBaseURL else { return }
            if decoded.idle_timeout_minutes == minutes {
                remoteIdleSynced = true
            }
            applyStatusResponse(decoded)
        } catch {
            guard base == normalizedBaseURL else { return }
            if !silent {
                statusMessage = L(
                    "同步闲置自动休眠设置失败: \(error.localizedDescription)",
                    "Failed to sync idle auto-sleep setting: \(error.localizedDescription)"
                )
            } else {
                liveConsoleLines.append("[Colab] \(error.localizedDescription)")
            }
        }
    }

    func startRemoteDownloadWeights() async {
        guard !isDownloadingWeights, !isLoadingModel else { return }
        let base = normalizedBaseURL
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/download_model") else {
            statusMessage = L("请先连接有效的 Colab 服务端地址。", "Please connect to a valid Colab Server URL first.")
            return
        }

        let targetModel = selectedModelId
        isDownloadingWeights = true
        modelTaskProgress = 0.05
        statusMessage = L(
            "已通知 Colab 启动 8 线程并发下载 \(activeModelSpec.name)...",
            "Started 8-thread parallel weight download on Colab for \(activeModelSpec.name)..."
        )

        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: [
                    "model_id": targetModel,
                    "hf_token": hfToken,
                    "repo_id": activeModelSpec.isCustom ? activeModelSpec.repoId : "",
                    "include_pattern": activeModelSpec.isCustom ? activeModelSpec.includePattern : "",
                    "custom_name": activeModelSpec.isCustom ? activeModelSpec.nameZh : ""
                ],
                timeout: 30
            )
            guard base == normalizedBaseURL else { return }
            if decoded.action_ok == false {
                isDownloadingWeights = false
                modelTaskProgress = 0.0
                statusMessage = decoded.action_message ?? L("下载权重请求被拒绝", "Weight download request failed")
                return
            }
            let sawInitialDownloading = decoded.is_downloading ?? false
            applyStatusResponse(decoded)
            if !sawInitialDownloading {
                isDownloadingWeights = true
            }

            var pollIdx = 0
            var consecutivePollErrors = 0
            while isDownloadingWeights && base == normalizedBaseURL {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                guard isConnected, base == normalizedBaseURL else {
                    if base == normalizedBaseURL {
                        isDownloadingWeights = false
                    }
                    break
                }
                pollIdx += 1
                guard let statusURL = URL(string: "\(base)/minimax_api/status?model_id=\(targetModel)") else {
                    isDownloadingWeights = false
                    break
                }
                do {
                    let sDecoded: ColabStatusResponse = try await performAdminJSON(
                        url: statusURL,
                        method: "GET",
                        timeout: 22
                    )
                    guard base == normalizedBaseURL else { break }
                    consecutivePollErrors = 0
                    let remoteActive = sDecoded.is_downloading ?? false
                    applyStatusResponse(sDecoded)
                    if let msg = sDecoded.task_message, !msg.isEmpty { statusMessage = msg }
                    if !remoteActive && (sawInitialDownloading || pollIdx >= 2) {
                        isDownloadingWeights = false
                        break
                    }
                    if remoteActive {
                        isDownloadingWeights = true
                    }
                } catch let adminErr as AdminAPIError {
                    if case .unauthorized = adminErr {
                        isDownloadingWeights = false
                        statusMessage = adminErr.localizedDescription
                        break
                    }
                    consecutivePollErrors += 1
                    if consecutivePollErrors >= 5 {
                        isDownloadingWeights = false
                        statusMessage = L(
                            "轮询下载进度失败: \(adminErr.localizedDescription)",
                            "Failed to poll weight download status: \(adminErr.localizedDescription)"
                        )
                        break
                    }
                } catch {
                    consecutivePollErrors += 1
                    if consecutivePollErrors >= 5 {
                        isDownloadingWeights = false
                        statusMessage = L(
                            "轮询下载进度失败: \(error.localizedDescription)",
                            "Failed to poll weight download status: \(error.localizedDescription)"
                        )
                        break
                    }
                }
            }
        } catch {
            isDownloadingWeights = false
            statusMessage = L(
                "下载权重请求失败: \(error.localizedDescription)",
                "Weight download request failed: \(error.localizedDescription)"
            )
        }
    }

    func loadRemoteModelToVRAM() async {
        guard !isLoadingModel, !isDownloadingWeights else { return }
        let base = normalizedBaseURL
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/load_model") else {
            statusMessage = L("请先填入有效的 Colab 服务端地址。", "Please enter a valid Colab Server URL first.")
            return
        }

        if !allDownloaded {
            statusMessage = L(
                "\(activeModelSpec.name) 权重尚未下载完整 (\(downloadedCount)/\(totalFileCount))，请先点击「下载权重」。",
                "\(activeModelSpec.name) weights are incomplete (\(downloadedCount)/\(totalFileCount)). Click 'Download Weights' first."
            )
            return
        }

        let targetModel = selectedModelId
        isLoadingModel = true
        modelTaskProgress = 0.15
        if activeModelSpec.modality == .llmVLM {
            statusMessage = L(
                "正在将 \(activeModelSpec.name) 装载进 Colab GPU 显存 (上下文 \(contextLengthK)K)...",
                "Loading \(activeModelSpec.name) into Colab GPU VRAM (Context \(contextLengthK)K)..."
            )
        } else {
            statusMessage = L(
                "正在将 \(activeModelSpec.name) 装载进 Colab GPU 显存...",
                "Loading \(activeModelSpec.name) into Colab GPU VRAM..."
            )
        }

        do {
            let body: [String: Any] = [
                "model_id": targetModel,
                "precision_mode": "bf16",
                "offload_mode": selectedOffload,
                "context_length": contextLengthTokens,
                "hf_token": hfToken,
                "repo_id": activeModelSpec.isCustom ? activeModelSpec.repoId : "",
                "include_pattern": activeModelSpec.isCustom ? activeModelSpec.includePattern : "",
                "custom_name": activeModelSpec.isCustom ? activeModelSpec.nameZh : ""
            ]
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: body,
                timeout: 30
            )
            guard base == normalizedBaseURL else { return }
            if decoded.action_ok == false {
                isLoadingModel = false
                modelTaskProgress = 0.0
                statusMessage = decoded.action_message ?? L("加载模型请求被拒绝", "Load model request rejected")
                return
            }
            let sawInitialLoading = decoded.is_loading_vram ?? false
            applyStatusResponse(decoded)
            if !sawInitialLoading {
                isLoadingModel = true
            }

            var pollIdx = 0
            var consecutivePollErrors = 0
            while isLoadingModel && base == normalizedBaseURL {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                guard isConnected, base == normalizedBaseURL else {
                    if base == normalizedBaseURL {
                        isLoadingModel = false
                    }
                    break
                }
                pollIdx += 1
                guard let statusURL = URL(string: "\(base)/minimax_api/status?model_id=\(targetModel)") else {
                    isLoadingModel = false
                    break
                }
                do {
                    let sDecoded: ColabStatusResponse = try await performAdminJSON(
                        url: statusURL,
                        method: "GET",
                        timeout: 22
                    )
                    guard base == normalizedBaseURL else { break }
                    consecutivePollErrors = 0
                    let remoteLoading = sDecoded.is_loading_vram ?? false
                    applyStatusResponse(sDecoded)
                    if let msg = sDecoded.task_message, !msg.isEmpty { statusMessage = msg }
                    if !remoteLoading && (sawInitialLoading || pollIdx >= 2) {
                        isLoadingModel = false
                        break
                    }
                    if remoteLoading {
                        isLoadingModel = true
                    }
                } catch let adminErr as AdminAPIError {
                    if case .unauthorized = adminErr {
                        isLoadingModel = false
                        statusMessage = adminErr.localizedDescription
                        break
                    }
                    consecutivePollErrors += 1
                    if consecutivePollErrors >= 5 {
                        isLoadingModel = false
                        statusMessage = L(
                            "轮询模型装载状态失败: \(adminErr.localizedDescription)",
                            "Failed to poll model loading status: \(adminErr.localizedDescription)"
                        )
                        break
                    }
                } catch {
                    consecutivePollErrors += 1
                    if consecutivePollErrors >= 5 {
                        isLoadingModel = false
                        statusMessage = L(
                            "轮询模型装载状态失败: \(error.localizedDescription)",
                            "Failed to poll model loading status: \(error.localizedDescription)"
                        )
                        break
                    }
                }
            }
        } catch {
            isLoadingModel = false
            statusMessage = L(
                "加载模型请求失败: \(error.localizedDescription)",
                "Load model request failed: \(error.localizedDescription)"
            )
        }
    }

    func unloadRemoteModelFromVRAM(modelId: String) async {
        let targetLabel = modelId == "all"
            ? L("全部常驻模型", "all resident models")
            : (allAvailableModels.first(where: { $0.id == modelId })?.name ?? modelId)

        if modelId == "all" || modelId == selectedModelId {
            isGenerating = false
            progressValue = 0.0
        }

        let base = normalizedBaseURL
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/unload_model") else {
            clearLocalLoadedModelRecord(modelId)
            statusMessage = L(
                "已清理本地 \(targetLabel) 常驻记录。",
                "Cleared local VRAM residency record for \(targetLabel)."
            )
            return
        }

        isUnloadingModel = true
        defer { isUnloadingModel = false }
        statusMessage = L(
            "正在中断关联任务并从 GPU 显存卸载 \(targetLabel)...",
            "Interrupting related tasks and unloading \(targetLabel) from GPU VRAM..."
        )

        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: ["model_id": modelId],
                timeout: 20
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if let msg = decoded.task_message, !msg.isEmpty {
                statusMessage = msg
            } else {
                statusMessage = L(
                    "已从显存卸载 \(targetLabel)，当前可用显存 \(String(format: "%.1f", vramFreeGB)) GB。",
                    "Unloaded \(targetLabel) from VRAM. Free VRAM: \(String(format: "%.1f", vramFreeGB)) GB."
                )
            }
        } catch let adminErr as AdminAPIError {
            if case .httpStatus(let code, _) = adminErr, code == 404 {
                resetStaleRemoteRuntimeState(
                    reason: L(
                        "远端 Colab 服务已停止，已清理本地 \(targetLabel) 显存记录。",
                        "Remote Colab server stopped; cleared local VRAM record for \(targetLabel)."
                    ),
                    alwaysShowReason: true
                )
            } else {
                statusMessage = L(
                    "卸载 \(targetLabel) 失败: \(adminErr.localizedDescription)",
                    "Failed to unload \(targetLabel): \(adminErr.localizedDescription)"
                )
            }
        } catch {
            clearLocalLoadedModelRecord(modelId)
            if !isConnected {
                resetStaleRemoteRuntimeState(
                    reason: L(
                        "远端实例未连接，已移除本地 \(targetLabel) 常驻记录。",
                        "Remote instance disconnected; removed local VRAM record for \(targetLabel)."
                    ),
                    alwaysShowReason: true
                )
            } else {
                statusMessage = L(
                    "远端响应超时，已先移除本地 \(targetLabel) 常驻状态 (\(error.localizedDescription))。",
                    "Remote timed out; cleared local VRAM record for \(targetLabel) (\(error.localizedDescription))."
                )
            }
        }
    }

    func cancelCurrentGeneration() async {
        activeGenerationToken = UUID()
        stopLiveGenerationTimer()
        isGenerating = false
        progressValue = 0.0
        currentJobElapsed = 0.0
        stripConsoleProgressBars()
        statusMessage = L(
            "已发送停止指令，正在中断云端 GPU 推理任务...",
            "Stop signal sent. Aborting cloud GPU inference..."
        )

        let base = normalizedBaseURL
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/cancel") else { return }
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                timeout: 12
            )
            applyStatusResponse(decoded)
            stripConsoleProgressBars()
            statusMessage = L(
                "已停止当前推理任务，GPU 已恢复就绪。",
                "Stopped current inference task. GPU is ready."
            )
        } catch {
            statusMessage = L(
                "本地已停止；远端确认异常: \(error.localizedDescription)",
                "Stopped locally; remote abort error: \(error.localizedDescription)"
            )
        }
    }

    func startGeneration() async {
        let promptTrimmed = visualPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !promptTrimmed.isEmpty else {
            statusMessage = activeModelSpec.modality == .llmVLM
                ? L("请输入对话问题或视觉指令！", "Please enter a question or vision prompt!")
                : L("请输入画面描述提示词！", "Please enter a visual scene prompt!")
            return
        }

        if taskModeId == "fl2va" && firstFrameImage == nil && lastFrameImage == nil {
            statusMessage = L(
                "在「首尾帧生视频」模式下，请至少提供一张首帧或尾帧图片。",
                "In First/Last Frame mode, please provide at least a start frame or end frame image."
            )
            return
        }
        if taskModeId == "i2v" && firstFrameImage == nil {
            statusMessage = L(
                "在「首帧图生视频」模式下，请提供一张首帧图片。",
                "In Image-to-Video mode, please provide a start frame image."
            )
            return
        }
        if taskModeId == "i2i_edit" && firstFrameImage == nil && lastFrameImage == nil {
            statusMessage = L(
                "在「图像编辑/重绘」模式下，请至少拖入一张参考原图。",
                "In Image Edit / Restyle mode, please drop at least one reference image."
            )
            return
        }

        await checkColabStatus(silent: true)
        guard isConnected else {
            statusMessage = L(
                "尚未连接 Colab 服务端，请先唤醒或连接现有实例。",
                "Not connected to Colab server. Please wake & deploy or connect to an active runtime first."
            )
            return
        }
        guard isSelectedModelLoadedInVRAM else {
            if !allDownloaded {
                statusMessage = L(
                    "请先在左侧点击「下载权重」，再点击「加载到显存」装载 \(activeModelSpec.name)。",
                    "Click 'Download Weights' first, then 'Load to VRAM' to load \(activeModelSpec.name)."
                )
            } else {
                statusMessage = L(
                    "\(activeModelSpec.name) 尚未装载至显存，请先点击左侧「加载到显存」。",
                    "\(activeModelSpec.name) is not in VRAM yet. Click 'Load to VRAM' on the left first."
                )
            }
            return
        }

        let base = normalizedBaseURL
        guard let submitURL = URL(string: "\(base)/minimax_api/generate") else { return }

        let myToken = UUID()
        activeGenerationToken = myToken
        isGenerating = true
        progressValue = 0.0
        currentJobElapsed = 0.0
        stripConsoleProgressBars()
        startLiveGenerationTimer()
        statusMessage = L(
            "正在向 Colab 提交 \(activeModelSpec.name) 推理任务 (0%)...",
            "Submitting \(activeModelSpec.name) inference job to Colab (0%)..."
        )

        let resOpt = activeModelSpec.modality == .image ? selectedImageResolution : selectedVideoResolution

        var chatPayload: [[String: String]] = []
        var assistantRowIndex: Int? = nil
        if activeModelSpec.modality == .llmVLM {
            let userTurn = ChatTurnItem(
                role: "user",
                content: promptTrimmed,
                hasImage: (taskModeId == "vlm" && (firstFrameImage != nil || lastFrameImage != nil))
            )
            chatHistory.append(userTurn)
            chatPayload = chatHistory.map { ["role": $0.role, "content": $0.content] }
            let placeholderAssistant = ChatTurnItem(role: "assistant", content: "", thinking: "")
            chatHistory.append(placeholderAssistant)
            assistantRowIndex = chatHistory.count - 1
        }

        do {
            var payload: [String: Any] = [
                "model_id": selectedModelId,
                "task_mode": taskModeId,
                "visual_prompt": promptTrimmed,
                "negative_prompt": negativePrompt,
                "soundscape_prompt": soundscapePrompt,
                "music_prompt": musicPrompt,
                "width": resOpt.width,
                "height": resOpt.height,
                "num_frames": Int(numFrames),
                "num_inference_steps": Int(inferenceSteps),
                "fps": Int(fps),
                "seed": seed,
                "randomize_seed": randomizeSeed,
                "batch_count": activeModelSpec.modality == .llmVLM ? 1 : batchCount,
                "denoising_strength": denoisingStrength,
                "enable_thinking": enableThinking,
                "max_new_tokens": Int(maxNewTokens),
                "context_length": contextLengthTokens,
                "temperature": temperature,
                "top_p": topP,
                "top_k": 20,
                "min_p": 0.0,
                "presence_penalty": presencePenalty,
                "repeat_penalty": 1.0,
                "reasoning_effort": reasoningEffort
            ]
            if !chatPayload.isEmpty {
                payload["chat_messages"] = chatPayload
            }

            let needsImage = ["fl2va", "i2v", "i2i_edit", "vlm"].contains(taskModeId)
            if needsImage {
                if let firstImg = firstFrameImage, let b64 = encodeImageToBase64(firstImg) {
                    payload["first_frame_base64"] = b64
                }
                if let lastImg = lastFrameImage, let b64 = encodeImageToBase64(lastImg) {
                    payload["last_frame_base64"] = b64
                }
            }

            let job: ColabJobResponse = try await performAdminJSON(
                url: submitURL,
                method: "POST",
                jsonBody: payload,
                timeout: 30
            )
            guard activeGenerationToken == myToken else { return }

            if job.status == "failed" {
                stopLiveGenerationTimer()
                isGenerating = false
                progressValue = 0.0
                statusMessage = job.message
                if let idx = assistantRowIndex, idx < chatHistory.count {
                    chatHistory[idx].content = L(
                        "推理失败：\(job.message)",
                        "Inference failed: \(localizeServerText(job.message))"
                    )
                }
                return
            }

            await pollColabJob(baseURL: base, jobId: job.job_id, assistantRowIndex: assistantRowIndex, token: myToken)

        } catch {
            guard activeGenerationToken == myToken else { return }
            stopLiveGenerationTimer()
            isGenerating = false
            progressValue = 0.0
            statusMessage = L(
                "提交任务失败: \(error.localizedDescription)",
                "Failed to submit job: \(error.localizedDescription)"
            )
        }
    }

    func pollColabJob(baseURL: String, jobId: String, assistantRowIndex: Int?, token: UUID) async {
        guard let pollURL = URL(string: "\(baseURL)/minimax_api/job/\(jobId)") else {
            if activeGenerationToken == token {
                stopLiveGenerationTimer()
                isGenerating = false
            }
            return
        }

        var downloadedFilenames = Set<String>()
        var consecutivePollErrors = 0
        var consecutiveNotFound = 0
        let pollIntervalNs: UInt64 = assistantRowIndex != nil ? 600_000_000 : 1_000_000_000

        while isGenerating && activeGenerationToken == token && baseURL == normalizedBaseURL {
            try? await Task.sleep(nanoseconds: pollIntervalNs)
            guard isGenerating && activeGenerationToken == token && baseURL == normalizedBaseURL else { break }
            do {
                var req = try adminRequest(pollURL)
                req.timeoutInterval = 30
                let (data, resp) = try await adminSession.data(for: req)
                guard isGenerating && activeGenerationToken == token && baseURL == normalizedBaseURL else { break }
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                if code == 401 || code == 403 {
                    stopLiveGenerationTimer()
                    isGenerating = false
                    statusMessage = AdminAPIError.unauthorized(code).localizedDescription
                    break
                }
                if code == 404 {
                    consecutiveNotFound += 1
                    if consecutiveNotFound >= 5 {
                        resetStaleRemoteRuntimeState(
                            reason: L(
                                "云端推理进程已中断（可能因显存溢出或实例释放），请重新唤醒实例。",
                                "Cloud inference process interrupted (OOM or runtime released). Please wake & deploy again."
                            )
                        )
                        break
                    }
                    continue
                }
                consecutiveNotFound = 0
                guard code == 200 else {
                    consecutivePollErrors += 1
                    if consecutivePollErrors >= 12 {
                        stopLiveGenerationTimer()
                        isGenerating = false
                        statusMessage = L(
                            "云端任务响应异常 (HTTP \(code))，已自动解除等待。",
                            "Cloud job returned HTTP \(code); unlocked controls automatically."
                        )
                        break
                    }
                    continue
                }
                consecutivePollErrors = 0
                let job = try JSONDecoder().decode(ColabJobResponse.self, from: data)
                if let tl = job.telemetry {
                    applyLiveTelemetrySnapshot(tl)
                }
                // 在文件彻底生成并下载回本地预览前，进度条最高锁定在 98%，杜绝“显示 100% 但视频尚未出来”
                if job.status != "completed" {
                    progressValue = min(0.98, max(0.0, job.progress))
                }
                statusMessage = job.message
                if let remoteEl = job.elapsed, remoteEl >= 0 {
                    currentJobElapsed = max(currentJobElapsed, remoteEl)
                }
                if let s = job.seed { self.seed = s }
                if let lines = job.console_lines, !lines.isEmpty {
                    self.liveConsoleLines = lines
                }

                // Qwen3.8-27B 实时流式更新思考链与回复正文
                if let idx = assistantRowIndex, idx < chatHistory.count {
                    if let thinkTxt = job.thinking_output {
                        chatHistory[idx].thinking = thinkTxt
                    }
                    if let ansTxt = job.text_output {
                        chatHistory[idx].content = ansTxt
                    }
                }

                // 视频或图像批量边生边回传预览
                if let completedItems = job.completed_videos {
                    for item in completedItems where !downloadedFilenames.contains(item.filename) {
                        guard activeGenerationToken == token else { break }
                        if let downloadURL = URL(string: "\(baseURL)\(item.video_url)") {
                            downloadedFilenames.insert(item.filename)
                            if job.status == "completed" && (job.batch_count ?? 1) <= 1 {
                                progressValue = 0.99
                                statusMessage = L(
                                    "云端渲染已完成，正在高速回传结果文件至本地预览 (99%)...",
                                    "Cloud rendering complete. Transferring output to Mac for preview (99%)..."
                                )
                            }
                            await downloadMediaToLocal(
                                from: downloadURL,
                                filename: item.filename,
                                elapsedSeconds: item.elapsed ?? job.elapsed,
                                keepGeneratingProgress: job.status != "completed"
                            )
                        }
                    }
                }

                guard activeGenerationToken == token else { break }

                if job.status == "completed" {
                    let finalElapsed = job.elapsed ?? currentJobElapsed
                    if finalElapsed > 0 {
                        lastCompletedElapsed = finalElapsed
                        currentJobElapsed = finalElapsed
                    }
                    if let fname = job.filename,
                       !downloadedFilenames.contains(fname),
                       let mediaPath = job.video_url,
                       let downloadURL = URL(string: "\(baseURL)\(mediaPath)") {
                        downloadedFilenames.insert(fname)
                        progressValue = 0.99
                        statusMessage = L(
                            "云端渲染已完成，正在高速回传结果文件至本地预览 (99%)...",
                            "Cloud rendering complete. Transferring output to Mac for preview (99%)..."
                        )
                        await downloadMediaToLocal(
                            from: downloadURL,
                            filename: fname,
                            elapsedSeconds: finalElapsed
                        )
                    }
                    guard activeGenerationToken == token else { break }
                    if assistantRowIndex == nil, (job.batch_count ?? 1) > 1, finalElapsed > 0 {
                        let cnt = job.batch_count ?? 1
                        statusMessage = L(
                            "批量生成 \(cnt) 项全部完成 · 总耗时 \(formatDuration(finalElapsed))（均值 \(formatDuration(finalElapsed / Double(cnt)))/项）",
                            "Batch of \(cnt) completed · Total \(formatDuration(finalElapsed)) (avg \(formatDuration(finalElapsed / Double(cnt)))/item)"
                        )
                    }
                    stopLiveGenerationTimer()
                    isGenerating = false
                    progressValue = 1.0
                    await checkColabStatus(silent: true)
                    break
                } else if job.status == "failed" {
                    if let idx = assistantRowIndex, idx < chatHistory.count, chatHistory[idx].content.isEmpty {
                        chatHistory[idx].content = localizeServerText(job.message)
                    }
                    stopLiveGenerationTimer()
                    isGenerating = false
                    progressValue = 0.0
                    stripConsoleProgressBars()
                    break
                }
            } catch {
                guard activeGenerationToken == token else { break }
                consecutivePollErrors += 1
                if consecutivePollErrors >= 12 {
                    stopLiveGenerationTimer()
                    isGenerating = false
                    statusMessage = L(
                        "与云端任务失去连接，已自动解除锁定: \(error.localizedDescription)",
                        "Lost connection to cloud job; unlocked controls automatically: \(error.localizedDescription)"
                    )
                    await checkColabStatus(silent: true)
                    break
                }
                continue
            }
        }
    }

    func downloadMediaToLocal(
        from remoteURL: URL,
        filename: String,
        elapsedSeconds: Double? = nil,
        keepGeneratingProgress: Bool = false
    ) async {
        do {
            let (tempURL, response) = try await adminSession.download(for: adminRequest(remoteURL))
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
            let destURL = localSaveDir.appendingPathComponent(filename)
            if FileManager.default.fileExists(atPath: destURL.path) {
                try FileManager.default.removeItem(at: destURL)
            }
            try FileManager.default.moveItem(at: tempURL, to: destURL)
            if let el = elapsedSeconds, el > 0 {
                mediaElapsedMap[destURL.lastPathComponent] = el
            }
            refreshLocalMedia()
            selectMedia(destURL)
            if !keepGeneratingProgress {
                progressValue = 1.0
                let isMP4 = destURL.pathExtension.lowercased() == "mp4"
                let kindZh = isMP4 ? "视频" : "图像"
                let kindEn = isMP4 ? "Video" : "Image"
                if let el = elapsedSeconds, el > 0 {
                    statusMessage = L(
                        "\(kindZh)生成完成 · 耗时 \(formatDuration(el)) · 已保存：\(destURL.lastPathComponent)",
                        "\(kindEn) generated in \(formatDuration(el)) · Saved: \(destURL.lastPathComponent)"
                    )
                } else {
                    statusMessage = L(
                        "结果已保存至本地并自动预览：\(destURL.lastPathComponent)",
                        "Saved locally and opened in preview: \(destURL.lastPathComponent)"
                    )
                }
            }
        } catch {
            statusMessage = L(
                "云端生成已完成，但下载至本地失败: \(error.localizedDescription)",
                "Cloud generation finished, but local download failed: \(error.localizedDescription)"
            )
        }
    }

    func disconnectRemoteColab() async {
        guard !isDisconnecting else { return }
        isDisconnecting = true
        defer { isDisconnecting = false }

        stopActiveWakeProcess()
        isWakingColab = false
        stopKeepaliveDaemon()
        stopSSHForward()
        stopAllLocalCanvasProxies()
        statusMessage = L(
            "正在释放云端 Colab 实例并同步账户计费状态...",
            "Terminating cloud Colab instances & syncing billing status..."
        )
        let base = normalizedBaseURL
        var remoteDisconnectOK = false
        if !base.isEmpty, let url = URL(string: "\(base)/minimax_api/disconnect"), var req = try? adminRequest(url) {
            req.httpMethod = "POST"
            req.timeoutInterval = 8
            if let (_, resp) = try? await adminSession.data(for: req),
               let http = resp as? HTTPURLResponse,
               (200..<300).contains(http.statusCode) {
                remoteDisconnectOK = true
            }
        }

        if cliLoggedIn {
            let out = await runBridgeCommand(["stop_all"], timeoutSeconds: 95)
            if let data = out.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) {
                if let bal = decoded.paid_balance {
                    officialCUBalance = bal
                    totalBudgetCU = bal
                }
                if let rate = decoded.burn_rate_hourly {
                    officialBurnRate = rate
                }
                if let count = decoded.active_assignments {
                    activeVMCount = count
                }
                let remaining = decoded.active_assignments ?? 0
                if decoded.ok == true && remaining == 0 {
                    clearAllMultiCardStateAndURL()
                    resetAllRemoteRuntimeFields(stopAllProxies: true)
                    statusMessage = decoded.message ?? L(
                        "已彻底释放全部云端实例，计费速率归零。",
                        "All cloud Colab instances terminated. Billing rate is now 0 CU/h."
                    )
                } else {
                    applyBridgeSessionSync(decoded, allowPruneManaged: true)
                    let errDetail = decoded.error ?? decoded.message ?? L(
                        "仍有 \(remaining) 台云端实例处于活跃状态，请点击「释放全部实例」重试或前往 Colab 网页确认。",
                        "\(remaining) cloud runtime(s) may still be active. Retry 'Release All Instances' or verify in Colab web UI."
                    )
                    let warnMsg = L(
                        "释放云端实例未完全确认: \(errDetail)",
                        "Could not confirm full runtime termination: \(errDetail)"
                    )
                    liveConsoleLines.append("[Colab-CLI] ERROR: \(warnMsg)")
                    statusMessage = warnMsg
                    await refreshOfficialColabAccountUsage()
                }
            } else {
                let warnMsg = L(
                    "释放指令返回异常（未能解析 Colab CLI 状态），云端实例可能仍在计费；请重试或查看右侧日志。",
                    "Release command returned an unparseable response; cloud runtime may still be billing. Retry or check Run Logs."
                )
                liveConsoleLines.append("[Colab-CLI] ERROR: \(warnMsg)")
                statusMessage = warnMsg
                await refreshOfficialColabAccountUsage()
            }
        } else {
            clearAllMultiCardStateAndURL()
            resetAllRemoteRuntimeFields(stopAllProxies: true)
            if remoteDisconnectOK || base.isEmpty {
                statusMessage = L(
                    "已发送释放指令，Colab 实例已停止计费。",
                    "Release command sent. Colab runtime billing stopped."
                )
            } else {
                statusMessage = L(
                    "本地连接已重置，但未能从远端隧道确认停机（未绑定 Google 账号），请前往 Colab 网页确认实例已断开。",
                    "Local session cleared, but remote tunnel could not confirm termination (Google account unbound). Verify in Colab web UI."
                )
            }
        }
    }

    func encodeImageToBase64(_ image: NSImage) -> String? {
        guard let tiff = image.tiffRepresentation,
              let bitmap = NSBitmapImageRep(data: tiff),
              let jpegData = bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.92]) else {
            return nil
        }
        return jpegData.base64EncodedString()
    }
}

