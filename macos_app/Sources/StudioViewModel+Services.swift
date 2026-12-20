import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - StudioViewModel 扩展：Google OAuth 桥接、自定义 HF 模型热榜与详情、ComfyUI 与网关同步

final class KeepalivePipeLineBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private var pending = Data()

    func appendAndExtractLines(_ chunk: Data) -> [String] {
        lock.lock()
        defer { lock.unlock() }
        pending.append(chunk)
        var lines: [String] = []
        while let nlIdx = pending.firstIndex(of: 0x0A) {
            let lineData = pending.subdata(in: 0..<nlIdx)
            pending.removeSubrange(0...nlIdx)
            if let lineStr = String(data: lineData, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !lineStr.isEmpty {
                lines.append(lineStr)
            }
        }
        return lines
    }

    func flushRemainingLine() -> String? {
        lock.lock()
        defer { lock.unlock() }
        guard !pending.isEmpty else { return nil }
        let rem = pending
        pending.removeAll()
        if let lineStr = String(data: rem, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !lineStr.isEmpty {
            return lineStr
        }
        return nil
    }

    func appendAndExtractPayloads(_ chunk: Data) -> [String] {
        appendAndExtractLines(chunk).compactMap { lineStr in
            guard lineStr.hasPrefix("KEEPALIVE_JSON:") else { return nil }
            return String(lineStr.dropFirst("KEEPALIVE_JSON:".count))
        }
    }
}

extension StudioViewModel {
    // MARK: - 本地 colab_bridge.py 交互与零配置环境自举
    func ensureBridgePythonBin(installIfMissing: Bool) async -> String? {
        if let cached = cachedBridgePythonBin, FileManager.default.isExecutableFile(atPath: cached) {
            return cached
        }
        let existing = await Task.detached(priority: .userInitiated) {
            LocalRuntimePaths.findReadyBridgePython()
        }.value
        if let existing {
            cachedBridgePythonBin = existing
            return existing
        }
        guard installIfMissing else { return nil }

        guard let sysPy = LocalRuntimePaths.findSystemPython3() else {
            statusMessage = L(
                "未检测到 macOS Python 3 环境，请先安装 Xcode Command Line Tools (xcode-select --install)。",
                "macOS Python 3 not found. Please install Xcode Command Line Tools (xcode-select --install)."
            )
            return nil
        }

        let venvDir = LocalRuntimePaths.managedVenvDir
        let venvPy = venvDir.appendingPathComponent("bin/python").path
        let reqFile = LocalRuntimePaths.resolveBundledOrRepoFile("requirements.txt")
        let hasReqFile = FileManager.default.fileExists(atPath: reqFile)

        statusMessage = L(
            "首次使用正在自动初始化本地 Colab 连接依赖环境 (约 15~30 秒)...",
            "Initializing local Colab bridge Python dependencies for first-time setup (~15–30s)..."
        )
        liveConsoleLines.append(L(
            "[本地初始化] 正在于 ~/Library/Application Support/EasyColab/venv 安装 google-colab-cli 依赖...",
            "[Local Init] Installing google-colab-cli dependencies in ~/Library/Application Support/EasyColab/venv..."
        ))

        let ok = await Task.detached(priority: .userInitiated) { () -> Bool in
            let mkProc = Process()
            mkProc.executableURL = URL(fileURLWithPath: sysPy)
            mkProc.arguments = ["-m", "venv", venvDir.path]
            mkProc.standardOutput = Pipe()
            mkProc.standardError = Pipe()
            do {
                try mkProc.run()
                mkProc.waitUntilExit()
                guard mkProc.terminationStatus == 0 else { return false }
            } catch {
                return false
            }

            let pipProc = Process()
            pipProc.executableURL = URL(fileURLWithPath: venvPy)
            if hasReqFile {
                pipProc.arguments = ["-m", "pip", "install", "-q", "--upgrade", "pip", "-r", reqFile]
            } else {
                pipProc.arguments = [
                    "-m", "pip", "install", "-q", "--upgrade", "pip",
                    "google-colab-cli>=0.7.5",
                    "google-auth>=2.28.0",
                    "google-auth-oauthlib>=1.2.0",
                    "requests>=2.31.0",
                    "websocket-client>=1.7.0"
                ]
            }
            pipProc.standardOutput = Pipe()
            pipProc.standardError = Pipe()
            do {
                try pipProc.run()
                pipProc.waitUntilExit()
                return pipProc.terminationStatus == 0
            } catch {
                return false
            }
        }.value

        if ok, FileManager.default.isExecutableFile(atPath: venvPy) {
            cachedBridgePythonBin = venvPy
            liveConsoleLines.append(L(
                "[本地初始化] Colab 本地连接组件已就绪。",
                "[Local Init] Local Colab bridge environment is ready."
            ))
            return venvPy
        } else {
            statusMessage = L(
                "自动安装本地连接依赖失败，请检查网络或执行 pip install -r requirements.txt。",
                "Failed to install local bridge dependencies. Check your network or run pip install -r requirements.txt."
            )
            return nil
        }
    }

    nonisolated static func extractJSONPayload(from rawOutput: String) -> String {
        let trimmed = rawOutput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let lines = trimmed.components(separatedBy: .newlines)
        for line in lines.reversed() {
            let candidate = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if candidate.hasPrefix("{") && candidate.hasSuffix("}") {
                return candidate
            }
        }
        return trimmed
    }

    nonisolated static func jsonStringLiteral(_ value: String) -> String {
        if let data = try? JSONSerialization.data(withJSONObject: [value]),
           let arr = String(data: data, encoding: .utf8),
           arr.hasPrefix("[") && arr.hasSuffix("]") {
            return String(arr.dropFirst().dropLast())
        }
        let escaped = value
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
            .replacingOccurrences(of: "\n", with: "\\n")
            .replacingOccurrences(of: "\r", with: "\\r")
        return "\"\(escaped)\""
    }

    func refreshLocalHFTokenDetection() {
        let env = ProcessInfo.processInfo.environment
        if let e1 = env["EASYCOLAB_HF_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines), !e1.isEmpty {
            localConfigHasHFToken = true
            localConfigHFTokenSource = "env"
            return
        }
        if let e2 = env["HF_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines), !e2.isEmpty {
            localConfigHasHFToken = true
            localConfigHFTokenSource = "env"
            return
        }
        let home = FileManager.default.homeDirectoryForCurrentUser
        let mirrorCfg = home.appendingPathComponent(".config/easycolab/hf_mirror.json")
        if let data = try? Data(contentsOf: mirrorCfg),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let tok = (obj["hf_token"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
           !tok.isEmpty {
            localConfigHasHFToken = true
            localConfigHFTokenSource = "~/.config/easycolab/hf_mirror.json"
            return
        }
        let cachedTok = home.appendingPathComponent(".cache/huggingface/token")
        if let raw = try? String(contentsOf: cachedTok, encoding: .utf8),
           !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            localConfigHasHFToken = true
            localConfigHFTokenSource = "~/.cache/huggingface/token"
            return
        }
        localConfigHasHFToken = false
        localConfigHFTokenSource = ""
    }

    func runBridgeCommand(
        _ args: [String],
        installIfMissing: Bool = false,
        timeoutSeconds: TimeInterval = 60
    ) async -> String {
        guard let pyBin = await ensureBridgePythonBin(installIfMissing: installIfMissing) else {
            return ""
        }
        let script = self.bridgeScript
        let cmdLabel = args.first ?? "bridge"
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                let proc = Process()
                proc.executableURL = URL(fileURLWithPath: pyBin)
                proc.arguments = [script] + args
                let outPipe = Pipe()
                let errPipe = Pipe()
                proc.standardOutput = outPipe
                proc.standardError = errPipe

                final class ProcessResultBox: @unchecked Sendable {
                    let lock = NSLock()
                    var outData = Data()
                    var errData = Data()
                    var timedOut = false
                    var exited = false
                }
                let box = ProcessResultBox()

                let readGroup = DispatchGroup()
                readGroup.enter()
                DispatchQueue.global(qos: .utility).async {
                    let d = outPipe.fileHandleForReading.readDataToEndOfFile()
                    box.lock.lock()
                    box.outData = d
                    box.lock.unlock()
                    readGroup.leave()
                }
                readGroup.enter()
                DispatchQueue.global(qos: .utility).async {
                    let d = errPipe.fileHandleForReading.readDataToEndOfFile()
                    box.lock.lock()
                    box.errData = d
                    box.lock.unlock()
                    readGroup.leave()
                }

                do {
                    try proc.run()
                } catch {
                    try? outPipe.fileHandleForReading.close()
                    try? errPipe.fileHandleForReading.close()
                    continuation.resume(returning: "{\"ok\":false,\"error\":\(Self.jsonStringLiteral(error.localizedDescription))}")
                    return
                }

                let watchdog = DispatchSource.makeTimerSource(queue: DispatchQueue.global(qos: .utility))
                watchdog.schedule(deadline: .now() + max(5.0, timeoutSeconds))
                watchdog.setEventHandler {
                    box.lock.lock()
                    let alreadyExited = box.exited
                    if !alreadyExited {
                        box.timedOut = true
                    }
                    box.lock.unlock()
                    if !alreadyExited && proc.isRunning {
                        proc.terminate()
                        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 1.5) {
                            if proc.isRunning {
                                kill(proc.processIdentifier, SIGKILL)
                            }
                        }
                    }
                }
                watchdog.resume()

                proc.waitUntilExit()
                box.lock.lock()
                box.exited = true
                let wasTimedOut = box.timedOut
                box.lock.unlock()
                watchdog.cancel()

                readGroup.wait()
                box.lock.lock()
                let out = String(data: box.outData, encoding: .utf8) ?? ""
                let errOut = String(data: box.errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                box.lock.unlock()

                let extracted = Self.extractJSONPayload(from: out)
                if wasTimedOut {
                    let msg = "Bridge command '\(cmdLabel)' timed out after \(Int(timeoutSeconds))s"
                    Task { @MainActor [weak self] in
                        self?.liveConsoleLines.append("[Colab-CLI] ERROR: \(msg)")
                    }
                    if extracted.hasPrefix("{") && extracted.hasSuffix("}") {
                        continuation.resume(returning: extracted)
                    } else {
                        continuation.resume(returning: "{\"ok\":false,\"error\":\(Self.jsonStringLiteral(msg))}")
                    }
                    return
                }

                if proc.terminationStatus != 0 {
                    let diag = errOut.isEmpty ? "exit code \(proc.terminationStatus)" : errOut
                    Task { @MainActor [weak self] in
                        self?.liveConsoleLines.append("[Colab-CLI] ERROR: \(cmdLabel) (\(diag.prefix(240)))")
                    }
                    if extracted.hasPrefix("{") && extracted.hasSuffix("}") {
                        continuation.resume(returning: extracted)
                    } else {
                        continuation.resume(returning: "{\"ok\":false,\"error\":\(Self.jsonStringLiteral(diag))}")
                    }
                    return
                }

                continuation.resume(returning: extracted)
            }
        }
    }

    // MARK: - 多卡实例纳管、快照缓存与算力会话同步

    private struct WakeMetaPayload: Decodable {
        var name: String?
        var endpoint: String?
        var accelerator: String?
        var variant: String?
        var shape: String?
        var gpu_choice: String?
        var display_name: String?
        var estimated_cu_hourly: Double?
        var display_cu_hourly: Double?
        var is_rate_estimated: Bool?
    }

    func loadPersistedManagedCards() {
        if let data = UserDefaults.standard.data(forKey: managedCardsDefaultsKey),
           let decoded = try? JSONDecoder().decode([String: ManagedCardConnection].self, from: data) {
            managedCardsByEndpoint = decoded
        }
        let base = normalizedBaseURL
        if !base.isEmpty,
           let match = managedCardsByEndpoint.values.first(where: { Self.normalizeServerURL($0.serverURL) == base }) {
            selectedInstanceEndpoint = match.endpoint
            if adminPassword.isEmpty && !match.adminPassword.isEmpty {
                isSwitchingActiveCard = true
                adminPassword = match.adminPassword
                isSwitchingActiveCard = false
            }
        }
    }

    func persistManagedCards() {
        if let data = try? JSONEncoder().encode(managedCardsByEndpoint) {
            UserDefaults.standard.set(data, forKey: managedCardsDefaultsKey)
        }
    }

    func managedEndpointForCurrentServerURL() -> String? {
        let base = normalizedBaseURL
        guard !base.isEmpty else { return nil }
        return managedCardsByEndpoint.values
            .first(where: { Self.normalizeServerURL($0.serverURL) == base })?
            .endpoint
    }

    func currentManagedOrSelectedEndpoint() -> String? {
        if let sel = selectedInstanceEndpoint?.trimmingCharacters(in: .whitespacesAndNewlines), !sel.isEmpty {
            return sel
        }
        return managedEndpointForCurrentServerURL()
    }

    var activeSelectedSession: BridgeSessionItem? {
        guard let ep = currentManagedOrSelectedEndpoint() else { return nil }
        return activeCloudSessions.first(where: { $0.endpoint == ep })
    }

    func isSessionManaged(_ session: BridgeSessionItem) -> Bool {
        guard let conn = managedCardsByEndpoint[session.endpoint] else { return false }
        return !Self.normalizeServerURL(conn.serverURL).isEmpty && !conn.adminPassword.isEmpty
    }

    func comfyPublicURLForEndpoint(_ endpoint: String) -> String {
        let ep = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ep.isEmpty else { return "" }
        if ep == currentManagedOrSelectedEndpoint() {
            return comfyRunning ? comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines) : ""
        }
        if let snap = cardSnapshotsByEndpoint[ep] {
            return snap.comfyRunning ? snap.comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines) : ""
        }
        return managedCardsByEndpoint[ep]?.comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    func localCanvasPortForEndpoint(_ endpoint: String) -> Int? {
        let ep = proxyEndpointKey(for: endpoint)
        let profile: String
        if ep == proxyEndpointKey(for: nil) {
            profile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
        } else {
            profile = Self.normalizeComfyWorkspaceProfile(
                cardSnapshotsByEndpoint[ep]?.comfyWorkspaceProfile
                ?? managedCardsByEndpoint[ep]?.comfyWorkspaceProfile
            )
        }
        if profile == "simpai" {
            return localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .simpaiMain)]
                ?? localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .comfy)]
        }
        return localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .comfy)]
    }

    func duplicateDisplayNamesInActiveSessions() -> Set<String> {
        var counts: [String: Int] = [:]
        for s in activeCloudSessions {
            counts[s.resolvedDisplayName, default: 0] += 1
        }
        return Set(counts.filter { $0.value > 1 }.keys)
    }

    func saveCurrentCardSnapshot(forEndpoint endpoint: String) {
        let ep = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ep.isEmpty else { return }
        cardSnapshotsByEndpoint[ep] = CardRuntimeSnapshot(
            gpuName: gpuName,
            isConnected: isConnected,
            vramFreeGB: vramFreeGB,
            vramTotalGB: vramTotalGB,
            vramUsedGB: vramUsedGB,
            ramTotalGB: ramTotalGB,
            ramUsedGB: ramUsedGB,
            ramFreeGB: ramFreeGB,
            diskTotalGB: diskTotalGB,
            diskUsedGB: diskUsedGB,
            diskFreeGB: diskFreeGB,
            shmTotalGB: shmTotalGB,
            shmUsedGB: shmUsedGB,
            shmFreeGB: shmFreeGB,
            driveTotalGB: driveTotalGB,
            driveUsedGB: driveUsedGB,
            driveFreeGB: driveFreeGB,
            vramHistoryPct: vramHistoryPct,
            ramHistoryPct: ramHistoryPct,
            diskHistoryPct: diskHistoryPct,
            uptimeSeconds: uptimeSeconds,
            cuBurnRatePerHour: cuBurnRatePerHour,
            sessionCUUsed: sessionCUUsed,
            idleRemainingSeconds: idleRemainingSeconds,
            comfyRunning: comfyRunning,
            comfyStarting: comfyStarting,
            remoteComfySwitching: remoteComfySwitching,
            remoteSwitchTargetProfile: remoteSwitchTargetProfile,
            comfySwitchSeq: lastRemoteSwitchSeq,
            comfyPublicURL: comfyPublicURL,
            simpaiComfyURL: simpaiComfyURL,
            simpaiComfyReady: simpaiComfyReady,
            forgeNeoRunning: forgeNeoRunning,
            forgeNeoStarting: forgeNeoStarting,
            forgeNeoURL: forgeNeoURL,
            forgeNeoStatus: forgeNeoStatus,
            remoteSimpAIMainPort: remoteSimpAIMainPort,
            remoteSimpAIComfyPort: remoteSimpAIComfyPort,
            remoteForgeNeoPort: remoteForgeNeoPort,
            comfyProgress: comfyProgress,
            comfyStatusMessage: comfyStatusMessage,
            comfyWorkspaceProfile: comfyWorkspaceProfile,
            lastRemoteActiveProfile: lastRemoteActiveProfile,
            comfyCustomNodesCount: comfyCustomNodesCount,
            comfyModelsCount: comfyModelsCount,
            comfyWorkflowsCount: comfyWorkflowsCount,
            comfyRecentOutputs: comfyRecentOutputs,
            liveConsoleLines: liveConsoleLines,
            comfyQueueRunning: comfyQueueRunning,
            comfyQueuePending: comfyQueuePending,
            comfyPersistenceLabel: comfyPersistenceLabel,
            comfyDrivePersisted: comfyDrivePersisted,
            comfyPersistRoot: comfyPersistRoot,
            comfyPrewarmState: comfyPrewarmState,
            comfyPrewarmMessage: comfyPrewarmMessage,
            comfyLastSyncTS: comfyLastSyncTS,
            comfySyncingDrive: comfySyncingDrive,
            comfyDownloadingWeight: comfyDownloadingWeight,
            comfyInstallingPackId: comfyInstallingPackId,
            comfyPresetPacks: comfyPresetPacks,
            drivePersisted: drivePersisted,
            bf16ShardsCount: bf16ShardsCount,
            modelLoaded: modelLoaded,
            loadedModelId: loadedModelId,
            loadedModelIds: loadedModelIds,
            loadedModelsDetail: loadedModelsDetail,
            currentModelName: currentModelName,
            modelFiles: modelFiles,
            downloadedCount: downloadedCount,
            totalFileCount: totalFileCount,
            allDownloaded: allDownloaded,
            totalDiskSizeGB: totalDiskSizeGB,
            isDownloadingWeights: isDownloadingWeights,
            isLoadingModel: isLoadingModel,
            isUnloadingModel: isUnloadingModel,
            modelTaskProgress: modelTaskProgress,
            loadedContextLengthTokens: loadedContextLengthTokens,
            remoteApiKeySynced: remoteApiKeySynced,
            remoteIdleSynced: remoteIdleSynced,
            remoteContextSynced: remoteContextSynced,
            remoteComfyProfileSynced: remoteComfyProfileSynced
        )
    }

    func restoreCardSnapshot(_ snap: CardRuntimeSnapshot) {
        stopLiveGenerationTimer()
        activeGenerationToken = UUID()
        isGenerating = false
        progressValue = 0.0
        lastTelemetrySampleDate = .distantPast
        isSwitchingComfyProfile = false
        localComfySwitchGeneration += 1
        clearPendingComfyStart(bumpGeneration: true)
        lastSyncedRemotePrewarmGroups = nil

        gpuName = snap.gpuName
        isConnected = snap.isConnected
        vramFreeGB = snap.vramFreeGB
        vramTotalGB = snap.vramTotalGB
        vramUsedGB = snap.vramUsedGB
        ramTotalGB = snap.ramTotalGB
        ramUsedGB = snap.ramUsedGB
        ramFreeGB = snap.ramFreeGB
        diskTotalGB = snap.diskTotalGB
        diskUsedGB = snap.diskUsedGB
        diskFreeGB = snap.diskFreeGB
        shmTotalGB = snap.shmTotalGB
        shmUsedGB = snap.shmUsedGB
        shmFreeGB = snap.shmFreeGB
        driveTotalGB = snap.driveTotalGB
        driveUsedGB = snap.driveUsedGB
        driveFreeGB = snap.driveFreeGB
        vramHistoryPct = snap.vramHistoryPct
        ramHistoryPct = snap.ramHistoryPct
        diskHistoryPct = snap.diskHistoryPct
        uptimeSeconds = snap.uptimeSeconds
        cuBurnRatePerHour = snap.cuBurnRatePerHour
        sessionCUUsed = snap.sessionCUUsed
        idleRemainingSeconds = snap.idleRemainingSeconds
        comfyRunning = snap.comfyRunning
        comfyStarting = snap.comfyStarting
        remoteComfySwitching = snap.remoteComfySwitching
        remoteSwitchTargetProfile = snap.remoteSwitchTargetProfile
        lastRemoteSwitchSeq = snap.comfySwitchSeq
        comfyPublicURL = snap.comfyPublicURL
        simpaiComfyURL = snap.simpaiComfyURL
        simpaiComfyReady = snap.simpaiComfyReady
        forgeNeoRunning = snap.forgeNeoRunning
        forgeNeoStarting = snap.forgeNeoStarting
        forgeNeoURL = snap.forgeNeoURL
        forgeNeoStatus = snap.forgeNeoStatus
        remoteSimpAIMainPort = snap.remoteSimpAIMainPort
        remoteSimpAIComfyPort = snap.remoteSimpAIComfyPort
        remoteForgeNeoPort = snap.remoteForgeNeoPort
        comfyProgress = snap.comfyProgress
        comfyStatusMessage = snap.comfyStatusMessage
        let normalizedProfile = Self.normalizeComfyWorkspaceProfile(snap.comfyWorkspaceProfile)
        if comfyWorkspaceProfile != normalizedProfile {
            comfyWorkspaceProfile = normalizedProfile
        }
        lastRemoteActiveProfile = snap.lastRemoteActiveProfile
        comfyCustomNodesCount = snap.comfyCustomNodesCount
        comfyModelsCount = snap.comfyModelsCount
        comfyWorkflowsCount = snap.comfyWorkflowsCount
        comfyRecentOutputs = snap.comfyRecentOutputs
        liveConsoleLines = snap.liveConsoleLines.isEmpty
            ? (LanguageManager.shared.isEN ? Self.defaultWelcomeLinesEn : Self.defaultWelcomeLinesZh)
            : snap.liveConsoleLines
        comfyQueueRunning = snap.comfyQueueRunning
        comfyQueuePending = snap.comfyQueuePending
        if !snap.comfyPersistenceLabel.isEmpty {
            comfyPersistenceLabel = snap.comfyPersistenceLabel
        }
        comfyDrivePersisted = snap.comfyDrivePersisted
        comfyPersistRoot = snap.comfyPersistRoot.isEmpty
            ? Self.defaultComfyPersistRoot(for: normalizedProfile)
            : snap.comfyPersistRoot
        comfyPrewarmState = snap.comfyPrewarmState
        comfyPrewarmMessage = snap.comfyPrewarmMessage
        comfyLastSyncTS = snap.comfyLastSyncTS
        comfySyncingDrive = snap.comfySyncingDrive
        comfyDownloadingWeight = snap.comfyDownloadingWeight
        comfyInstallingPackId = snap.comfyInstallingPackId
        comfyPresetPacks = snap.comfyPresetPacks
        drivePersisted = snap.drivePersisted
        bf16ShardsCount = snap.bf16ShardsCount
        modelLoaded = snap.modelLoaded
        loadedModelId = snap.loadedModelId
        loadedModelIds = snap.loadedModelIds
        loadedModelsDetail = snap.loadedModelsDetail
        if !snap.currentModelName.isEmpty {
            currentModelName = snap.currentModelName
        }
        modelFiles = snap.modelFiles.isEmpty ? activeModelSpec.defaultFiles : snap.modelFiles
        downloadedCount = snap.downloadedCount
        totalFileCount = snap.totalFileCount > 0 ? snap.totalFileCount : activeModelSpec.defaultFiles.count
        allDownloaded = snap.allDownloaded
        totalDiskSizeGB = snap.totalDiskSizeGB
        isDownloadingWeights = snap.isDownloadingWeights
        isLoadingModel = snap.isLoadingModel
        isUnloadingModel = snap.isUnloadingModel
        modelTaskProgress = snap.modelTaskProgress
        loadedContextLengthTokens = snap.loadedContextLengthTokens
        remoteApiKeySynced = snap.remoteApiKeySynced
        remoteIdleSynced = snap.remoteIdleSynced
        remoteContextSynced = snap.remoteContextSynced
        remoteComfyProfileSynced = snap.remoteComfyProfileSynced
        syncMacOSRuntimeActivityAssertion()
    }

    func resetRuntimeFieldsForCardSwitch(displayName: String, comfyURL: String) {
        stopLiveGenerationTimer()
        activeGenerationToken = UUID()
        clearActiveCardRuntimeFields(
            defaultGPUName: displayName,
            initialComfyURL: comfyURL,
            clearConsoleToLines: [L(
                "正在同步 \(displayName) 运行状态与日志...",
                "Syncing runtime status & logs for \(displayName)..."
            )]
        )
        syncMacOSRuntimeActivityAssertion()
    }

    func switchToPendingWakeEndpoint(_ endpoint: String, displayName: String) {
        stopLiveGenerationTimer()
        activeGenerationToken = UUID()
        isSwitchingActiveCard = true
        selectedInstanceEndpoint = endpoint
        colabServerURL = ""
        adminPassword = ""
        isSwitchingActiveCard = false
        clearActiveCardRuntimeFields(defaultGPUName: displayName)
        syncActiveLocalCanvasProxyPort()
        syncMacOSRuntimeActivityAssertion()
    }

    func clearAllMultiCardStateAndURL() {
        isSwitchingActiveCard = true
        managedCardsByEndpoint = [:]
        persistManagedCards()
        cardSnapshotsByEndpoint = [:]
        activeCloudSessions = []
        pendingReleaseSession = nil
        releasingEndpoints = []
        selectedInstanceEndpoint = nil
        colabServerURL = ""
        adminPassword = ""
        isSwitchingActiveCard = false
        syncActiveLocalCanvasProxyPort()
    }

    func selectInstance(_ session: BridgeSessionItem) {
        let ep = session.endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ep.isEmpty, let targetConn = managedCardsByEndpoint[ep] else { return }
        let targetURL = Self.normalizeServerURL(targetConn.serverURL)
        guard !targetURL.isEmpty else { return }

        if selectedInstanceEndpoint == ep && normalizedBaseURL == targetURL {
            Task { [weak self] in
                await self?.checkColabStatus(silent: true)
            }
            return
        }

        if let prevEp = currentManagedOrSelectedEndpoint(), prevEp != ep {
            saveCurrentCardSnapshot(forEndpoint: prevEp)
            stopSSHForward()
        }
        resetSSHForwardCooldown()

        isSwitchingActiveCard = true
        selectedInstanceEndpoint = ep
        consecutiveStatusFailures = 0
        lastIdleSyncAttemptAt = .distantPast
        lastContextSyncAttemptAt = .distantPast
        lastComfyProfileSyncAttemptAt = .distantPast
        lastRemoteTouchSentAt = .distantPast

        if let snap = cardSnapshotsByEndpoint[ep] {
            restoreCardSnapshot(snap)
        } else {
            resetRuntimeFieldsForCardSwitch(
                displayName: session.resolvedDisplayName,
                comfyURL: targetConn.comfyPublicURL
            )
        }

        var passwords = UserDefaults.standard.dictionary(forKey: "adminPasswordsByURL") as? [String: String] ?? [:]
        if !targetConn.adminPassword.isEmpty {
            passwords[targetURL] = targetConn.adminPassword
            UserDefaults.standard.set(passwords, forKey: "adminPasswordsByURL")
        }
        colabServerURL = targetConn.serverURL
        adminPassword = targetConn.adminPassword
        isSwitchingActiveCard = false

        syncActiveLocalCanvasProxyPort()
        syncLocalCanvasProxyTargetIfNeeded()

        statusMessage = L(
            "已切换至 \(session.resolvedDisplayName) (#\(session.shortTag))，正在同步实时状态...",
            "Switched to \(session.resolvedDisplayName) (#\(session.shortTag)). Syncing live status..."
        )
        Task { [weak self] in
            await self?.checkColabStatus(silent: true)
        }
    }

    func releaseSingleInstance(_ session: BridgeSessionItem) async {
        let ep = session.endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ep.isEmpty, !releasingEndpoints.contains(ep), !isDisconnecting else { return }

        if pendingReleaseSession?.endpoint == ep {
            pendingReleaseSession = nil
        }
        releasingEndpoints.insert(ep)
        defer { releasingEndpoints.remove(ep) }

        stopAllProxies(forEndpoint: ep)
        if ep == currentManagedOrSelectedEndpoint() || ep == sshForwardEndpoint {
            stopSSHForward()
        }

        let targetLabel = "\(session.resolvedDisplayName) (#\(session.shortTag))"
        statusMessage = L(
            "正在释放云端实例 \(targetLabel)...",
            "Terminating cloud instance \(targetLabel)..."
        )

        guard cliLoggedIn else {
            statusMessage = L(
                "尚未绑定 Google 账号，无法释放指定云端实例。",
                "Google account is not bound; cannot release target instance."
            )
            return
        }

        let out = await runBridgeCommand(["stop_instance", "--endpoint", ep], timeoutSeconds: 95)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            let warnMsg = L(
                "释放实例 \(targetLabel) 返回异常，正在重新核对云端实例列表...",
                "Unexpected response while releasing \(targetLabel). Refreshing cloud instances..."
            )
            liveConsoleLines.append("[Colab-CLI] ERROR: \(warnMsg)")
            statusMessage = warnMsg
            await refreshOfficialColabAccountUsage()
            return
        }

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

        guard decoded.ok == true else {
            let err = decoded.error ?? decoded.message ?? L("释放指定实例失败", "Failed to terminate instance")
            let errMsg = L("释放实例 \(targetLabel) 失败: \(err)", "Failed to release \(targetLabel): \(err)")
            liveConsoleLines.append("[Colab-CLI] ERROR: \(errMsg)")
            statusMessage = errMsg
            await refreshOfficialColabAccountUsage()
            return
        }

        let removedConn = managedCardsByEndpoint.removeValue(forKey: ep)
        persistManagedCards()
        cardSnapshotsByEndpoint.removeValue(forKey: ep)

        if let sessions = decoded.sessions {
            activeCloudSessions = sessions
        } else {
            activeCloudSessions.removeAll { $0.endpoint == ep }
        }

        let wasCurrent = (selectedInstanceEndpoint == ep)
            || (!normalizedBaseURL.isEmpty
                && removedConn != nil
                && Self.normalizeServerURL(removedConn!.serverURL) == normalizedBaseURL)

        if wasCurrent {
            let liveSet = Set(activeCloudSessions.map(\.endpoint))
            let remainingManaged = managedCardsByEndpoint.values.sorted { lhs, rhs in
                let lLive = liveSet.contains(lhs.endpoint)
                let rLive = liveSet.contains(rhs.endpoint)
                if lLive != rLive { return lLive }
                return lhs.createdAt < rhs.createdAt
            }

            if let nextConn = remainingManaged.first {
                let nextSession = activeCloudSessions.first(where: { $0.endpoint == nextConn.endpoint })
                    ?? BridgeSessionItem(
                        name: nextConn.endpoint,
                        endpoint: nextConn.endpoint,
                        accelerator: ColabGPUSpec.spec(for: nextConn.gpuChoice)?.accelerator ?? nextConn.gpuChoice,
                        variant: "GPU",
                        shape: nil,
                        gpu_choice: nextConn.gpuChoice,
                        display_name: nextConn.displayName,
                        estimated_cu_hourly: nil,
                        display_cu_hourly: nil,
                        is_rate_estimated: nil
                    )
                selectedInstanceEndpoint = nil
                selectInstance(nextSession)
            } else {
                isSwitchingActiveCard = true
                selectedInstanceEndpoint = nil
                colabServerURL = ""
                adminPassword = ""
                isSwitchingActiveCard = false
                resetAllRemoteRuntimeFields(stopAllProxies: false)
            }
        }

        if activeCloudSessions.isEmpty && activeVMCount == 0 {
            stopKeepaliveDaemon()
        } else if keepaliveDaemonProcess?.isRunning == true && isConnected {
            stopKeepaliveDaemon()
            await ensureKeepaliveDaemonRunning()
        }

        if let msg = decoded.message, !msg.isEmpty {
            statusMessage = msg
        } else {
            statusMessage = L(
                "已释放实例 \(targetLabel)。",
                "Terminated instance \(targetLabel)."
            )
        }
    }

    func applyBridgeSessionSync(_ decoded: BridgeAuthStatusResponse, allowPruneManaged: Bool) {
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

        guard let sessions = decoded.sessions else { return }
        let activeCount = decoded.active_assignments ?? sessions.count
        let isAuthoritative = (decoded.ok != false) && !(sessions.isEmpty && activeCount > 0)

        guard isAuthoritative else {
            if !sessions.isEmpty {
                activeCloudSessions = sessions
            }
            return
        }

        activeCloudSessions = sessions
        let liveSet = Set(sessions.map(\.endpoint))

        // 兼容升级场景：若单卡已在运行并已连接，但尚未登记到多卡字典，自动纳管该当前卡
        if isConnected,
           selectedInstanceEndpoint == nil,
           managedCardsByEndpoint.isEmpty,
           sessions.count == 1,
           !normalizedBaseURL.isEmpty,
           !adminPassword.isEmpty {
            let s0 = sessions[0]
            managedCardsByEndpoint[s0.endpoint] = ManagedCardConnection(
                endpoint: s0.endpoint,
                serverURL: colabServerURL,
                adminPassword: adminPassword,
                gpuChoice: s0.resolvedGPUChoice,
                displayName: s0.resolvedDisplayName,
                comfyPublicURL: comfyRunning ? comfyPublicURL : "",
                createdAt: Date()
            )
            persistManagedCards()
            selectedInstanceEndpoint = s0.endpoint
        }

        var didMutateManaged = false
        for s in sessions {
            if var conn = managedCardsByEndpoint[s.endpoint] {
                let resolvedChoice = s.resolvedGPUChoice
                let resolvedName = s.resolvedDisplayName
                if conn.gpuChoice != resolvedChoice || conn.displayName != resolvedName {
                    conn.gpuChoice = resolvedChoice
                    conn.displayName = resolvedName
                    managedCardsByEndpoint[s.endpoint] = conn
                    didMutateManaged = true
                }
            }
        }

        var prunedSelected = false
        if allowPruneManaged && !isWakingColab && !isDisconnecting {
            let now = Date()
            let staleEps = managedCardsByEndpoint.compactMap { ep, conn -> String? in
                guard !liveSet.contains(ep),
                      !releasingEndpoints.contains(ep),
                      now.timeIntervalSince(conn.createdAt) > 15.0 else {
                    return nil
                }
                return ep
            }
            for ep in staleEps {
                managedCardsByEndpoint.removeValue(forKey: ep)
                cardSnapshotsByEndpoint.removeValue(forKey: ep)
                stopAllProxies(forEndpoint: ep)
        if ep == currentManagedOrSelectedEndpoint() || ep == sshForwardEndpoint {
            stopSSHForward()
        }
                didMutateManaged = true
                if selectedInstanceEndpoint == ep {
                    prunedSelected = true
                }
            }
        }

        if didMutateManaged {
            persistManagedCards()
        }

        if prunedSelected {
            let remainingLive = managedCardsByEndpoint.values
                .filter { liveSet.contains($0.endpoint) }
                .sorted { $0.createdAt < $1.createdAt }
            if let nextConn = remainingLive.first,
               let nextSession = sessions.first(where: { $0.endpoint == nextConn.endpoint }) {
                selectedInstanceEndpoint = nil
                selectInstance(nextSession)
            } else {
                isSwitchingActiveCard = true
                selectedInstanceEndpoint = nil
                colabServerURL = ""
                adminPassword = ""
                isSwitchingActiveCard = false
                resetAllRemoteRuntimeFields(stopAllProxies: false)
            }
        } else if selectedInstanceEndpoint == nil,
                  let matched = managedEndpointForCurrentServerURL(),
                  liveSet.contains(matched) {
            selectedInstanceEndpoint = matched
        }
    }

    private func syncSavedGoogleAccounts(from decoded: BridgeAuthStatusResponse) {
        if let saved = decoded.saved_accounts {
            savedGoogleAccounts = saved
        }
    }

    func refreshSavedGoogleAccountsList() async {
        let out = await runBridgeCommand(["auth_list"], installIfMissing: false, timeoutSeconds: 20)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            return
        }
        syncSavedGoogleAccounts(from: decoded)
    }

    func refreshOfficialColabAccountUsage(userInitiated: Bool = false) async {
        refreshLocalHFTokenDetection()
        let out = await runBridgeCommand(["auth_status"], installIfMissing: false, timeoutSeconds: 45)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            if userInitiated {
                statusMessage = L(
                    "刷新 Google 账号额度失败：无法解析本地桥接响应。",
                    "Failed to refresh Google account usage: invalid bridge response."
                )
            }
            return
        }
        syncSavedGoogleAccounts(from: decoded)
        if decoded.saved_accounts == nil {
            await refreshSavedGoogleAccountsList()
        }
        if decoded.ok == false {
            let err = decoded.error ?? L("查询 Colab 账户额度失败", "Failed to query Colab account usage")
            liveConsoleLines.append("[Colab-CLI] \(err)")
            if userInitiated {
                statusMessage = L("刷新账户额度失败: \(err)", "Failed to refresh account usage: \(err)")
            }
            return
        }
        if let logged = decoded.logged_in {
            cliLoggedIn = logged
        }
        if let em = decoded.email, !em.isEmpty {
            accountEmail = em
        } else if !cliLoggedIn {
            accountEmail = ""
        }
        if !cliLoggedIn {
            officialCUBalance = nil
            totalBudgetCU = 0.0
            activeCloudSessions = []
        }
        applyBridgeSessionSync(decoded, allowPruneManaged: true)
        if let count = decoded.active_assignments,
           count == 0 && !isConnected && (!loadedModelsDetail.isEmpty || vramTotalGB > 0) {
            resetStaleRemoteRuntimeState(
                reason: L(
                    "云端 Colab 实例当前未运行，已自动清理历史显存状态；点击左侧「唤醒实例并部署」即可启动。",
                    "No active cloud Colab runtime detected; cleared stale VRAM state. Click 'Wake & Deploy' on the left to launch."
                ),
                refreshUsage: false
            )
        }
        if userInitiated && cliLoggedIn {
            let balText = officialCUBalance.map { "\(String(format: "%.2f", $0)) CU" } ?? "-- CU"
            statusMessage = L(
                "已同步账户额度：\(balText)（运行中实例 \(activeVMCount) 台）",
                "Synced account usage: \(balText) (\(activeVMCount) active runtime(s))"
            )
        }
    }

    func startGoogleOAuthLogin(switchingAccount: Bool = false) async {
        let out = await runBridgeCommand(["auth_url"], installIfMissing: true)
        guard let data = out.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let authURLStr = json["auth_url"] as? String,
              let url = URL(string: authURLStr) else {
            if !statusMessage.contains("初始化") && !statusMessage.contains("Initializ") && !statusMessage.contains("Python") {
                statusMessage = L("获取 Google 授权链接失败", "Failed to obtain Google OAuth authorization URL")
            }
            return
        }
        oauthCodeText = ""
        showOAuthCodeInput = true
        NSWorkspace.shared.open(url)
        statusMessage = switchingAccount
            ? L("已在浏览器打开 Google 账号选择页，请选择新账号授权并粘贴授权码（点取消可保留原账号）。", "Opened Google account chooser in browser. Authorize a new account and paste the code (Cancel keeps current account).")
            : L("已在浏览器打开 Google 授权页，请允许访问后粘贴授权码。", "Opened Google authorization page in browser. Grant access and paste the auth code.")
    }

    func logoutGoogleAccount() async {
        stopActiveWakeProcess()
        isWakingColab = false
        stopKeepaliveDaemon()
        stopSSHForward()
        stopAllLocalCanvasProxies()
        let out = await runBridgeCommand(["auth_logout"], installIfMissing: false, timeoutSeconds: 30)
        if let data = out.data(using: .utf8),
           let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) {
            syncSavedGoogleAccounts(from: decoded)
            if decoded.saved_accounts == nil {
                await refreshSavedGoogleAccountsList()
            }
        } else {
            await refreshSavedGoogleAccountsList()
        }
        cliLoggedIn = false
        accountEmail = ""
        showOAuthCodeInput = false
        oauthCodeText = ""
        officialCUBalance = nil
        totalBudgetCU = 0.0
        sessionCUUsed = 0.0
        officialBurnRate = nil
        activeVMCount = 0
        clearAllMultiCardStateAndURL()
        resetStaleRemoteRuntimeState(
            reason: L(
                "已退出当前 Google 账号绑定；可点击左侧「绑定」快捷切回已记住账号或登录新账号。",
                "Signed out of current Google account. Click 'Bind' on the left to pick a saved account or sign in."
            ),
            alwaysShowReason: true,
            refreshUsage: false,
            stopAllProxies: true
        )
    }

    func switchSavedGoogleAccount(_ email: String) async {
        let targetEmail = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !targetEmail.isEmpty, !isSwitchingGoogleAccount else { return }
        if cliLoggedIn && accountEmail.caseInsensitiveCompare(targetEmail) == .orderedSame {
            await refreshOfficialColabAccountUsage(userInitiated: true)
            return
        }

        isSwitchingGoogleAccount = true
        defer { isSwitchingGoogleAccount = false }

        stopActiveWakeProcess()
        isWakingColab = false
        stopKeepaliveDaemon()
        stopSSHForward()
        stopAllLocalCanvasProxies()
        clearAllMultiCardStateAndURL()
        resetStaleRemoteRuntimeState(
            reason: L(
                "正在切换 Google 账号 (\(displaySavedAccountLabel(targetEmail)))...",
                "Switching Google account (\(displaySavedAccountLabel(targetEmail)))..."
            ),
            alwaysShowReason: true,
            refreshUsage: false,
            stopAllProxies: true
        )

        let out = await runBridgeCommand(["auth_switch", targetEmail], installIfMissing: false, timeoutSeconds: 45)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            statusMessage = L(
                "切换 Google 账号失败：无法解析本地桥接响应。",
                "Failed to switch Google account: invalid bridge response."
            )
            await refreshOfficialColabAccountUsage()
            return
        }

        syncSavedGoogleAccounts(from: decoded)

        if decoded.needs_reauth == true {
            cliLoggedIn = false
            accountEmail = ""
            officialCUBalance = nil
            totalBudgetCU = 0.0
            officialBurnRate = nil
            activeVMCount = 0
            activeCloudSessions = []
            statusMessage = L(
                "账号 \(displaySavedAccountLabel(targetEmail)) 的登录授权已过期，请在浏览器重新授权。",
                "Session for \(displaySavedAccountLabel(targetEmail)) expired. Please re-authorize in browser."
            )
            await startGoogleOAuthLogin(switchingAccount: true)
            return
        }

        if decoded.ok != false && decoded.logged_in == true {
            let newEmail = decoded.email?.isEmpty == false ? decoded.email! : targetEmail
            cliLoggedIn = true
            accountEmail = newEmail
            showOAuthCodeInput = false
            oauthCodeText = ""
            if decoded.paid_balance == nil {
                totalBudgetCU = 0.0
            }
            applyBridgeSessionSync(decoded, allowPruneManaged: true)
            let balText = decoded.paid_balance.map { "\(String(format: "%.2f", $0)) CU" } ?? "-- CU"
            statusMessage = L(
                "已切换至 \(displaySavedAccountLabel(newEmail))！可用额度: \(balText)（运行中实例 \(activeVMCount) 台）",
                "Switched to \(displaySavedAccountLabel(newEmail))! Balance: \(balText) (\(activeVMCount) active runtime(s))"
            )
            return
        }

        let err = decoded.error ?? decoded.message ?? L("切换账号失败", "Account switch failed")
        statusMessage = L("切换 Google 账号失败: \(err)", "Failed to switch Google account: \(err)")
        await refreshOfficialColabAccountUsage()
    }

    func removeSavedGoogleAccount(_ email: String) async {
        let targetEmail = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !targetEmail.isEmpty, !isSwitchingGoogleAccount else { return }

        isSwitchingGoogleAccount = true
        defer { isSwitchingGoogleAccount = false }

        let wasActive = cliLoggedIn && accountEmail.caseInsensitiveCompare(targetEmail) == .orderedSame
        let out = await runBridgeCommand(["auth_remove", targetEmail], installIfMissing: false, timeoutSeconds: 30)
        if let data = out.data(using: .utf8),
           let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) {
            syncSavedGoogleAccounts(from: decoded)
            if wasActive || decoded.logged_in == false {
                stopActiveWakeProcess()
                isWakingColab = false
                stopKeepaliveDaemon()
                stopSSHForward()
                stopAllLocalCanvasProxies()
                cliLoggedIn = false
                accountEmail = ""
                showOAuthCodeInput = false
                oauthCodeText = ""
                officialCUBalance = nil
                totalBudgetCU = 0.0
                sessionCUUsed = 0.0
                officialBurnRate = nil
                activeVMCount = 0
                clearAllMultiCardStateAndURL()
                resetStaleRemoteRuntimeState(
                    reason: L(
                        "已忘记并退出账号 \(displaySavedAccountLabel(targetEmail))。",
                        "Forgot and signed out of \(displaySavedAccountLabel(targetEmail))."
                    ),
                    alwaysShowReason: true,
                    refreshUsage: false,
                    stopAllProxies: true
                )
            } else {
                statusMessage = L(
                    "已从记住列表移除账号 \(displaySavedAccountLabel(targetEmail))。",
                    "Forgot saved account \(displaySavedAccountLabel(targetEmail))."
                )
            }
        } else {
            await refreshSavedGoogleAccountsList()
        }
    }

    func submitGoogleOAuthCode() async {
        let code = oauthCodeText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !code.isEmpty else { return }
        let prevEmail = accountEmail
        let wasLoggedIn = cliLoggedIn
        statusMessage = L("正在验证授权码并同步账户余额...", "Verifying authorization code & syncing CU balance...")
        let out = await runBridgeCommand(["auth_code", code], installIfMissing: true, timeoutSeconds: 45)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            statusMessage = L("授权验证失败，请重试。", "Authorization verification failed. Please try again.")
            return
        }
        syncSavedGoogleAccounts(from: decoded)
        if decoded.logged_in == true {
            let newEmail = decoded.email ?? ""
            if wasLoggedIn && (prevEmail != newEmail || !colabServerURL.isEmpty) {
                stopSSHForward()
                stopAllLocalCanvasProxies()
                clearAllMultiCardStateAndURL()
                resetStaleRemoteRuntimeState(reason: "", refreshUsage: false, stopAllProxies: true)
            }
            cliLoggedIn = true
            accountEmail = newEmail
            showOAuthCodeInput = false
            oauthCodeText = ""
            if decoded.paid_balance == nil {
                totalBudgetCU = 0.0
            }
            applyBridgeSessionSync(decoded, allowPruneManaged: true)
            if decoded.saved_accounts == nil {
                await refreshSavedGoogleAccountsList()
            }
            let emailTag = newEmail.isEmpty ? "" : " (\(displayAccountLabel))"
            let balText = decoded.paid_balance.map { "\(String(format: "%.2f", $0)) CU" } ?? "-- CU"
            statusMessage = L(
                "Google 账号绑定成功\(emailTag)！可用额度: \(balText)",
                "Google account bound\(emailTag)! Available balance: \(balText)"
            )
        } else {
            statusMessage = L(
                "授权码无效: \(decoded.error ?? "请重新获取")",
                "Invalid authorization code: \(decoded.error ?? "please generate a new code")"
            )
        }
    }

    func stopActiveWakeProcess() {
        activeWakeToken = UUID()
        if let proc = activeWakeProcess, proc.isRunning {
            proc.terminate()
        }
        activeWakeProcess = nil
    }

    func handleWakeOutputLine(_ line: String, gpu: String, password: String) {
        if line.hasPrefix("WAKE_META:") {
            let jsonStr = String(line.dropFirst("WAKE_META:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if let data = jsonStr.data(using: .utf8),
               let meta = try? JSONDecoder().decode(WakeMetaPayload.self, from: data) {
                let ep = (meta.endpoint ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                if !ep.isEmpty {
                    let resolvedChoice: String = {
                        if let gc = meta.gpu_choice, !gc.isEmpty, let spec = ColabGPUSpec.spec(for: gc) {
                            return spec.id
                        }
                        if let acc = meta.accelerator, !acc.isEmpty,
                           let spec = ColabGPUSpec.spec(forAccelerator: acc, shape: meta.shape) {
                            return spec.id
                        }
                        return ColabGPUSpec.normalizeChoice(gpu)
                    }()
                    let resolvedDisplay: String = {
                        if let dn = meta.display_name, !dn.isEmpty {
                            return stripEmoji(dn)
                        }
                        return ColabGPUSpec.spec(for: resolvedChoice)?.shortName ?? resolvedChoice
                    }()
                    wakeCapturedEndpoint = ep
                    wakeCapturedGPUChoice = resolvedChoice
                    wakeCapturedDisplayName = resolvedDisplay
                    if selectedInstanceEndpoint != ep {
                        switchToPendingWakeEndpoint(ep, displayName: resolvedDisplay)
                    } else {
                        gpuName = resolvedDisplay
                    }
                    self.liveConsoleLines.append(L(
                        "已锁定目标云端实例: \(resolvedDisplay) (#\(String(ep.suffix(6))))",
                        "Locked target cloud instance: \(resolvedDisplay) (#\(String(ep.suffix(6))))"
                    ))
                    if !wakeNotifiedAllocatedThisRun && !wakeIsAttachingExistingThisRun {
                        wakeNotifiedAllocatedThisRun = true
                        EasyColabNotificationManager.shared.notifyGPUAllocated(
                            gpuDisplayName: resolvedDisplay,
                            endpoint: ep,
                            round: isAutoFallbackWake ? autoWakeRound : nil
                        )
                    }
                }
            }
        } else if line.hasPrefix("WAKE_URL:") {
            let url = String(line.dropFirst("WAKE_URL:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            let normURL = Self.normalizeServerURL(url)
            let effectiveEp = (wakeCapturedEndpoint ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let finalChoice = wakeCapturedGPUChoice ?? ColabGPUSpec.normalizeChoice(gpu)
            let finalDisplay = wakeCapturedDisplayName ?? (ColabGPUSpec.spec(for: finalChoice)?.shortName ?? finalChoice)

            isSwitchingActiveCard = true
            if !effectiveEp.isEmpty {
                if selectedInstanceEndpoint != effectiveEp {
                    switchToPendingWakeEndpoint(effectiveEp, displayName: finalDisplay)
                }
                let existingCreatedAt = managedCardsByEndpoint[effectiveEp]?.createdAt ?? Date()
                managedCardsByEndpoint[effectiveEp] = ManagedCardConnection(
                    endpoint: effectiveEp,
                    serverURL: url,
                    adminPassword: password,
                    gpuChoice: finalChoice,
                    displayName: finalDisplay,
                    comfyPublicURL: "",
                    createdAt: existingCreatedAt
                )
                persistManagedCards()
                selectedInstanceEndpoint = effectiveEp
                if !activeCloudSessions.contains(where: { $0.endpoint == effectiveEp }) {
                    let spec = ColabGPUSpec.spec(for: finalChoice)
                    activeCloudSessions.append(BridgeSessionItem(
                        name: effectiveEp,
                        endpoint: effectiveEp,
                        accelerator: spec?.accelerator ?? finalChoice,
                        variant: "GPU",
                        shape: nil,
                        gpu_choice: finalChoice,
                        display_name: finalDisplay,
                        estimated_cu_hourly: spec?.estimatedCUHourly,
                        display_cu_hourly: spec?.estimatedCUHourly,
                        is_rate_estimated: true
                    ))
                }
            }
            if !normURL.isEmpty {
                var passwords = UserDefaults.standard.dictionary(forKey: "adminPasswordsByURL") as? [String: String] ?? [:]
                passwords[normURL] = password
                UserDefaults.standard.set(passwords, forKey: "adminPasswordsByURL")
            }
            self.colabServerURL = url
            self.adminPassword = password
            isSwitchingActiveCard = false

            self.remoteApiKeySynced = false
            self.remoteIdleSynced = false
            self.remoteContextSynced = false
            self.remoteComfyProfileSynced = false
            self.isSwitchingComfyProfile = false
            self.localComfySwitchGeneration += 1
            self.remoteComfySwitching = false
            self.remoteSwitchTargetProfile = ""
            self.clearPendingComfyStart(bumpGeneration: true)
            self.lastRemoteSwitchSeq = 0
            self.lastRemoteStatusSeq = 0
            self.lastRemoteActiveProfile = nil
            self.lastSyncedRemotePrewarmGroups = nil
            self.remoteSimpAIMainPort = 28186
            self.remoteSimpAIComfyPort = 8187
            self.remoteForgeNeoPort = 27861
            self.consecutiveStatusFailures = 0
            self.syncActiveLocalCanvasProxyPort()
            self.wakeObtainedURLThisRun = true
            self.liveConsoleLines.append(L(
                "成功获取云端隧道地址: \(self.maskedURLDisplay(url))",
                "Obtained public tunnel URL: \(self.maskedURLDisplay(url))"
            ))
            self.statusMessage = L(
                "云端 \(finalDisplay) 实例已唤醒就绪，正在同步模型状态...",
                "Cloud \(finalDisplay) instance is ready. Syncing model status..."
            )
        } else if line.hasPrefix("WAKE_ERROR:") {
            let errBody = String(line.dropFirst("WAKE_ERROR:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            let displayErr = errBody.isEmpty ? line : errBody
            self.wakeReceivedErrorThisRun = true
            self.liveConsoleLines.append(displayErr)
            self.statusMessage = L("唤醒失败: \(displayErr)", "Wake failed: \(displayErr)")
        } else if line.hasPrefix("WAKE_ROUND:") {
            let rawRound = String(line.dropFirst("WAKE_ROUND:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if let round = Int(rawRound), round > 0 {
                self.autoWakeRound = round
            }
        } else if line.hasPrefix("WAKE_DRIVE_AUTH_URL:") {
            let authURLStr = String(line.dropFirst("WAKE_DRIVE_AUTH_URL:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if (authURLStr.hasPrefix("https://accounts.google.com/") || authURLStr.hasPrefix("https://colab.research.google.com/")),
               let authURL = URL(string: authURLStr) {
                NSWorkspace.shared.open(authURL)
                self.liveConsoleLines.append(L(
                    "已弹出 Google Drive 原生挂载授权页面，请在浏览器中点击“允许”...",
                    "Opened Google Drive native mount authorization in browser. Please click Allow..."
                ))
                self.statusMessage = L(
                    "请在弹出的浏览器窗口中点击“允许”挂载 Google Drive，授权后将自动继续...",
                    "Please click Allow in the opened browser window to mount Google Drive; wake will continue automatically..."
                )
            }
        } else if line.hasPrefix("WAKE_LOG:") {
            let clean = String(line.dropFirst("WAKE_LOG:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !clean.isEmpty {
                self.liveConsoleLines.append(clean)
                self.statusMessage = clean
            }
        } else if !line.hasPrefix("[colab]") && !line.contains("Assignment request failed") && !line.contains("urllib3") {
            self.liveConsoleLines.append(line)
        }
    }

    func cancelActiveWake() {
        stopActiveWakeProcess()
        isWakingColab = false
        isAutoFallbackWake = false
        autoWakeRound = 0
        let msg = L("已停止当前显卡唤醒申请。", "Stopped active GPU wake request.")
        statusMessage = msg
        liveConsoleLines.append("[Colab-CLI] \(msg)")
    }

    func wakeColabAutoByPriority() async {
        let order = enabledGPUSpecs.map(\.id)
        guard !order.isEmpty else {
            statusMessage = L("请先在排序面板开启至少一张显卡。", "Please enable at least one GPU in the priority list first.")
            return
        }
        await wakeColabHeadless(newInstance: true, attachEndpoint: nil, autoFallbackOrder: order)
    }

    func wakeColabHeadless(
        newInstance: Bool = true,
        attachEndpoint: String? = nil,
        autoFallbackOrder: [String]? = nil
    ) async {
        guard !isWakingColab, !isDisconnecting else { return }
        guard cliLoggedIn else {
            statusMessage = L("请先绑定 Google 账号后再使用免网页一键唤醒。", "Please bind your Google account before using headless 1-click wake.")
            return
        }

        // 先保存旧卡运行期快照（绝不关闭 keepaliveDaemon 或其他卡的本地代理）
        if let prevEp = currentManagedOrSelectedEndpoint() {
            saveCurrentCardSnapshot(forEndpoint: prevEp)
        }

        stopActiveWakeProcess()
        let wakeToken = UUID()
        activeWakeToken = wakeToken
        consecutiveStatusFailures = 0
        wakeObtainedURLThisRun = false
        wakeReceivedErrorThisRun = false
        wakeNotifiedAllocatedThisRun = false
        wakeIsAttachingExistingThisRun = (attachEndpoint?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
        consecutiveIdleZeroTicks = 0
        idleAutoReleaseInFlight = false
        resetSSHForwardCooldown()
        if !wakeIsAttachingExistingThisRun {
            EasyColabNotificationManager.shared.ensureAuthorizationRequested()
        }

        let cleanAttach = attachEndpoint?.trimmingCharacters(in: .whitespacesAndNewlines)
        let targetAttachEndpoint = (cleanAttach?.isEmpty == false) ? cleanAttach! : nil
        let attachedSession = targetAttachEndpoint.flatMap { ep in
            activeCloudSessions.first(where: { $0.endpoint == ep })
        }
        let cleanedOrder = (autoFallbackOrder ?? []).compactMap { raw -> String? in
            let norm = ColabGPUSpec.normalizeChoice(raw)
            return ColabGPUSpec.spec(for: norm)?.id
        }
        let isAutoOrder = (targetAttachEndpoint == nil) && !cleanedOrder.isEmpty
        let normalizedWakeChoice = ColabGPUSpec.normalizeChoice(wakeGPUChoice)
        if wakeGPUChoice != normalizedWakeChoice {
            wakeGPUChoice = normalizedWakeChoice
        }
        let effectiveGPU = targetAttachEndpoint != nil
            ? (attachedSession?.resolvedGPUChoice ?? normalizedWakeChoice)
            : (isAutoOrder ? cleanedOrder[0] : normalizedWakeChoice)
        let effectiveDisplay = attachedSession?.resolvedDisplayName
            ?? ColabGPUSpec.spec(for: effectiveGPU)?.shortName
            ?? effectiveGPU

        wakeCapturedEndpoint = targetAttachEndpoint
        wakeCapturedGPUChoice = targetAttachEndpoint != nil ? effectiveGPU : nil
        wakeCapturedDisplayName = targetAttachEndpoint != nil ? effectiveDisplay : nil

        isAutoFallbackWake = isAutoOrder
        autoWakeRound = isAutoOrder ? 1 : 0
        isWakingColab = true
        if let targetEp = targetAttachEndpoint {
            let tag = String(targetEp.suffix(6))
            statusMessage = L(
                "正在接入/热重载云端实例 \(effectiveDisplay) (#\(tag))...",
                "Attaching / hot-reloading cloud runtime \(effectiveDisplay) (#\(tag))..."
            )
            liveConsoleLines = [L(
                "[Colab-CLI] 正在接入并热重载云端实例 \(effectiveDisplay) (\(targetEp))...",
                "[Colab-CLI] Attaching & hot-reloading cloud runtime \(effectiveDisplay) (\(targetEp))..."
            )]
        } else if isAutoOrder {
            let chainNames = cleanedOrder.compactMap { ColabGPUSpec.spec(for: $0)?.compactShortName }.joined(separator: " → ")
            statusMessage = L(
                "正在按优先级持续自动申请显卡：\(chainNames)（未分到将自动循环重试，点「停止」可随时取消）...",
                "Continuously requesting GPU by priority: \(chainNames) (auto-retrying until allocated or stopped)..."
            )
            liveConsoleLines = [L(
                "[Colab-CLI] 启动持续自动按序申请（\(chainNames)）...",
                "[Colab-CLI] Starting continuous priority auto-request (\(chainNames))..."
            )]
        } else {
            statusMessage = L(
                "正在通过 Google Colab API 后台分配 \(effectiveDisplay) 实例并部署多模型引擎...",
                "Provisioning \(effectiveDisplay) runtime via Google Colab API & deploying multi-model engine..."
            )
            liveConsoleLines = [L(
                "[Colab-CLI] 正在启动免网页一键唤醒流程 (\(effectiveDisplay))...",
                "[Colab-CLI] Starting headless 1-click wake (\(effectiveDisplay))..."
            )]
        }

        guard let pyBin = await ensureBridgePythonBin(installIfMissing: true) else {
            if activeWakeToken == wakeToken {
                isWakingColab = false
                isAutoFallbackWake = false
                autoWakeRound = 0
            }
            return
        }
        guard activeWakeToken == wakeToken else {
            isWakingColab = false
            isAutoFallbackWake = false
            autoWakeRound = 0
            return
        }
        let script = self.bridgeScript
        let gpu = effectiveGPU
        let password = UUID().uuidString + UUID().uuidString
        let idleMin = self.idleTimeoutMinutes
        let appPy = self.appPyPath
        let isAttachingExisting = (targetAttachEndpoint != nil)
        // 接入/重载已有云端实例时保留实例当前工作区，绝不强行 --autostart-comfy 覆盖为本机默认工作区
        let shouldAutoStartComfyOnWake = !isAttachingExisting && self.autoStartComfyOnWake && self.isComfyStudioSelected
        let shouldPrewarmComfyOnWake = !isAttachingExisting && self.prewarmComfyModelsOnStart
        let targetComfyProfile = Self.normalizeComfyWorkspaceProfile(self.comfyWorkspaceProfile)
        let selectedPrewarmGroups = self.orderedAllInOnePrewarmGroups
        let prewarmGroupsCSV = selectedPrewarmGroups.isEmpty ? "none" : selectedPrewarmGroups.joined(separator: ",")
        let passPrewarmGroups = (targetComfyProfile == "allinone" && shouldPrewarmComfyOnWake)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        var wakeEnv: [String: String] = [
            "EASYCOLAB_ADMIN_PASSWORD": password,
            "EASYCOLAB_IDLE_TIMEOUT_MINUTES": "\(idleMin)",
            "EASYCOLAB_AUTOSTART_COMFY_PROFILE": shouldAutoStartComfyOnWake ? targetComfyProfile : "",
            "EASYCOLAB_PREWARM_MODEL": shouldPrewarmComfyOnWake ? "1" : "0",
            "EASYCOLAB_HF_TOKEN": hfToken,
            "EASYCOLAB_HF_MODEL_REPO": comfyHFModelRepo,
            "EASYCOLAB_DRIVE_AUTH_OPENED_BY_APP": "1"
        ]
        if passPrewarmGroups {
            wakeEnv["EASYCOLAB_PREWARM_GROUPS"] = prewarmGroupsCSV
        }
        proc.environment = ProcessInfo.processInfo.environment.merging(wakeEnv) { _, new in new }
        var wakeArgs = [script, "wake", "--gpu", gpu, "--app-py", appPy]
        if let targetEp = targetAttachEndpoint {
            wakeArgs.append(contentsOf: ["--endpoint", targetEp, "--keep-existing"])
        } else {
            if isAutoOrder {
                wakeArgs.append(contentsOf: ["--gpu-order", cleanedOrder.joined(separator: ","), "--continuous-queue"])
            }
            if newInstance || isAutoOrder {
                wakeArgs.append(contentsOf: ["--new-instance", "--keep-existing"])
            }
        }
        if shouldAutoStartComfyOnWake {
            wakeArgs.append(contentsOf: ["--autostart-comfy", targetComfyProfile])
        }
        if shouldPrewarmComfyOnWake {
            wakeArgs.append("--prewarm-model")
        }
        if passPrewarmGroups {
            wakeArgs.append(contentsOf: ["--prewarm-groups", prewarmGroupsCSV])
        }
        proc.arguments = wakeArgs
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        self.activeWakeProcess = proc

        let lineBuffer = KeepalivePipeLineBuffer()

        let (exitCode, launchFailed) = await withCheckedContinuation { (continuation: CheckedContinuation<(Int32, Bool), Never>) in
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
                    let data = handle.availableData
                    guard !data.isEmpty else { return }
                    let lines = lineBuffer.appendAndExtractLines(data)
                    guard !lines.isEmpty else { return }
                    Task { @MainActor [weak self] in
                        guard let self, self.activeWakeToken == wakeToken else { return }
                        for line in lines {
                            self.handleWakeOutputLine(line, gpu: gpu, password: password)
                        }
                    }
                }

                var didFailLaunch = false
                var status: Int32 = -1
                do {
                    try proc.run()
                    proc.waitUntilExit()
                    status = proc.terminationStatus
                } catch {
                    didFailLaunch = true
                    Task { @MainActor [weak self] in
                        guard let self, self.activeWakeToken == wakeToken else { return }
                        self.statusMessage = L(
                            "启动唤醒进程失败: \(error.localizedDescription)",
                            "Failed to launch wake process: \(error.localizedDescription)"
                        )
                    }
                }
                pipe.fileHandleForReading.readabilityHandler = nil
                let tailData = pipe.fileHandleForReading.readDataToEndOfFile()
                var finalLines = lineBuffer.appendAndExtractLines(tailData)
                if let rem = lineBuffer.flushRemainingLine() {
                    finalLines.append(rem)
                }
                let capturedFinal = finalLines
                let capturedStatus = status
                let capturedFail = didFailLaunch
                Task { @MainActor [weak self] in
                    if let self, self.activeWakeToken == wakeToken {
                        for line in capturedFinal {
                            self.handleWakeOutputLine(line, gpu: gpu, password: password)
                        }
                    }
                    continuation.resume(returning: (capturedStatus, capturedFail))
                }
            }
        }

        if self.activeWakeProcess === proc {
            self.activeWakeProcess = nil
        }
        isWakingColab = false
        isAutoFallbackWake = false
        autoWakeRound = 0
        guard activeWakeToken == wakeToken else { return }

        if !wakeObtainedURLThisRun && !wakeReceivedErrorThisRun && !launchFailed {
            let errMsg = exitCode != 0
                ? L(
                    "唤醒进程异常退出 (退出码 \(exitCode))，未能获取云端隧道地址；请查看右侧日志。",
                    "Wake process exited with code \(exitCode) before obtaining a tunnel URL; check Run Logs."
                )
                : L(
                    "唤醒流程已结束但未获取到云端隧道地址，请查看右侧日志后重试。",
                    "Wake finished without obtaining a cloud tunnel URL; check Run Logs and retry."
                )
            liveConsoleLines.append("[Colab-CLI] ERROR: \(errMsg)")
            statusMessage = errMsg
        }

        await refreshOfficialColabAccountUsage()
        guard activeWakeToken == wakeToken else { return }

        let wokeBase = normalizedBaseURL
        if wakeObtainedURLThisRun && !wokeBase.isEmpty {
            await checkColabStatus()
            guard activeWakeToken == wakeToken, isConnected, normalizedBaseURL == wokeBase else { return }
            if keepaliveDaemonProcess?.isRunning == true {
                stopKeepaliveDaemon()
            }
            await ensureKeepaliveDaemonRunning()
            guard activeWakeToken == wakeToken, normalizedBaseURL == wokeBase else { return }
            if (shouldAutoStartComfyOnWake || (isAttachingExisting && (self.comfyStarting || self.remoteComfySwitching))) && isComfyStudioSelected {
                Task { @MainActor [weak self] in
                    guard let self,
                          self.activeWakeToken == wakeToken,
                          self.normalizedBaseURL == wokeBase,
                          self.isComfyStudioSelected else { return }
                    if shouldAutoStartComfyOnWake && !self.comfyRunning && !self.comfyStarting && !self.isComfyWorkspaceSwitching {
                        let lowerMsg = self.comfyStatusMessage.lowercased()
                        let alreadyReportedBootFailure = lowerMsg.contains("失败")
                            || lowerMsg.contains("错误")
                            || lowerMsg.contains("超时")
                            || lowerMsg.contains("端口漂移")
                            || lowerMsg.contains("failed")
                            || lowerMsg.contains("error")
                            || lowerMsg.contains("timeout")
                        if !alreadyReportedBootFailure {
                            await self.startRemoteComfyUI(forceRestart: false, autoOpenBrowser: false)
                        }
                    } else if self.comfyStarting || (self.remoteComfySwitching && !self.isSwitchingComfyProfile) {
                        let preLoopStatus = self.statusMessage
                        let rawWakeTarget = (self.remoteComfySwitching && !self.remoteSwitchTargetProfile.isEmpty)
                            ? self.remoteSwitchTargetProfile
                            : self.comfyWorkspaceProfile
                        let wakeProfile = Self.normalizeComfyWorkspaceProfile(rawWakeTarget)
                        let maxWakePollIterations = (wakeProfile == "simpai") ? 600 : 320
                        for _ in 0..<maxWakePollIterations {
                            try? await Task.sleep(nanoseconds: 1_200_000_000)
                            guard self.isConnected,
                                  self.activeWakeToken == wakeToken,
                                  self.normalizedBaseURL == wokeBase,
                                  !self.isSwitchingAwayFromProfile(wakeProfile),
                                  Self.normalizeComfyWorkspaceProfile(self.comfyWorkspaceProfile) == wakeProfile else { break }
                            await self.checkColabStatus(silent: true)
                            guard self.activeWakeToken == wakeToken,
                                  self.normalizedBaseURL == wokeBase,
                                  !self.isSwitchingAwayFromProfile(wakeProfile),
                                  Self.normalizeComfyWorkspaceProfile(self.comfyWorkspaceProfile) == wakeProfile else { break }
                            let userBusyElsewhere = self.isGenerating || self.isDownloadingWeights || self.isLoadingModel
                                || self.comfyDownloadingWeight || !self.comfyInstallingPackId.isEmpty || self.comfySyncingDrive
                            let confirmedActiveProfile = self.lastRemoteActiveProfile.map {
                                Self.normalizeComfyWorkspaceProfile($0) == wakeProfile
                            } ?? true
                            if !self.remoteComfySwitching && self.comfyRunning && !self.comfyPublicURL.isEmpty && !self.comfyStarting && confirmedActiveProfile {
                                if !userBusyElsewhere && self.statusMessage == preLoopStatus {
                                    self.statusMessage = (wakeProfile == "simpai")
                                        ? L(
                                            "SimpAI 全能工作台已开机自启就绪，可直接点击打开主界面或无限画布。",
                                            "SimpAI Studio auto-started and ready — open Main UI or Infinite Canvas."
                                        )
                                        : L(
                                            "ComfyUI 已开机自启就绪，可直接在浏览器打开全屏画布。",
                                            "ComfyUI auto-started and ready — click to open the fullscreen canvas."
                                        )
                                }
                                break
                            }
                            if !self.remoteComfySwitching && !self.comfyStarting && !self.comfyRunning {
                                if !self.comfyStatusMessage.isEmpty && !userBusyElsewhere {
                                    self.statusMessage = self.comfyStatusMessage
                                }
                                break
                            }
                        }
                    }
                }
            }
        }
    }

    func stopKeepaliveDaemon() {
        keepaliveDaemonStdoutPipe?.fileHandleForReading.readabilityHandler = nil
        try? keepaliveDaemonStdinPipe?.fileHandleForWriting.close()
        if let proc = keepaliveDaemonProcess, proc.isRunning {
            proc.terminate()
        }
        keepaliveDaemonProcess = nil
        keepaliveDaemonStdinPipe = nil
        keepaliveDaemonStdoutPipe = nil
        keepaliveProxyWSConnected = false
    }

    func handleKeepaliveDaemonPayloadLine(_ jsonLine: String) {
        guard let data = jsonLine.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            return
        }
        if let logged = decoded.logged_in {
            cliLoggedIn = logged
        }
        if let wsConn = decoded.ws_connected {
            keepaliveProxyWSConnected = wsConn
        }
        applyBridgeSessionSync(decoded, allowPruneManaged: false)
    }

    func ensureKeepaliveDaemonRunning() async {
        let hasActiveWork = isConnected || !managedCardsByEndpoint.isEmpty || !activeCloudSessions.isEmpty
        guard cliLoggedIn, hasActiveWork, !isWakingColab else { return }
        if let existing = keepaliveDaemonProcess, existing.isRunning {
            return
        }
        guard !isStartingKeepaliveDaemon else { return }
        isStartingKeepaliveDaemon = true
        defer { isStartingKeepaliveDaemon = false }

        guard let pyBin = await ensureBridgePythonBin(installIfMissing: false) else { return }
        let stillActive = isConnected || !managedCardsByEndpoint.isEmpty || !activeCloudSessions.isEmpty
        guard cliLoggedIn, stillActive, !isWakingColab else { return }
        if let existing = keepaliveDaemonProcess, existing.isRunning {
            return
        }

        stopKeepaliveDaemon()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        proc.arguments = [self.bridgeScript, "keepalive_daemon"]
        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = FileHandle.nullDevice

        let lineBuffer = KeepalivePipeLineBuffer()

        stdoutPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else { return }
            let completeLines = lineBuffer.appendAndExtractPayloads(chunk)

            if !completeLines.isEmpty {
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    for payload in completeLines {
                        self.handleKeepaliveDaemonPayloadLine(payload)
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] exitedProc in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.keepaliveDaemonProcess === exitedProc {
                    self.keepaliveDaemonStdoutPipe?.fileHandleForReading.readabilityHandler = nil
                    try? self.keepaliveDaemonStdinPipe?.fileHandleForWriting.close()
                    self.keepaliveDaemonProcess = nil
                    self.keepaliveDaemonStdinPipe = nil
                    self.keepaliveDaemonStdoutPipe = nil
                    self.keepaliveProxyWSConnected = false
                }
            }
        }

        do {
            try proc.run()
            self.keepaliveDaemonProcess = proc
            self.keepaliveDaemonStdinPipe = stdinPipe
            self.keepaliveDaemonStdoutPipe = stdoutPipe
        } catch {
            stdoutPipe.fileHandleForReading.readabilityHandler = nil
            try? stdinPipe.fileHandleForWriting.close()
        }
    }

    func handleClientIdleAutoRelease() async {
        defer {
            idleAutoReleaseInFlight = false
            consecutiveIdleZeroTicks = 0
        }
        let timeoutMinutes = idleTimeoutMinutes
        if activeCloudSessions.count <= 1 {
            stopKeepaliveDaemon()
        }

        let targetSession: BridgeSessionItem? = {
            if let ep = currentManagedOrSelectedEndpoint() {
                if let matched = activeCloudSessions.first(where: { $0.endpoint == ep }) {
                    return matched
                }
                if let conn = managedCardsByEndpoint[ep] {
                    return BridgeSessionItem(
                        name: conn.endpoint,
                        endpoint: conn.endpoint,
                        accelerator: ColabGPUSpec.spec(for: conn.gpuChoice)?.accelerator ?? conn.gpuChoice,
                        variant: "GPU",
                        shape: nil,
                        gpu_choice: conn.gpuChoice,
                        display_name: conn.displayName,
                        estimated_cu_hourly: nil,
                        display_cu_hourly: nil,
                        is_rate_estimated: nil
                    )
                }
            }
            if activeCloudSessions.count == 1 {
                return activeCloudSessions.first
            }
            return nil
        }()

        if let session = targetSession, cliLoggedIn {
            await releaseSingleInstance(session)
        } else {
            await disconnectRemoteColab()
        }

        let msg = L(
            "已达闲置上限（\(timeoutMinutes) 分钟），已自动释放云端实例以节省额度。",
            "Idle timeout (\(timeoutMinutes)m) reached; cloud instance auto-released to save CU."
        )
        statusMessage = msg
        liveConsoleLines.append("[Idle-Guard] \(msg)")
    }

    func keepaliveColabRuntime() async {
        guard cliLoggedIn, !isWakingColab, !isDisconnecting else { return }
        if isConnected || !managedCardsByEndpoint.isEmpty {
            await ensureKeepaliveDaemonRunning()
            if keepaliveDaemonProcess?.isRunning == true {
                return
            }
        }
        let out = await runBridgeCommand(["keepalive"], timeoutSeconds: 45)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data),
              decoded.ok != false else {
            return
        }
        applyBridgeSessionSync(decoded, allowPruneManaged: false)
    }

    func startBackgroundTelemetryLoop() {
        heartbeatTask?.cancel()
        heartbeatTask = Task {
            if !normalizedBaseURL.isEmpty && !isWakingColab && !isDisconnecting {
                await checkColabStatus(silent: true)
            }
            var tick = 0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_500_000_000)
                tick += 1
                guard !isWakingColab && !isDisconnecting else { continue }
                if isConnected {
                    // 生成任务进行中由 pollColabJob 附带 telemetry 实时更新图表，仅每 15s 低频同步一次全局状态，避免争抢 Gradio 隧道
                    if !isGenerating || tick % 6 == 0 {
                        await checkColabStatus(silent: true)
                    }
                    if cliLoggedIn && !isWakingColab && !isDisconnecting && isConnected
                        && !idleAutoReleaseInFlight
                        && !(idleTimeoutMinutes > 0 && idleRemainingSeconds == 0 && consecutiveIdleZeroTicks >= 2) {
                        await ensureKeepaliveDaemonRunning()
                    }
                } else {
                    if keepaliveDaemonProcess != nil
                        && managedCardsByEndpoint.isEmpty
                        && activeCloudSessions.isEmpty
                        && activeVMCount == 0 {
                        stopKeepaliveDaemon()
                    }
                    if !normalizedBaseURL.isEmpty && tick % 4 == 0 {
                        await checkColabStatus(silent: true)
                    }
                }

                // 未连接云端实例时每 ~40s 低频刷新一次官方 CU 余额与活跃分配数；已连接时由常驻 keepalive_daemon 实时回传
                if tick % 16 == 0 && cliLoggedIn && !isWakingColab && !isDisconnecting && !isConnected {
                    await refreshOfficialColabAccountUsage()
                } else if tick % 24 == 0 && cliLoggedIn && !isWakingColab && !isDisconnecting && isConnected && keepaliveDaemonProcess?.isRunning != true {
                    await keepaliveColabRuntime()
                }
            }
        }
    }

    // MARK: - 本地历史媒体库（支持 MP4 视频与 PNG/JPG 图片，兼容旧目录）
    func refreshLocalMedia() {
        var allURLs: [URL] = []
        for dir in [localSaveDir] + legacySaveDirs {
            if let urls = try? FileManager.default.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: [.creationDateKey],
                options: [.skipsHiddenFiles]
            ) {
                allURLs.append(contentsOf: urls)
            }
        }

        let validExts: Set<String> = ["mp4", "png", "jpg", "jpeg", "webp"]
        var seenNames = Set<String>()
        let filtered = allURLs.filter { url in
            guard validExts.contains(url.pathExtension.lowercased()) else { return false }
            return seenNames.insert(url.lastPathComponent).inserted
        }
        let items: [LocalMediaItem] = filtered.compactMap { url in
            let attrs = try? FileManager.default.attributesOfItem(atPath: url.path)
            let date = (attrs?[.creationDate] as? Date) ?? Date.distantPast
            let ext = url.pathExtension.lowercased()
            let fname = url.lastPathComponent
            return LocalMediaItem(
                url: url,
                filename: fname,
                isImage: ext != "mp4",
                createdAt: date,
                elapsedSeconds: mediaElapsedMap[fname]
            )
        }.sorted(by: { $0.createdAt > $1.createdAt })

        self.localMediaItems = items
        if currentMediaURL == nil, let first = items.first {
            selectMedia(first.url)
        }
    }

    func selectMedia(_ url: URL) {
        currentMediaURL = url
        let ext = url.pathExtension.lowercased()
        if ext == "mp4" {
            currentPreviewImage = nil
            player = AVPlayer(url: url)
            player?.play()
        } else {
            player?.pause()
            player = nil
            currentPreviewImage = NSImage(contentsOf: url)
        }
    }

    func applyStatusResponse(_ decoded: ColabStatusResponse) {
        isConnected = true
        gpuName = decoded.gpu_name ?? "Colab GPU"
        vramFreeGB = decoded.vram_free_gb ?? 0.0
        vramTotalGB = decoded.vram_total_gb ?? 0.0
        vramUsedGB = decoded.vram_used_gb ?? 0.0
        ramTotalGB = decoded.ram_total_gb ?? ramTotalGB
        ramUsedGB = decoded.ram_used_gb ?? ramUsedGB
        ramFreeGB = decoded.ram_free_gb ?? ramFreeGB
        diskTotalGB = decoded.disk_total_gb ?? diskTotalGB
        diskUsedGB = decoded.disk_used_gb ?? diskUsedGB
        diskFreeGB = decoded.disk_free_gb ?? diskFreeGB
        shmTotalGB = decoded.shm_total_gb ?? shmTotalGB
        shmUsedGB = decoded.shm_used_gb ?? shmUsedGB
        shmFreeGB = decoded.shm_free_gb ?? shmFreeGB
        driveTotalGB = decoded.drive_total_gb ?? driveTotalGB
        driveUsedGB = decoded.drive_used_gb ?? driveUsedGB
        driveFreeGB = decoded.drive_free_gb ?? driveFreeGB
        recordTelemetrySample()
        if let remoteCustom = decoded.custom_models {
            mergeRemoteCustomModels(remoteCustom)
        }
        loadedModelId = decoded.loaded_model_id
        if let ids = decoded.loaded_model_ids {
            loadedModelIds = ids
        } else if let single = decoded.loaded_model_id, decoded.model_loaded == true {
            loadedModelIds = [single]
        } else if decoded.any_model_loaded == false {
            loadedModelIds = []
        }
        if let details = decoded.loaded_models_detail {
            loadedModelsDetail = details.map { item in
                var clean = item
                clean.name = stripEmoji(item.name)
                if let m = item.mode { clean.mode = stripEmoji(m) }
                return clean
            }
        } else if decoded.any_model_loaded == false {
            loadedModelsDetail = []
        }
        let respModelId = decoded.selected_model_id?.trimmingCharacters(in: .whitespacesAndNewlines)
        let matchesSelectedModel = (respModelId == nil || respModelId!.isEmpty || respModelId == selectedModelId)

        modelLoaded = loadedModelIds.contains(selectedModelId) || (matchesSelectedModel && (decoded.model_loaded ?? false))
        currentModelName = decoded.current_model ?? L(Self.defaultModelNameZh, Self.defaultModelNameEn)
        loadedContextLengthTokens = decoded.loaded_context_length ?? 0

        if let remoteCtx = decoded.context_length {
            if remoteCtx == contextLengthTokens {
                remoteContextSynced = true
            } else if !remoteContextSynced && Date().timeIntervalSince(lastContextSyncAttemptAt) >= 8.0 {
                lastContextSyncAttemptAt = Date()
                Task { await syncContextLengthToColab() }
            }
        }

        if matchesSelectedModel {
            if let files = decoded.files, !files.isEmpty {
                modelFiles = files
            }
            downloadedCount = decoded.downloaded_count ?? downloadedCount
            totalFileCount = decoded.total_count ?? activeModelSpec.defaultFiles.count
            allDownloaded = decoded.all_downloaded ?? (downloadedCount == totalFileCount && totalFileCount > 0)
            totalDiskSizeGB = decoded.total_size_gb ?? totalDiskSizeGB
        }
        drivePersisted = decoded.drive_persisted ?? false
        bf16ShardsCount = decoded.bf16_shards_count ?? 0
        isDownloadingWeights = decoded.is_downloading ?? false
        isLoadingModel = decoded.is_loading_vram ?? false
        syncMacOSRuntimeActivityAssertion()
        if let p = decoded.task_progress { modelTaskProgress = p }

        uptimeSeconds = decoded.uptime_seconds ?? uptimeSeconds
        cuBurnRatePerHour = decoded.cu_burn_rate_per_hour ?? cuBurnRatePerHour
        sessionCUUsed = decoded.session_cu_used ?? sessionCUUsed
        idleRemainingSeconds = decoded.idle_remaining_seconds ?? idleRemainingSeconds
        if let remoteIdle = decoded.idle_timeout_minutes {
            if remoteIdle == idleTimeoutMinutes {
                remoteIdleSynced = true
            } else if Date().timeIntervalSince(lastIdleSyncAttemptAt) >= 8.0 {
                remoteIdleSynced = false
                lastIdleSyncAttemptAt = Date()
                let targetIdle = idleTimeoutMinutes
                Task { await updateIdleTimeoutConfig(targetIdle, silent: true) }
            }
        }
        let isRemoteBusy = (decoded.is_downloading ?? false)
            || (decoded.is_loading_vram ?? false)
            || isGenerating
            || (decoded.comfyui?.is_starting ?? false)
            || (decoded.comfyui?.is_downloading_weight ?? false)
            || (decoded.comfyui?.queue_running ?? 0) > 0
            || (decoded.comfyui?.queue_pending ?? 0) > 0
        let serverIdleReleased = (decoded.idle_auto_released == true)
        if idleTimeoutMinutes > 0 && idleRemainingSeconds == 0 && !isRemoteBusy {
            consecutiveIdleZeroTicks += 1
        } else {
            consecutiveIdleZeroTicks = 0
        }
        let shouldStopForIdle = serverIdleReleased
            || (idleTimeoutMinutes > 0 && idleRemainingSeconds == 0 && !isRemoteBusy && consecutiveIdleZeroTicks >= 2)
        if shouldStopForIdle && !idleAutoReleaseInFlight && !isWakingColab && !isDisconnecting {
            idleAutoReleaseInFlight = true
            Task { @MainActor [weak self] in
                await self?.handleClientIdleAutoRelease()
            }
        }
        if cliLoggedIn && !isWakingColab && !isDisconnecting && !shouldStopForIdle && !idleAutoReleaseInFlight
            && keepaliveDaemonProcess?.isRunning != true {
            Task { await ensureKeepaliveDaemonRunning() }
        }
        apiRequestCount = decoded.api_request_count ?? apiRequestCount
        if decoded.api_key_configured == false && !remoteApiKeySynced {
            remoteApiKeySynced = true
            Task { await syncApiKeyToColab(initializeOnly: true) }
        }
        if let lines = decoded.console_lines, !lines.isEmpty {
            liveConsoleLines = lines
        }
        if let cf = decoded.comfyui {
            // 丢弃乱序/过期的旧 switch_seq / status_seq 状态包，防止晚到的心跳包把已切换或刚发起启动的工作区状态覆盖回旧态
            if let seq = cf.switch_seq, lastRemoteSwitchSeq > 0, seq < lastRemoteSwitchSeq {
                return
            }
            let sameOrUnorderedSwitchSeq = cf.switch_seq == nil || lastRemoteSwitchSeq == 0 || cf.switch_seq == lastRemoteSwitchSeq
            if sameOrUnorderedSwitchSeq, let sseq = cf.status_seq, lastRemoteStatusSeq > 0, sseq < lastRemoteStatusSeq {
                return
            }
            if let seq = cf.switch_seq, seq > lastRemoteSwitchSeq {
                lastRemoteSwitchSeq = seq
            }
            if let sseq = cf.status_seq, sseq > lastRemoteStatusSeq {
                lastRemoteStatusSeq = sseq
            }

            let rawRemoteProfile = (cf.active_profile ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let remoteProfileNorm: String? = rawRemoteProfile.isEmpty ? nil : Self.normalizeComfyWorkspaceProfile(rawRemoteProfile)
            if let rp = remoteProfileNorm {
                lastRemoteActiveProfile = rp
            }

            let startTarget = pendingComfyStartProfile.map { Self.normalizeComfyWorkspaceProfile($0) }
            let withinGrace = startTarget != nil && (pendingComfyStartRequestedAt.map { Date().timeIntervalSince($0) < 45.0 } ?? false)
            let seqAdvanced = (cf.switch_seq ?? 0) > pendingComfyStartBaseSwitchSeq && pendingComfyStartBaseSwitchSeq > 0
            let rawTarget = (cf.target_profile ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let incomingTargetNorm = rawTarget.isEmpty ? "" : Self.normalizeComfyWorkspaceProfile(rawTarget)
            let remoteSwitching = cf.is_switching ?? false

            let isHoldingPreStartHeartbeat: Bool = {
                guard !isSwitchingComfyProfile,
                      let target = startTarget,
                      pendingComfyStartAwaitingServerAck,
                      withinGrace,
                      !seqAdvanced,
                      !(cf.is_starting ?? false),
                      !(cf.is_running ?? false) else { return false }
                let staleSameSwitch = remoteSwitching && (incomingTargetNorm.isEmpty || incomingTargetNorm == target)
                return !remoteSwitching || staleSameSwitch
            }()

            if isHoldingPreStartHeartbeat {
                remoteComfySwitching = false
                remoteSwitchTargetProfile = ""
            } else {
                remoteComfySwitching = remoteSwitching
                remoteSwitchTargetProfile = remoteSwitching ? rawTarget : ""
            }

            let isSwitchingNow = !isHoldingPreStartHeartbeat && (isSwitchingComfyProfile || remoteSwitching)
            let isTransitioningForPendingStart: Bool = {
                guard !isHoldingPreStartHeartbeat,
                      !isSwitchingNow,
                      let pending = startTarget,
                      let rp = remoteProfileNorm else { return false }
                if rp == pending { return false }
                return (cf.is_running ?? false) || (cf.is_starting ?? false)
            }()

            comfySyncingDrive = cf.is_syncing_drive ?? false
            comfyDownloadingWeight = cf.is_downloading_weight ?? false
            comfyInstallingPackId = cf.installing_pack_id ?? ""

            if isHoldingPreStartHeartbeat {
                // POST /start 仍在途且尚无服务端确认：即使 active_profile 已等于目标工作区，也不允许先期或乱序停机/切换心跳回退进度条
                comfyRunning = false
                comfyStarting = true
                comfyPublicURL = ""
                simpaiComfyURL = ""
                simpaiComfyReady = false
                forgeNeoRunning = false
                forgeNeoStarting = false
                forgeNeoURL = ""
                forgeNeoStatus = ""
                remoteSimpAIMainPort = 28186
                remoteSimpAIComfyPort = 8187
                remoteForgeNeoPort = 27861
                comfyQueueRunning = 0
                comfyQueuePending = 0
                comfyProgress = max(comfyProgress, 0.04)
            } else if isSwitchingNow {
                let keepPendingOnSwitch = !isSwitchingComfyProfile &&
                    startTarget != nil &&
                    (incomingTargetNorm.isEmpty || incomingTargetNorm == startTarget)
                if !keepPendingOnSwitch {
                    clearPendingComfyStart()
                } else if cf.is_starting ?? false {
                    pendingComfyStartAwaitingServerAck = false
                }
                // 切换工作区期间严格清零旧工作区运行态与链接，绝不将垂死旧画布 URL 透传到新工作区 UI/代理
                comfyRunning = false
                comfyStarting = false
                comfyPublicURL = ""
                simpaiComfyURL = ""
                simpaiComfyReady = false
                forgeNeoRunning = false
                forgeNeoStarting = false
                forgeNeoURL = ""
                forgeNeoStatus = ""
                remoteSimpAIMainPort = 28186
                remoteSimpAIComfyPort = 8187
                remoteForgeNeoPort = 27861
                comfyProgress = 0.0
                comfyPrewarmState = "idle"
                comfyPrewarmMessage = ""
                comfyQueueRunning = 0
                comfyQueuePending = 0

                if remoteSwitching && !isSwitchingComfyProfile {
                    if !rawTarget.isEmpty {
                        if comfyWorkspaceProfile != incomingTargetNorm {
                            comfyWorkspaceProfile = incomingTargetNorm
                        }
                        comfyPersistRoot = Self.defaultComfyPersistRoot(for: incomingTargetNorm)
                    }
                    if let sm = cf.status_message, !sm.isEmpty {
                        comfyStatusMessage = sm
                    }
                }
                if let ep = currentManagedOrSelectedEndpoint(),
                   var conn = managedCardsByEndpoint[ep],
                   !conn.comfyPublicURL.isEmpty {
                    conn.comfyPublicURL = ""
                    managedCardsByEndpoint[ep] = conn
                    persistManagedCards()
                }
            } else if isTransitioningForPendingStart {
                if cf.is_starting ?? false {
                    pendingComfyStartAwaitingServerAck = false
                }
                // startRemoteComfyUI 已发往服务端，服务端正在异步停止旧工作区：保持目标工作区身份与启动中状态，不回滚也不透传旧 URL
                comfyRunning = false
                comfyStarting = true
                comfyPublicURL = ""
                simpaiComfyURL = ""
                simpaiComfyReady = false
                forgeNeoRunning = false
                forgeNeoStarting = false
                forgeNeoURL = ""
                forgeNeoStatus = ""
                remoteSimpAIMainPort = 28186
                remoteSimpAIComfyPort = 8187
                remoteForgeNeoPort = 27861
                comfyQueueRunning = 0
                comfyQueuePending = 0
                if let p = cf.progress {
                    comfyProgress = max(comfyProgress, min(p, 0.15))
                }
                if let sm = cf.status_message, !sm.isEmpty {
                    comfyStatusMessage = sm
                }
            } else {
                if (cf.is_starting ?? false) || (cf.is_running ?? false) || seqAdvanced {
                    pendingComfyStartAwaitingServerAck = false
                }
                comfyRunning = cf.is_running ?? false
                comfyStarting = cf.is_starting ?? false
                comfyProgress = cf.progress ?? 0.0
                if let sm = cf.status_message, !sm.isEmpty {
                    comfyStatusMessage = sm
                }
                comfyPublicURL = cf.public_url ?? ""
                simpaiComfyURL = cf.simpai_comfy_url ?? ""
                let cleanSimpaiComfyURL = simpaiComfyURL.trimmingCharacters(in: .whitespacesAndNewlines)
                simpaiComfyReady = cf.simpai_comfy_ready ?? !cleanSimpaiComfyURL.isEmpty
                forgeNeoRunning = cf.forge_neo_running ?? false
                forgeNeoStarting = cf.forge_neo_starting ?? false
                forgeNeoURL = cf.forge_neo_url ?? ""
                forgeNeoStatus = cf.forge_neo_status ?? ""
                if (remoteProfileNorm ?? lastRemoteActiveProfile) == "simpai" && (comfyRunning || comfyStarting) {
                    if comfyRunning, let lp = cf.local_port, (1...65535).contains(lp), lp != 28188 {
                        remoteSimpAIMainPort = lp
                    } else if !comfyRunning {
                        remoteSimpAIMainPort = 28186
                    }
                    if let cp = cf.simpai_comfy_port, (1...65535).contains(cp) {
                        remoteSimpAIComfyPort = cp
                    }
                    if let fp = cf.forge_neo_port, (1...65535).contains(fp) {
                        remoteForgeNeoPort = fp
                    }
                } else {
                    remoteSimpAIMainPort = 28186
                    remoteSimpAIComfyPort = 8187
                    remoteForgeNeoPort = 27861
                }
                comfyPrewarmState = cf.prewarm_state ?? "idle"
                comfyPrewarmMessage = cf.prewarm_message ?? ""
                comfyQueueRunning = cf.queue_running ?? 0
                comfyQueuePending = cf.queue_pending ?? 0
                comfyDrivePersisted = cf.drive_persisted ?? drivePersisted
                if let pl = cf.persistence_label, !pl.isEmpty {
                    comfyPersistenceLabel = pl
                }
                if let pr = cf.persist_root, !pr.isEmpty {
                    comfyPersistRoot = pr
                }
                comfyCustomNodesCount = cf.custom_nodes_count ?? 0
                comfyModelsCount = cf.models_count ?? 0
                comfyWorkflowsCount = cf.workflows_count ?? 0
                if let syncTs = cf.last_sync_ts {
                    comfyLastSyncTS = syncTs
                }
                if let outs = cf.recent_outputs {
                    comfyRecentOutputs = outs
                }
                if let packs = cf.preset_packs, !packs.isEmpty {
                    comfyPresetPacks = packs
                }

                // 服务端为当前云端实例真实工作区的权威来源：直接采纳，绝不由心跳静默反向覆盖服务端
                if let rp = remoteProfileNorm {
                    if !comfyStarting || comfyRunning {
                        clearPendingComfyStart()
                    }
                    if comfyWorkspaceProfile != rp {
                        comfyWorkspaceProfile = rp
                    }
                    if (cf.persist_root ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        comfyPersistRoot = Self.defaultComfyPersistRoot(for: rp)
                    }
                    remoteComfyProfileSynced = true
                } else if !comfyStarting || comfyRunning {
                    clearPendingComfyStart()
                }

                if let remoteGroups = cf.prewarm_groups,
                   Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile) == "allinone" {
                    let normalizedGroups = Self.allInOnePrewarmGroupOrder.filter { group in
                        remoteGroups.contains { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == group }
                    }
                    let shouldAdopt = (lastSyncedRemotePrewarmGroups != nil && lastSyncedRemotePrewarmGroups != normalizedGroups)
                        || (lastSyncedRemotePrewarmGroups == nil && (comfyRunning || comfyStarting || comfyPrewarmState != "idle"))
                    if shouldAdopt {
                        let newSet = Set(normalizedGroups)
                        if allInOnePrewarmGroups != newSet {
                            allInOnePrewarmGroups = newSet
                        }
                    }
                    lastSyncedRemotePrewarmGroups = normalizedGroups
                }

                if let ep = currentManagedOrSelectedEndpoint(),
                   var conn = managedCardsByEndpoint[ep] {
                    let liveComfyURL = comfyRunning ? comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines) : ""
                    let liveProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
                    if conn.comfyPublicURL != liveComfyURL || conn.comfyWorkspaceProfile != liveProfile {
                        conn.comfyPublicURL = liveComfyURL
                        conn.comfyWorkspaceProfile = liveProfile
                        managedCardsByEndpoint[ep] = conn
                        persistManagedCards()
                    }
                }
            }

            syncLocalCanvasProxyTargetIfNeeded()
            let confirmedRemoteProfile = remoteProfileNorm ?? lastRemoteActiveProfile
            let simpaiConfirmedRunning = !isSwitchingNow
                && !isTransitioningForPendingStart
                && isSimpAIProfileSelected
                && confirmedRemoteProfile == "simpai"
                && comfyRunning
                && !comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            if simpaiConfirmedRunning {
                ensureSSHForwardRunningIfNeeded()
            } else if !isSimpAIProfileSelected || isSwitchingNow || (!comfyRunning && !comfyStarting) {
                stopSSHForward()
            }
        }
    }

    // MARK: - 多卡并发本地免密中转代理池 (127.0.0.1 -> HTTPS Tunnel + Basic Auth)

    private struct LocalCanvasProxyEvent: Decodable {
        var ready: Bool?
        var port: Int?
        var ok: Bool?
        var configured: Bool?
        var action: String?
    }

    private func resolveFastLocalProxyPython() -> String? {
        if let cached = cachedBridgePythonBin, FileManager.default.isExecutableFile(atPath: cached) {
            return cached
        }
        let managedPy = LocalRuntimePaths.managedVenvDir.appendingPathComponent("bin/python").path
        if FileManager.default.isExecutableFile(atPath: managedPy) {
            return managedPy
        }
        return LocalRuntimePaths.findSystemPython3()
    }

    func proxyEndpointKey(for endpoint: String?) -> String {
        let raw = (endpoint ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !raw.isEmpty { return raw }
        if let current = currentManagedOrSelectedEndpoint(), !current.isEmpty {
            return current
        }
        return "__default__"
    }

    func proxySlotKey(forEndpoint endpoint: String? = nil, role: LocalProxyServiceRole) -> String {
        "\(proxyEndpointKey(for: endpoint))::\(role.rawValue)"
    }

    func syncActiveLocalCanvasProxyPort() {
        let ep = proxyEndpointKey(for: nil)
        let mainPort = localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .simpaiMain)]
        let comfyPort = localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .simpaiComfy)]
        let forgePort = localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .forgeNeo)]
        let canvasPort = localCanvasProxyPortsByEndpoint[proxySlotKey(forEndpoint: ep, role: .comfy)]
        if simpaiMainProxyPort != mainPort { simpaiMainProxyPort = mainPort }
        if simpaiComfyProxyPort != comfyPort { simpaiComfyProxyPort = comfyPort }
        if forgeNeoProxyPort != forgePort { forgeNeoProxyPort = forgePort }

        let resolved = isSimpAIProfileSelected
            ? (mainPort ?? canvasPort)
            : canvasPort
        if localCanvasProxyPort != resolved {
            localCanvasProxyPort = resolved
        }
    }

    private func nextPreferredProxyPort(forRole role: LocalProxyServiceRole, excludingSlotKey slotKey: String) -> Int {
        let now = Date()
        recentlyTerminatedProxyPorts = recentlyTerminatedProxyPorts.filter { now.timeIntervalSince($0.value) < 2.0 }

        var used = Set<Int>()
        for (k, port) in localCanvasProxyPortsByEndpoint where k != slotKey {
            used.insert(port)
        }
        for (k, slot) in localCanvasProxySlots where k != slotKey {
            if let p = slot.port { used.insert(p) }
            if let pp = slot.preferredPort { used.insert(pp) }
        }
        for (p, _) in recentlyTerminatedProxyPorts {
            used.insert(p)
        }
        var candidate = role.basePreferredPort
        while used.contains(candidate) {
            candidate += 1
        }
        return candidate
    }

    private func cleanupLocalCanvasProxySlot(_ slot: LocalCanvasProxySlot) {
        slot.isClosed = true
        slot.stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        try? slot.stdinPipe?.fileHandleForWriting.close()
        if let p = slot.port, p > 0 {
            recentlyTerminatedProxyPorts[p] = Date()
        } else if let pp = slot.preferredPort, pp > 0 {
            recentlyTerminatedProxyPorts[pp] = Date()
        }
        if let proc = slot.process, proc.isRunning {
            recentlyTerminatedProxyProcsBySlot[slot.endpointKey] = proc
            proc.terminate()
        }
        slot.process = nil
        slot.stdinPipe = nil
        slot.stdoutPipe = nil
        slot.isStarting = false
        slot.port = nil
        slot.preferredPort = nil
        slot.lastTargetKey = ""

        let startWaiters = slot.startWaiters
        slot.startWaiters.removeAll()
        for entry in startWaiters {
            entry.cont.resume(returning: nil)
        }
        let cfgWaiters = slot.configWaiters
        slot.configWaiters.removeAll()
        for entry in cfgWaiters {
            entry.cont.resume(returning: false)
        }
        let lockWaiters = slot.pendingConfigLocks
        slot.pendingConfigLocks.removeAll()
        for cont in lockWaiters {
            cont.resume()
        }
    }

    private func stopLocalCanvasProxySlot(slotKey: String) {
        if let slot = localCanvasProxySlots.removeValue(forKey: slotKey) {
            cleanupLocalCanvasProxySlot(slot)
        }
        if localCanvasProxyPortsByEndpoint.removeValue(forKey: slotKey) != nil {
            // didSet 会同步 localCanvasProxyPort
        } else {
            syncActiveLocalCanvasProxyPort()
        }
    }

    func stopLocalCanvasProxy(forEndpoint endpoint: String, role: LocalProxyServiceRole = .comfy) {
        stopLocalCanvasProxySlot(slotKey: proxySlotKey(forEndpoint: endpoint, role: role))
    }

    func stopSimpAIServiceProxies(forEndpoint endpoint: String? = nil) {
        let ep = proxyEndpointKey(for: endpoint)
        for role in [LocalProxyServiceRole.simpaiMain, .simpaiComfy, .forgeNeo] {
            stopLocalCanvasProxySlot(slotKey: proxySlotKey(forEndpoint: ep, role: role))
        }
    }

    func stopWorkspaceProxies(forEndpoint endpoint: String? = nil) {
        let ep = proxyEndpointKey(for: endpoint)
        for role in [LocalProxyServiceRole.comfy, .simpaiMain, .simpaiComfy, .forgeNeo] {
            stopLocalCanvasProxySlot(slotKey: proxySlotKey(forEndpoint: ep, role: role))
        }
    }

    func stopAllProxies(forEndpoint endpoint: String) {
        let ep = proxyEndpointKey(for: endpoint)
        for role in LocalProxyServiceRole.allCases {
            stopLocalCanvasProxySlot(slotKey: proxySlotKey(forEndpoint: ep, role: role))
        }
    }

    func stopAllLocalCanvasProxies() {
        let slots = Array(localCanvasProxySlots.values)
        localCanvasProxySlots.removeAll()
        for slot in slots {
            cleanupLocalCanvasProxySlot(slot)
        }
        localCanvasProxyPortsByEndpoint.removeAll()
        localCanvasProxyPort = nil
        simpaiMainProxyPort = nil
        simpaiComfyProxyPort = nil
        forgeNeoProxyPort = nil
    }

    func stopLocalCanvasProxy() {
        stopAllLocalCanvasProxies()
    }

    private func handleLocalCanvasProxyOutputLine(_ jsonLine: String, slot: LocalCanvasProxySlot) {
        guard localCanvasProxySlots[slot.endpointKey] === slot,
              let data = jsonLine.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(LocalCanvasProxyEvent.self, from: data) else {
            return
        }
        if decoded.ready == true, let port = decoded.port, port > 0 {
            slot.port = port
            slot.isStarting = false
            localCanvasProxyPortsByEndpoint[slot.endpointKey] = port
            let waiters = slot.startWaiters
            slot.startWaiters.removeAll()
            for entry in waiters {
                entry.cont.resume(returning: port)
            }
        }
        let action = decoded.action?.lowercased()
        if action == "clear_target" {
            // clear_target 回执绝不能误触发或污染正在等待的 set_target 回调
            return
        }
        if action == "set_target" {
            let success = (decoded.ok == true) && (decoded.configured == true)
            if !slot.configWaiters.isEmpty {
                let first = slot.configWaiters.removeFirst()
                first.cont.resume(returning: success)
            }
            return
        }
        // 兼容旧版未带 action 字段的 local_canvas_proxy.py：忽略 clear_target 回执 (ok=true, configured=false)
        if decoded.configured != nil {
            if decoded.ok == true && decoded.configured == false {
                return
            }
            let success = (decoded.ok == true) && (decoded.configured == true)
            if !slot.configWaiters.isEmpty {
                let first = slot.configWaiters.removeFirst()
                first.cont.resume(returning: success)
            }
        }
    }

    @discardableResult
    private func sendLocalCanvasProxyCommand(_ payload: [String: Any], slot: LocalCanvasProxySlot) -> Bool {
        guard !slot.isClosed,
              let proc = slot.process, proc.isRunning,
              let handle = slot.stdinPipe?.fileHandleForWriting,
              let jsonData = try? JSONSerialization.data(withJSONObject: payload),
              var lineStr = String(data: jsonData, encoding: .utf8) else {
            return false
        }
        signal(SIGPIPE, SIG_IGN)
        lineStr.append("\n")
        guard let outData = lineStr.data(using: .utf8) else { return false }
        do {
            try handle.write(contentsOf: outData)
            return true
        } catch {
            stopLocalCanvasProxySlot(slotKey: slot.endpointKey)
            return false
        }
    }

    private func withProxySlotConfigLock<T>(slot: LocalCanvasProxySlot, _ body: () async -> T) async -> T? {
        while slot.isConfigInFlight && !slot.isClosed {
            await withCheckedContinuation { (cont: CheckedContinuation<Void, Never>) in
                slot.pendingConfigLocks.append(cont)
            }
        }
        guard !slot.isClosed, localCanvasProxySlots[slot.endpointKey] === slot else {
            return nil
        }
        slot.isConfigInFlight = true
        defer {
            slot.isConfigInFlight = false
            if !slot.pendingConfigLocks.isEmpty {
                let next = slot.pendingConfigLocks.removeFirst()
                next.resume()
            }
        }
        return await body()
    }

    private func waitForLocalCanvasProxyReady(
        slot: LocalCanvasProxySlot,
        key: String,
        timeoutNanoseconds: UInt64 = 8_000_000_000
    ) async -> Int? {
        if let port = slot.port, port > 0 {
            slot.isStarting = false
            return port
        }
        let waiterId = UUID()
        return await withCheckedContinuation { cont in
            slot.startWaiters.append((id: waiterId, cont: cont))
            Task { @MainActor [weak self, weak slot] in
                try? await Task.sleep(nanoseconds: timeoutNanoseconds)
                guard let self, let slot, self.localCanvasProxySlots[key] === slot else { return }
                if let idx = slot.startWaiters.firstIndex(where: { $0.id == waiterId }) {
                    let removed = slot.startWaiters.remove(at: idx)
                    if slot.startWaiters.isEmpty {
                        slot.isStarting = false
                    }
                    removed.cont.resume(returning: slot.port)
                }
            }
        }
    }

    func ensureLocalCanvasProxyRunning(forEndpoint endpoint: String? = nil, role: LocalProxyServiceRole = .comfy) async -> Int? {
        let key = proxySlotKey(forEndpoint: endpoint, role: role)
        if let existing = localCanvasProxySlots[key],
           !existing.isClosed,
           let proc = existing.process, proc.isRunning {
            if let port = existing.port, port > 0 {
                return port
            }
            existing.isStarting = true
            return await waitForLocalCanvasProxyReady(slot: existing, key: key)
        }

        // 若同一槽位刚触发过 terminate，短暂等待旧进程退出释放端口，避免 SIGTERM 竞态落回随机端口
        if let oldProc = recentlyTerminatedProxyProcsBySlot[key] {
            for _ in 0..<20 {
                if !oldProc.isRunning { break }
                try? await Task.sleep(nanoseconds: 50_000_000)
            }
            if !oldProc.isRunning {
                recentlyTerminatedProxyProcsBySlot.removeValue(forKey: key)
            }
            // 等待期间可能已有并发调用启动了该槽位
            if let existing = localCanvasProxySlots[key],
               !existing.isClosed,
               let proc = existing.process, proc.isRunning {
                if let port = existing.port, port > 0 {
                    return port
                }
                existing.isStarting = true
                return await waitForLocalCanvasProxyReady(slot: existing, key: key)
            }
        }

        let scriptPath = localCanvasProxyScript
        guard FileManager.default.fileExists(atPath: scriptPath),
              let pyBin = resolveFastLocalProxyPython() else {
            return nil
        }

        stopLocalCanvasProxySlot(slotKey: key)
        let slot = LocalCanvasProxySlot(endpointKey: key, role: role)
        let preferredPort = nextPreferredProxyPort(forRole: role, excludingSlotKey: key)
        slot.preferredPort = preferredPort
        slot.isStarting = true
        localCanvasProxySlots[key] = slot

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        proc.arguments = [scriptPath, "--host", "127.0.0.1", "--port", "\(preferredPort)"]
        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = FileHandle.nullDevice

        let lineBuffer = KeepalivePipeLineBuffer()
        stdoutPipe.fileHandleForReading.readabilityHandler = { [weak self, weak slot] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else { return }
            let lines = lineBuffer.appendAndExtractLines(chunk)
            if !lines.isEmpty {
                Task { @MainActor [weak self, weak slot] in
                    guard let self, let slot else { return }
                    for line in lines {
                        self.handleLocalCanvasProxyOutputLine(line, slot: slot)
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self, weak slot] exitedProc in
            Task { @MainActor [weak self, weak slot] in
                guard let self else { return }
                if self.recentlyTerminatedProxyProcsBySlot[key] === exitedProc {
                    self.recentlyTerminatedProxyProcsBySlot.removeValue(forKey: key)
                }
                guard let slot,
                      self.localCanvasProxySlots[key] === slot,
                      slot.process === exitedProc else { return }
                self.cleanupLocalCanvasProxySlot(slot)
                self.localCanvasProxySlots.removeValue(forKey: key)
                self.localCanvasProxyPortsByEndpoint.removeValue(forKey: key)
            }
        }

        do {
            try proc.run()
            slot.process = proc
            slot.stdinPipe = stdinPipe
            slot.stdoutPipe = stdoutPipe
        } catch {
            cleanupLocalCanvasProxySlot(slot)
            localCanvasProxySlots.removeValue(forKey: key)
            return nil
        }

        return await waitForLocalCanvasProxyReady(slot: slot, key: key)
    }

    private func configureLocalCanvasProxy(
        forEndpoint endpoint: String? = nil,
        role: LocalProxyServiceRole = .comfy,
        workspace: String,
        upstreamURL: String,
        password: String
    ) async -> Int? {
        let key = proxySlotKey(forEndpoint: endpoint, role: role)
        guard let port = await ensureLocalCanvasProxyRunning(forEndpoint: endpoint, role: role),
              let slot = localCanvasProxySlots[key] else {
            return nil
        }
        let normalizedWorkspace = workspace.trimmingCharacters(in: .whitespacesAndNewlines)
        let targetKey = "\(normalizedWorkspace)\n\(upstreamURL)\n\(password)"

        let configuredPort: Int? = await withProxySlotConfigLock(slot: slot) { [weak self] () -> Int? in
            guard let self,
                  !slot.isClosed,
                  self.localCanvasProxySlots[key] === slot,
                  slot.process?.isRunning == true else {
                return nil
            }
            if slot.lastTargetKey == targetKey, let currentPort = slot.port, currentPort > 0 {
                return currentPort
            }

            self.localCanvasProxyGeneration += 1
            let generation = self.localCanvasProxyGeneration
            let waiterId = UUID()
            let ok: Bool = await withCheckedContinuation { cont in
                slot.configWaiters.append((id: waiterId, cont: cont))
                let sent = self.sendLocalCanvasProxyCommand([
                    "cmd": "set_target",
                    "upstream_url": upstreamURL,
                    "username": "easycolab",
                    "password": password,
                    "workspace": normalizedWorkspace,
                    "generation": generation
                ], slot: slot)
                if !sent {
                    if let idx = slot.configWaiters.firstIndex(where: { $0.id == waiterId }) {
                        let removed = slot.configWaiters.remove(at: idx)
                        removed.cont.resume(returning: false)
                    }
                    return
                }
                Task { @MainActor [weak self, weak slot] in
                    try? await Task.sleep(nanoseconds: 4_000_000_000)
                    guard let self, let slot, self.localCanvasProxySlots[key] === slot else { return }
                    if let idx = slot.configWaiters.firstIndex(where: { $0.id == waiterId }) {
                        let removed = slot.configWaiters.remove(at: idx)
                        removed.cont.resume(returning: false)
                    }
                }
            }

            if ok {
                slot.lastTargetKey = targetKey
                return slot.port ?? port
            }
            return nil
        } ?? nil

        return configuredPort
    }

    private func clearLocalCanvasProxyTarget(slot: LocalCanvasProxySlot) {
        let key = slot.endpointKey
        Task { @MainActor [weak self, weak slot] in
            guard let self, let slot else { return }
            _ = await self.withProxySlotConfigLock(slot: slot) { [weak self] in
                guard let self,
                      !slot.isClosed,
                      self.localCanvasProxySlots[key] === slot,
                      slot.process?.isRunning == true,
                      !slot.lastTargetKey.isEmpty else { return }
                _ = self.sendLocalCanvasProxyCommand(["cmd": "clear_target"], slot: slot)
                slot.lastTargetKey = ""
            }
        }
    }

    private func syncSingleProxySlot(
        endpoint: String? = nil,
        role: LocalProxyServiceRole,
        workspace: String,
        rawURL: String,
        active: Bool,
        pw: String
    ) {
        let key = proxySlotKey(forEndpoint: endpoint, role: role)
        let trimmedURL = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if active,
           !trimmedURL.isEmpty,
           let u = URL(string: trimmedURL),
           u.scheme?.lowercased() == "https",
           let host = u.host, !host.isEmpty,
           !pw.isEmpty {
            let targetKey = "\(workspace)\n\(trimmedURL)\n\(pw)"
            if let slot = localCanvasProxySlots[key],
               !slot.isClosed,
               slot.process?.isRunning == true,
               slot.port != nil,
               slot.lastTargetKey == targetKey {
                return
            }
            Task { @MainActor [weak self] in
                guard let self else { return }
                _ = await self.configureLocalCanvasProxy(
                    forEndpoint: endpoint,
                    role: role,
                    workspace: workspace,
                    upstreamURL: trimmedURL,
                    password: pw
                )
            }
        } else if let slot = localCanvasProxySlots[key],
                  !slot.isClosed,
                  slot.process?.isRunning == true,
                  !slot.lastTargetKey.isEmpty {
            clearLocalCanvasProxyTarget(slot: slot)
        }
    }

    func retargetOrClearFilebrowserProxy(forEndpoint endpoint: String? = nil) {
        let ep = proxyEndpointKey(for: endpoint)
        let fbKey = proxySlotKey(forEndpoint: ep, role: .filebrowser)
        if let fbSlot = localCanvasProxySlots[fbKey], !fbSlot.isClosed, fbSlot.process?.isRunning == true {
            syncSingleProxySlot(
                endpoint: ep,
                role: .filebrowser,
                workspace: "filebrowser",
                rawURL: preferredQuickFolderBaseURL(),
                active: isConnected,
                pw: adminPassword
            )
        }
    }

    func syncLocalCanvasProxyTargetIfNeeded() {
        let pw = adminPassword
        let ep = proxyEndpointKey(for: nil)
        let activeProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)

        if isComfyWorkspaceSwitching {
            // 切换期间清掉当前卡的工作区代理目标，且不启动新代理，防止将垂死旧画布 URL 写入新工作区槽位
            for role in [LocalProxyServiceRole.comfy, .simpaiMain, .simpaiComfy, .forgeNeo] {
                if let slot = localCanvasProxySlots[proxySlotKey(forEndpoint: ep, role: role)],
                   !slot.isClosed,
                   slot.process?.isRunning == true,
                   !slot.lastTargetKey.isEmpty {
                    clearLocalCanvasProxyTarget(slot: slot)
                }
            }
            retargetOrClearFilebrowserProxy(forEndpoint: ep)
            return
        }

        if isSimpAIProfileSelected {
            let comfySlotKey = proxySlotKey(forEndpoint: ep, role: .comfy)
            if localCanvasProxySlots[comfySlotKey] != nil {
                stopLocalCanvasProxySlot(slotKey: comfySlotKey)
            }
            let backendConfirmedSimpAI = (lastRemoteActiveProfile == "simpai")
            syncSingleProxySlot(
                endpoint: ep,
                role: .simpaiMain,
                workspace: "simpai",
                rawURL: comfyPublicURL,
                active: backendConfirmedSimpAI && comfyRunning,
                pw: pw
            )
            syncSingleProxySlot(
                endpoint: ep,
                role: .simpaiComfy,
                workspace: "simpai_comfy",
                rawURL: simpaiComfyURL,
                active: backendConfirmedSimpAI && comfyRunning && isSimpAIEmbeddedComfyReady,
                pw: pw
            )
            syncSingleProxySlot(
                endpoint: ep,
                role: .forgeNeo,
                workspace: "forge_neo",
                rawURL: forgeNeoURL,
                active: backendConfirmedSimpAI && forgeNeoRunning,
                pw: pw
            )
        } else {
            // 仅停止当前卡的 SimpAI 代理，绝不影响其他多卡 GPU 实例的 SimpAI 代理
            for role in [LocalProxyServiceRole.simpaiMain, .simpaiComfy, .forgeNeo] {
                let slotKey = proxySlotKey(forEndpoint: ep, role: role)
                if localCanvasProxySlots[slotKey] != nil {
                    stopLocalCanvasProxySlot(slotKey: slotKey)
                }
            }
            syncSingleProxySlot(
                endpoint: ep,
                role: .comfy,
                workspace: activeProfile,
                rawURL: comfyPublicURL,
                active: comfyRunning,
                pw: pw
            )
        }
        retargetOrClearFilebrowserProxy(forEndpoint: ep)
    }

    // MARK: - 原生 Colab SSH -L 本地直连通道 (优先于加密反代，不支持时自动无缝回退)

    private struct SSHForwardEvent: Decodable {
        var ready: Bool?
        var mode: String?
        var endpoint: String?
        var ports: [String: Int]?
        var ready_ports: [String]?
        var waiting: Bool?
        var retryable: Bool?
        var error_code: String?
        var http_status: Int?
        var retry_after_s: Double?
        var reason: String?
    }

    func resetSSHForwardCooldown() {
        sshForwardAttemptedEndpoint = ""
        sshForwardHardBlockedEndpoint = ""
        sshForwardLastAttemptAt = .distantPast
        sshForwardCooldownSeconds = 30.0
    }

    func ensureSSHForwardRunningIfNeeded() {
        guard isConnected,
              cliLoggedIn,
              !isDisconnecting,
              !isComfyWorkspaceSwitching,
              isSimpAIProfileSelected,
              lastRemoteActiveProfile == "simpai",
              comfyRunning,
              !comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let ep = currentManagedOrSelectedEndpoint() ?? ""
        if !ep.isEmpty && sshForwardHardBlockedEndpoint == ep {
            return
        }
        let desiredPortsSpec = desiredSimpAISSHForwardPortsSpec
        let portsChanged = !sshForwardPortsSpec.isEmpty && sshForwardPortsSpec != desiredPortsSpec
        if sshForwardProcess?.isRunning == true && sshForwardEndpoint == ep && sshForwardPortsSpec == desiredPortsSpec {
            return
        }
        if isStartingSSHForward && sshForwardEndpoint == ep && sshForwardPortsSpec == desiredPortsSpec {
            return
        }
        if !portsChanged,
           !ep.isEmpty,
           sshForwardAttemptedEndpoint == ep,
           !sshForwardActive,
           Date().timeIntervalSince(sshForwardLastAttemptAt) < sshForwardCooldownSeconds {
            return
        }
        Task { @MainActor [weak self] in
            _ = await self?.startSSHForward(forEndpoint: ep, bypassCooldown: portsChanged)
        }
    }

    func stopSSHForward(preserveCooldown: Bool = false) {
        sshForwardActiveToken = UUID()
        isStartingSSHForward = false
        sshForwardStdoutPipe?.fileHandleForReading.readabilityHandler = nil
        try? (sshForwardProcess?.standardInput as? Pipe)?.fileHandleForWriting.close()
        if let proc = sshForwardProcess, proc.isRunning {
            proc.terminate()
        }
        sshForwardProcess = nil
        sshForwardStdoutPipe = nil
        sshForwardActive = false
        sshForwardPorts = [:]
        sshForwardEndpoint = ""
        sshForwardPortsSpec = ""
        sshForwardStatusNote = ""
        if !preserveCooldown {
            resetSSHForwardCooldown()
        }
    }

    @discardableResult
    func startSSHForward(forEndpoint endpoint: String? = nil, bypassCooldown: Bool = false) async -> Bool {
        let targetEp = (endpoint ?? currentManagedOrSelectedEndpoint() ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let targetPortsSpec = desiredSimpAISSHForwardPortsSpec
        if sshForwardProcess?.isRunning == true
            && sshForwardActive
            && sshForwardEndpoint == targetEp
            && sshForwardPortsSpec == targetPortsSpec {
            return true
        }
        guard cliLoggedIn, !isDisconnecting else { return false }
        if bypassCooldown {
            resetSSHForwardCooldown()
        }
        guard let pyBin = await ensureBridgePythonBin(installIfMissing: false),
              FileManager.default.fileExists(atPath: bridgeScript) else {
            return false
        }

        stopSSHForward(preserveCooldown: true)
        let token = UUID()
        sshForwardActiveToken = token
        isStartingSSHForward = true
        sshForwardEndpoint = targetEp
        sshForwardPortsSpec = targetPortsSpec
        if !targetEp.isEmpty {
            sshForwardAttemptedEndpoint = targetEp
            sshForwardLastAttemptAt = Date()
        } else {
            sshForwardLastAttemptAt = Date()
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        var args = [bridgeScript, "ssh_forward"]
        if !targetEp.isEmpty {
            args.append(contentsOf: ["--endpoint", targetEp])
        }
        args.append(contentsOf: ["--ports", targetPortsSpec])
        proc.arguments = args
        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = FileHandle.nullDevice

        let lineBuffer = KeepalivePipeLineBuffer()
        stdoutPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else { return }
            let lines = lineBuffer.appendAndExtractLines(chunk)
            guard !lines.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self, self.sshForwardActiveToken == token else { return }
                for line in lines {
                    guard let data = line.data(using: .utf8),
                          let ev = try? JSONDecoder().decode(SSHForwardEvent.self, from: data) else {
                        continue
                    }
                    if ev.ready == true {
                        self.sshForwardActive = true
                        self.isStartingSSHForward = false
                        self.sshForwardCooldownSeconds = 30.0
                        self.sshForwardHardBlockedEndpoint = ""
                        self.sshForwardPorts = ev.ports ?? [
                            "simpai_main": 8186,
                            "simpai_comfy": 8187,
                            "forge_neo": 7861
                        ]
                        if let ep = ev.endpoint, !ep.isEmpty {
                            self.sshForwardEndpoint = ep
                        }
                        self.sshForwardStatusNote = ""
                    } else if ev.ready == false {
                        let errorCode = (ev.error_code ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                        let reasonStr = (ev.reason ?? "").lowercased()
                        if ev.waiting == true {
                            // 非致命等待事件：远端工作区服务仍在拉起中，保持 SSH 转发进程存活等待后续 ready=true
                            self.sshForwardActive = false
                            self.sshForwardPorts = [:]
                            if let r = ev.reason, !r.isEmpty {
                                self.sshForwardStatusNote = r
                            }
                            continue
                        }
                        self.sshForwardActive = false
                        self.isStartingSSHForward = false
                        self.sshForwardPorts = [:]
                        self.sshForwardLastAttemptAt = Date()
                        self.sshForwardStatusNote = ev.reason ?? L(
                            "SSH 直连暂不可用，已自动切换为本地加密反代",
                            "SSH forward unavailable; using encrypted local proxy"
                        )
                        let isRateLimited = errorCode == "rate_limited"
                            || ev.http_status == 429
                            || reasonStr.contains("429")
                            || reasonStr.contains("too many requests")
                            || reasonStr.contains("rate limit")
                            || reasonStr.contains("rate_limit")
                            || reasonStr.contains("quota")
                        let isHardRefused = errorCode == "forwarding_forbidden"
                            || reasonStr.contains("administratively prohibited")
                            || reasonStr.contains("forwarding failed")
                            || reasonStr.contains("channel_setup_fwd_listener")
                            || reasonStr.contains("not permitted")
                            || reasonStr.contains("disabled")
                        if isRateLimited {
                            let serverBackoff = max(0.0, ev.retry_after_s ?? 0.0)
                            let expBackoff = min(max(self.sshForwardCooldownSeconds * 2.0, 120.0), 600.0)
                            self.sshForwardCooldownSeconds = max(serverBackoff, expBackoff)
                            let savedNote = self.sshForwardStatusNote
                            self.stopSSHForward(preserveCooldown: true)
                            self.sshForwardStatusNote = savedNote
                        } else if isHardRefused {
                            if !targetEp.isEmpty {
                                self.sshForwardHardBlockedEndpoint = targetEp
                            }
                            self.sshForwardCooldownSeconds = 600.0
                            let savedNote = self.sshForwardStatusNote
                            self.stopSSHForward(preserveCooldown: true)
                            self.sshForwardStatusNote = savedNote
                        } else if ev.retryable == false {
                            let savedNote = self.sshForwardStatusNote
                            self.stopSSHForward(preserveCooldown: true)
                            self.sshForwardStatusNote = savedNote
                        }
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] exited in
            Task { @MainActor [weak self] in
                guard let self, self.sshForwardActiveToken == token, self.sshForwardProcess === exited else { return }
                self.sshForwardStdoutPipe?.fileHandleForReading.readabilityHandler = nil
                self.sshForwardProcess = nil
                self.sshForwardStdoutPipe = nil
                self.isStartingSSHForward = false
                self.sshForwardActive = false
                self.sshForwardPorts = [:]
                self.sshForwardPortsSpec = ""
            }
        }

        do {
            try proc.run()
            sshForwardProcess = proc
            sshForwardStdoutPipe = stdoutPipe
        } catch {
            isStartingSSHForward = false
            sshForwardActive = false
            return false
        }

        for _ in 0..<64 {
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard sshForwardActiveToken == token else { return false }
            if sshForwardActive { return true }
            if !isStartingSSHForward { return false }
        }
        isStartingSSHForward = false
        return sshForwardActive
    }

    private func normalizedURLPathSuffix(_ suffix: String) -> String {
        let s = suffix.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.isEmpty || s == "/" { return "/" }
        return s.hasPrefix("/") ? s : "/\(s)"
    }

    private func probeLocalHTTPServiceReachable(
        port: Int,
        path: String = "/",
        timeoutSeconds: TimeInterval = 3.5,
        retries: Int = 1
    ) async -> Bool {
        let cleanPath = normalizedURLPathSuffix(path)
        guard port > 0, let probeURL = URL(string: "http://127.0.0.1:\(port)\(cleanPath)") else {
            return false
        }
        let maxAttempts = max(1, retries + 1)
        for attempt in 0..<maxAttempts {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.timeoutIntervalForRequest = timeoutSeconds
            cfg.timeoutIntervalForResource = timeoutSeconds
            cfg.urlCache = nil
            cfg.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
            cfg.httpShouldSetCookies = false
            let session = URLSession(configuration: cfg)
            var req = URLRequest(url: probeURL)
            req.httpMethod = "GET"
            req.timeoutInterval = timeoutSeconds
            let reachable: Bool
            do {
                let (_, resp) = try await session.data(for: req)
                if let http = resp as? HTTPURLResponse {
                    reachable = (100..<500).contains(http.statusCode)
                } else {
                    reachable = false
                }
            } catch {
                reachable = false
            }
            session.invalidateAndCancel()
            if reachable { return true }
            if attempt + 1 < maxAttempts {
                try? await Task.sleep(nanoseconds: 350_000_000)
            }
        }
        return false
    }

    private func openSimpAIServiceInBrowser(
        serviceKey: String,
        buttonKey: String? = nil,
        role: LocalProxyServiceRole,
        workspace: String,
        rawURL: String,
        pathSuffix: String = "/",
        probePath: String? = nil,
        serviceLabelZh: String = "SimpAI 服务",
        serviceLabelEn: String = "SimpAI service",
        missingZh: String,
        missingEn: String
    ) {
        let effectiveButtonKey = buttonKey ?? serviceKey
        guard openingBrowserServiceKey != effectiveButtonKey else { return }
        let cleanSuffix = normalizedURLPathSuffix(pathSuffix)
        let targetProbePath = probePath.map { normalizedURLPathSuffix($0) } ?? cleanSuffix
        let trimmed = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let pw = adminPassword
        let activeEp = proxyEndpointKey(for: nil)
        let displayLabel = L(serviceLabelZh, serviceLabelEn)

        openingBrowserServiceKey = effectiveButtonKey
        isShowingDisconnectStatusBanner = false
        statusMessage = L("正在打开 \(displayLabel)...", "Opening \(displayLabel)...")

        Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                if self.openingBrowserServiceKey == effectiveButtonKey {
                    self.openingBrowserServiceKey = nil
                }
            }
            if self.sshForwardActive {
                if self.sshForwardProcess?.isRunning == true {
                    if let sshPort = self.sshForwardPorts[serviceKey], sshPort > 0,
                       let localSSHURL = URL(string: "http://127.0.0.1:\(sshPort)\(cleanSuffix)") {
                        let hasHTTPSFallback = !trimmed.isEmpty
                        if await self.probeLocalHTTPServiceReachable(
                            port: sshPort,
                            path: targetProbePath,
                            timeoutSeconds: hasHTTPSFallback ? 1.8 : 3.0,
                            retries: hasHTTPSFallback ? 0 : 1
                        ) {
                            self.statusMessage = L("已在浏览器打开 \(displayLabel)。", "Opened \(displayLabel) in browser.")
                            NSWorkspace.shared.open(localSSHURL)
                            return
                        }
                    }
                    // 单项服务探测慢/超时时仅本次回退本地加密反代，绝不强杀仍存活的 SSH 隧道影响其余端口
                    self.sshForwardStatusNote = L(
                        "该服务 SSH 端口响应较慢，本次已自动回退本地加密反代",
                        "SSH port for this service was slow; using encrypted local proxy for this open"
                    )
                } else {
                    let fallbackNote = L(
                        "SSH 直连进程已断开，已自动回退本地加密反代",
                        "SSH local forward disconnected; falling back to encrypted local proxy"
                    )
                    self.stopSSHForward(preserveCooldown: true)
                    self.sshForwardLastAttemptAt = Date()
                    self.sshForwardStatusNote = fallbackNote
                }
            }

            guard !trimmed.isEmpty,
                  let baseURL = URL(string: trimmed),
                  baseURL.scheme?.lowercased() == "https",
                  let host = baseURL.host, !host.isEmpty else {
                let errMsg = L(missingZh, missingEn)
                self.comfyStatusMessage = errMsg
                self.statusMessage = errMsg
                return
            }

            let fallbackURLString = trimmed.hasSuffix("/")
                ? String(trimmed.dropLast()) + cleanSuffix
                : trimmed + cleanSuffix
            let fallbackURL = URL(string: fallbackURLString) ?? baseURL

            if pw.isEmpty {
                self.statusMessage = L("已在浏览器打开 \(displayLabel)。", "Opened \(displayLabel) in browser.")
                NSWorkspace.shared.open(fallbackURL)
                return
            }
            if let port = await self.configureLocalCanvasProxy(
                forEndpoint: activeEp,
                role: role,
                workspace: workspace,
                upstreamURL: trimmed,
                password: pw
            ),
               let localURL = URL(string: "http://127.0.0.1:\(port)\(cleanSuffix)") {
                self.statusMessage = L("已在浏览器打开 \(displayLabel)。", "Opened \(displayLabel) in browser.")
                NSWorkspace.shared.open(localURL)
                return
            }
            let warnMsg = L(
                "本地免密代理未能启动，已回退打开公网链接（需手动输入密码）",
                "Local auto-auth proxy unavailable; fell back to public URL"
            )
            self.comfyStatusMessage = warnMsg
            self.statusMessage = warnMsg
            NSWorkspace.shared.open(fallbackURL)
        }
    }

    func openSimpAIMainInBrowser() {
        openSimpAIServiceInBrowser(
            serviceKey: "simpai_main",
            buttonKey: "simpai_main",
            role: .simpaiMain,
            workspace: "simpai",
            rawURL: comfyPublicURL,
            pathSuffix: "/",
            probePath: "/simpai/health",
            serviceLabelZh: "SimpAI 主界面",
            serviceLabelEn: "SimpAI Main UI",
            missingZh: "SimpAI 主界面隧道地址无效或尚未就绪（需以 https:// 开头）",
            missingEn: "SimpAI Studio WebUI tunnel URL is not ready yet"
        )
    }

    func openSimpAICanvasInBrowser() {
        openSimpAIServiceInBrowser(
            serviceKey: "simpai_main",
            buttonKey: "simpai_canvas",
            role: .simpaiMain,
            workspace: "simpai",
            rawURL: comfyPublicURL,
            pathSuffix: "/canvas-workbench/app",
            probePath: "/simpai/health",
            serviceLabelZh: "无限画布",
            serviceLabelEn: "Infinite Canvas",
            missingZh: "SimpAI 无限画布地址尚未就绪，请先启动工作台",
            missingEn: "SimpAI Infinite Canvas URL is not ready yet"
        )
    }

    func openSimpAIEmbeddedComfyInBrowser() {
        openSimpAIServiceInBrowser(
            serviceKey: "simpai_comfy",
            buttonKey: "simpai_comfy",
            role: .simpaiComfy,
            workspace: "simpai_comfy",
            rawURL: simpaiComfyURL,
            pathSuffix: "/",
            probePath: "/system_stats",
            serviceLabelZh: "内置 ComfyUI",
            serviceLabelEn: "Embedded ComfyUI",
            missingZh: "内置 ComfyUI 节点画布尚未就绪，请等待端口 8187 启动完成",
            missingEn: "Embedded ComfyUI node canvas is not ready yet"
        )
    }

    func openForgeNeoInBrowser() {
        openSimpAIServiceInBrowser(
            serviceKey: "forge_neo",
            buttonKey: "forge_neo",
            role: .forgeNeo,
            workspace: "forge_neo",
            rawURL: forgeNeoURL,
            pathSuffix: "/",
            probePath: "/",
            serviceLabelZh: "Forge Neo",
            serviceLabelEn: "Forge Neo",
            missingZh: "Forge Neo 尚未启动完成，请先点击「启动 Forge Neo」",
            missingEn: "Forge Neo is not ready yet; click 'Start Forge Neo' first"
        )
    }

    func openComfyUIInBrowser(forEndpoint endpoint: String? = nil) {
        let cleanEp = endpoint?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let isTargetSpecific = !cleanEp.isEmpty
        let currentEp = currentManagedOrSelectedEndpoint()
        let targetIsCurrent = !isTargetSpecific || cleanEp == currentEp

        if targetIsCurrent && isSimpAIProfileSelected {
            openSimpAIMainInBrowser()
            return
        }

        let buttonKey = targetIsCurrent ? "comfy_main" : "comfy_\(cleanEp)"
        guard openingBrowserServiceKey != buttonKey else { return }

        let rawURL: String
        let pw: String
        let targetProfile: String
        if targetIsCurrent {
            rawURL = comfyPublicURL
            pw = adminPassword.isEmpty ? (managedCardsByEndpoint[cleanEp]?.adminPassword ?? "") : adminPassword
            targetProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
        } else {
            rawURL = comfyPublicURLForEndpoint(cleanEp)
            pw = managedCardsByEndpoint[cleanEp]?.adminPassword ?? ""
            targetProfile = Self.normalizeComfyWorkspaceProfile(
                cardSnapshotsByEndpoint[cleanEp]?.comfyWorkspaceProfile
                ?? managedCardsByEndpoint[cleanEp]?.comfyWorkspaceProfile
            )
        }

        let trimmed = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let url = URL(string: trimmed),
              url.scheme?.lowercased() == "https",
              let host = url.host, !host.isEmpty else {
            let errMsg = L(
                "ComfyUI 公网隧道地址无效或尚未就绪（需以 https:// 开头）",
                "ComfyUI public tunnel URL is invalid or not ready yet (must start with https://)"
            )
            if targetIsCurrent {
                comfyStatusMessage = errMsg
            }
            statusMessage = errMsg
            return
        }

        let resolvedEndpoint = isTargetSpecific ? cleanEp : proxyEndpointKey(for: nil)
        let role: LocalProxyServiceRole = (targetProfile == "simpai") ? .simpaiMain : .comfy
        isShowingDisconnectStatusBanner = false
        if pw.isEmpty {
            statusMessage = L("已在浏览器打开 ComfyUI 画布。", "Opened ComfyUI canvas in browser.")
            NSWorkspace.shared.open(url)
            return
        }
        openingBrowserServiceKey = buttonKey
        statusMessage = L("正在打开 ComfyUI 画布...", "Opening ComfyUI canvas...")
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                if self.openingBrowserServiceKey == buttonKey {
                    self.openingBrowserServiceKey = nil
                }
            }
            if let port = await self.configureLocalCanvasProxy(
                forEndpoint: resolvedEndpoint,
                role: role,
                workspace: targetProfile,
                upstreamURL: trimmed,
                password: pw
            ),
               let localURL = URL(string: "http://127.0.0.1:\(port)/") {
                self.statusMessage = L("已在浏览器打开 ComfyUI 画布。", "Opened ComfyUI canvas in browser.")
                NSWorkspace.shared.open(localURL)
                return
            }
            let warnMsg = L(
                "本地免密代理未能启动，已回退打开公网链接（需手动输入密码）",
                "Local auto-auth proxy unavailable; fell back to public URL"
            )
            if targetIsCurrent {
                self.comfyStatusMessage = warnMsg
            }
            self.statusMessage = warnMsg
            NSWorkspace.shared.open(url)
        }
    }

    private func preferredQuickFolderBaseURL() -> String {
        let cleanComfyPub = comfyPublicURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let comfyURL = URL(string: cleanComfyPub)
        let preferComfyTunnel = !isComfyWorkspaceSwitching
            && comfyRunning
            && comfyURL?.scheme?.lowercased() == "https"
            && !(comfyURL?.host ?? "").isEmpty
        var raw = preferComfyTunnel
            ? cleanComfyPub
            : (!normalizedBaseURL.isEmpty ? normalizedBaseURL : (comfyRunning && !isComfyWorkspaceSwitching ? cleanComfyPub : ""))
        raw = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while raw.hasSuffix("/") { raw.removeLast() }
        return raw
    }

    func openQuickFolderInBrowser(_ rootKey: String = "output") {
        let trimmed = preferredQuickFolderBaseURL()
        guard isConnected,
              !trimmed.isEmpty,
              let parsed = URL(string: trimmed),
              parsed.scheme?.lowercased() == "https",
              let host = parsed.host, !host.isEmpty else {
            let msg = isConnected
                ? L("公网隧道尚未就绪，请稍候再打开快速文件夹", "Tunnel URL is not ready yet; please wait before opening Quick Folders")
                : L("请先连接一个云端 GPU 实例，再打开快速文件夹", "Connect a cloud GPU instance before opening Quick Folders")
            self.comfyStatusMessage = msg
            self.statusMessage = msg
            return
        }
        let safeRoot = rootKey.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "output"
        let directURLString = "\(trimmed)/easycolab_files/?root=\(safeRoot)"
        let pw = adminPassword.trimmingCharacters(in: .whitespacesAndNewlines)
        let activeEp = proxyEndpointKey(for: nil)
        if pw.isEmpty, let directURL = URL(string: directURLString) {
            NSWorkspace.shared.open(directURL)
            return
        }
        Task { @MainActor [weak self] in
            guard let self else { return }
            if let port = await self.configureLocalCanvasProxy(
                forEndpoint: activeEp,
                role: .filebrowser,
                workspace: "filebrowser",
                upstreamURL: trimmed,
                password: pw
            ),
               let localURL = URL(string: "http://127.0.0.1:\(port)/easycolab_files/?root=\(safeRoot)") {
                NSWorkspace.shared.open(localURL)
                return
            }
            let warnMsg = L(
                "本地免密代理未能启动，已回退打开公网链接（需手动输入密码）",
                "Local auto-auth proxy unavailable; fell back to public URL"
            )
            self.comfyStatusMessage = warnMsg
            self.statusMessage = warnMsg
            if let fallbackURL = URL(string: directURLString) {
                NSWorkspace.shared.open(fallbackURL)
            }
        }
    }

    // MARK: - 自定义 HuggingFace 模型仓库注册与管理

    func loadPersistedCustomModels() {
        guard let data = UserDefaults.standard.data(forKey: customModelsDefaultsKey),
              let dtos = try? JSONDecoder().decode([CustomHFModelDTO].self, from: data) else { return }
        let filtered = dtos.filter { $0.repo_id.lowercased() != "minimaxai/minimax-h3-image" }
        customModels = filtered.map { OpenModelSpec.fromCustomDTO($0) }
        if filtered.count != dtos.count {
            savePersistedCustomModels()
        }
    }

    func savePersistedCustomModels() {
        let dtos: [CustomHFModelDTO] = customModels.map { spec in
            let modStr: String
            switch spec.modality {
            case .videoAudio, .video: modStr = "video_audio"
            case .image: modStr = "image"
            case .llmVLM, .comfyUI: modStr = "llm_vlm"
            }
            return CustomHFModelDTO(
                id: spec.id,
                name: spec.nameZh,
                repo_id: spec.repoId,
                include_pattern: spec.includePattern,
                modality: modStr,
                pipeline_arch: nil,
                category: spec.summaryZh,
                approx_size_gb: spec.approxSizeGB,
                is_custom: true
            )
        }
        if let data = try? JSONEncoder().encode(dtos) {
            UserDefaults.standard.set(data, forKey: customModelsDefaultsKey)
        }
    }

    func mergeRemoteCustomModels(_ remoteDTOs: [CustomHFModelDTO]) {
        let validRemote = remoteDTOs.filter { $0.repo_id.lowercased() != "minimaxai/minimax-h3-image" }
        var existingById: [String: OpenModelSpec] = [:]
        for item in customModels where item.repoId.lowercased() != "minimaxai/minimax-h3-image" {
            existingById[item.id] = item
        }
        for dto in validRemote {
            existingById[dto.id] = OpenModelSpec.fromCustomDTO(dto)
        }
        let orderedIds = validRemote.map { $0.id } + customModels.map { $0.id }.filter { id in !validRemote.contains(where: { $0.id == id }) }
        customModels = orderedIds.compactMap { existingById[$0] }
        savePersistedCustomModels()
    }

    func normalizeHFRepoId(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        for prefix in ["https://huggingface.co/", "http://huggingface.co/", "https://hf.co/", "http://hf.co/", "huggingface.co/", "hf.co/"] {
            if s.lowercased().hasPrefix(prefix) {
                s = String(s.dropFirst(prefix.count))
                break
            }
        }
        let parts = s.split(separator: "/").map(String.init)
        if parts.count >= 2 {
            return "\(parts[0])/\(parts[1])"
        }
        return s
    }

    func fetchTrendingHFModels(category: String? = nil, searchQuery: String = "", forceRefresh: Bool = false) async {
        let cat = (category ?? trendingHFCategory).trimmingCharacters(in: .whitespacesAndNewlines)
        let sq = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        if trendingHFCategory != cat {
            trendingHFCategory = cat
        }
        isLoadingTrendingHF = true
        defer { isLoadingTrendingHF = false }

        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/hf_trending")
            comps?.queryItems = [
                URLQueryItem(name: "category", value: cat),
                URLQueryItem(name: "limit", value: "12"),
                URLQueryItem(name: "hf_token", value: hfToken),
                URLQueryItem(name: "force_refresh", value: forceRefresh ? "true" : "false"),
                URLQueryItem(name: "search_query", value: sq)
            ]
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 12
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let dec = try? JSONDecoder().decode(HFTrendingAPIResponse.self, from: data),
                   let models = dec.models, !models.isEmpty {
                    trendingHFModels = models
                    return
                }
            }
        }

        let expandQS = "&expand[]=safetensors&expand[]=gguf&expand[]=likes&expand[]=downloads&expand[]=pipeline_tag&expand[]=tags&expand[]=gated"
        let encodedSQ = sq.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
        let searchQS = encodedSQ.isEmpty ? "" : "&search=\(encodedSQ)"

        let queryPaths: [String]
        switch cat {
        case "gguf":
            queryPaths = ["/api/models?sort=trendingScore&direction=-1&filter=gguf&limit=20\(searchQS)\(expandQS)"]
        case "llm":
            if sq.isEmpty {
                queryPaths = [
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit=18\(expandQS)",
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-text-to-text&limit=10\(expandQS)"
                ]
            } else {
                queryPaths = ["/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit=20\(searchQS)\(expandQS)"]
            }
        case "image_video":
            queryPaths = [
                "/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-to-image&limit=12\(searchQS)\(expandQS)",
                "/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-to-video&limit=10\(searchQS)\(expandQS)"
            ]
        default:
            queryPaths = ["/api/models?sort=trendingScore&direction=-1&limit=22\(searchQS)\(expandQS)"]
        }

        let tok = hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
        var parsed: [HFTrendingModelItem] = []
        var seen = Set<String>()

        for qpath in queryPaths {
            var rawArr: [[String: Any]]? = nil
            for host in ["https://huggingface.co", "https://hf-mirror.com"] {
                guard let url = URL(string: "\(host)\(qpath)") else { continue }
                var req = URLRequest(url: url)
                req.timeoutInterval = 10
                req.setValue("EasyColab-macOS/2.0", forHTTPHeaderField: "User-Agent")
                if !tok.isEmpty {
                    req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
                }
                if let (data, resp) = try? await URLSession.shared.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let arr = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] {
                    rawArr = arr
                    break
                }
            }
            guard let arr = rawArr else { continue }
            for obj in arr {
                let rid = ((obj["id"] as? String) ?? (obj["modelId"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                guard rid.contains("/"), !seen.contains(rid) else { continue }
                seen.insert(rid)
                let ridLow = rid.lowercased()
                let ptag = ((obj["pipeline_tag"] as? String) ?? "").lowercased()
                let tags = ((obj["tags"] as? [String]) ?? []).map { $0.lowercased() }
                let isGGUF = ridLow.contains("gguf") || tags.contains("gguf")
                let gatedVal = obj["gated"]
                let isGated: Bool = {
                    if let b = gatedVal as? Bool { return b }
                    if let s = gatedVal as? String {
                        let sl = s.lowercased()
                        return !sl.isEmpty && sl != "false" && sl != "0" && sl != "none"
                    }
                    return false
                }()
                if sq.isEmpty && cat == "all" && !isGGUF {
                    if UNSUPPORTED_HF_PIPELINE_TAGS.contains(ptag) { continue }
                    if !ptag.isEmpty && !SUPPORTED_TRENDING_PIPELINE_TAGS.contains(ptag) { continue }
                    if ptag.isEmpty && !tags.contains("transformers") && !tags.contains("diffusers") && !tags.contains("text-generation") {
                        continue
                    }
                }
                let modality: String
                if ptag.contains("video") || tags.contains("text-to-video") || tags.contains("image-to-video") {
                    modality = "video_audio"
                } else if ptag.contains("text-to-image") || ptag.contains("image-to-image") || (tags.contains("diffusers") && !isGGUF) {
                    modality = "image"
                } else {
                    modality = "llm_vlm"
                }
                let shortName = rid.split(separator: "/").last.map(String.init) ?? rid
                let sizing = analyzeHFModelSizing(obj, repoId: rid, isGGUF: isGGUF)
                parsed.append(HFTrendingModelItem(
                    repo_id: rid,
                    name: shortName,
                    pipeline_tag: ptag.isEmpty ? (isGGUF ? "gguf" : "text-generation") : ptag,
                    modality: modality,
                    is_gguf: isGGUF,
                    is_gated: isGated,
                    suggested_pattern: isGGUF ? "*Q4_K_M*.gguf" : "",
                    likes: (obj["likes"] as? Int) ?? 0,
                    downloads: (obj["downloads"] as? Int) ?? 0,
                    param_count: sizing.paramCount,
                    param_label: sizing.paramLabel,
                    est_vram_gb: sizing.estVramGb,
                    deploy_status: sizing.deployStatus,
                    deploy_label_zh: sizing.deployZh,
                    deploy_label_en: sizing.deployEn
                ))
                if parsed.count >= 12 { break }
            }
            if parsed.count >= 12 { break }
        }
        if !parsed.isEmpty || !sq.isEmpty {
            trendingHFModels = parsed
        }
    }

    func fetchHFModelDetail(repoId: String) async {
        let cleanId = normalizeHFRepoId(repoId)
        guard cleanId.contains("/"), cleanId.split(separator: "/").count == 2 else {
            hfModelDetailErrorMessage = L(
                "请输入合法的 HuggingFace 仓库地址（格式：owner/repo）",
                "Please enter a valid HuggingFace Repo ID (format: owner/repo)"
            )
            return
        }
        activeHFModelDetail = nil
        hfModelDetailErrorMessage = ""
        showHFModelDetailOverlay = true
        isLoadingHFModelDetail = true
        defer { isLoadingHFModelDetail = false }

        let base = normalizedBaseURL
        let tok = hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/hf_model_detail")
            comps?.queryItems = [
                URLQueryItem(name: "repo_id", value: cleanId),
                URLQueryItem(name: "hf_token", value: tok)
            ]
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 14
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   var dec = try? JSONDecoder().decode(HFModelDetailInfo.self, from: data),
                   dec.ok == true {
                    dec.readme_excerpt = cleanHFReadmeExcerpt(dec.readme_excerpt)
                    activeHFModelDetail = dec
                    return
                }
            }
        }

        // Offline / direct HuggingFace API fallback
        var metaObj: [String: Any]? = nil
        var lastHTTPStatus: Int = 0
        for host in ["https://huggingface.co", "https://hf-mirror.com"] {
            guard let url = URL(string: "\(host)/api/models/\(cleanId)?blobs=true") else { continue }
            var req = URLRequest(url: url)
            req.timeoutInterval = 12
            req.setValue("EasyColab-macOS/2.0", forHTTPHeaderField: "User-Agent")
            if !tok.isEmpty {
                req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
            }
            if let (data, resp) = try? await URLSession.shared.data(for: req) {
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                lastHTTPStatus = code
                if code == 200,
                   let dict = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                    metaObj = dict
                    break
                }
            }
        }
        guard let meta = metaObj else {
            if lastHTTPStatus == 401 || lastHTTPStatus == 403 {
                hfModelDetailErrorMessage = L(
                    "无权访问 \(cleanId) (HTTP \(lastHTTPStatus))：若为受限/私有模型，请填写 HF Token 并先在 HuggingFace 主页同意协议。",
                    "Access denied for \(cleanId) (HTTP \(lastHTTPStatus)): provide an HF Token and accept the repo license on HuggingFace."
                )
            } else if lastHTTPStatus == 404 {
                hfModelDetailErrorMessage = L(
                    "未在 HuggingFace 找到仓库 \(cleanId) (HTTP 404)，请核对拼写。",
                    "Repository \(cleanId) was not found on HuggingFace (HTTP 404)."
                )
            } else {
                hfModelDetailErrorMessage = L(
                    "获取 \(cleanId) 模型详情失败，请检查网络连接后重试。",
                    "Failed to fetch model details for \(cleanId). Check your network and try again."
                )
            }
            return
        }

        let rid = ((meta["id"] as? String) ?? (meta["modelId"] as? String) ?? cleanId).trimmingCharacters(in: .whitespacesAndNewlines)
        let ridLow = rid.lowercased()
        let ptag = ((meta["pipeline_tag"] as? String) ?? "").lowercased()
        let tags = ((meta["tags"] as? [String]) ?? []).map { $0.lowercased() }
        let ggufDict = meta["gguf"] as? [String: Any]
        let isGGUF = ridLow.contains("gguf") || tags.contains("gguf") || (ggufDict != nil && !(ggufDict?.isEmpty ?? true))
        let gatedVal = meta["gated"]
        let isGated: Bool = {
            if let b = gatedVal as? Bool { return b }
            if let s = gatedVal as? String {
                let sl = s.lowercased()
                return !sl.isEmpty && sl != "false" && sl != "0" && sl != "none"
            }
            return false
        }()
        let modality: String
        if ptag.contains("video") || tags.contains("text-to-video") || tags.contains("image-to-video") {
            modality = "video_audio"
        } else if ptag.contains("text-to-image") || ptag.contains("image-to-image") || (tags.contains("diffusers") && !isGGUF) {
            modality = "image"
        } else {
            modality = "llm_vlm"
        }
        let cardData = meta["cardData"] as? [String: Any]
        let configData = meta["config"] as? [String: Any]

        var lic = (cardData?["license"] as? String) ?? ""
        if lic.isEmpty, let licArr = cardData?["license"] as? [String] {
            lic = licArr.joined(separator: ", ")
        }
        if lic.isEmpty { lic = L("未标注 (见模型页)", "Unspecified") }

        var baseModel = (cardData?["base_model"] as? String) ?? ""
        if baseModel.isEmpty, let bmArr = cardData?["base_model"] as? [String] {
            baseModel = bmArr.prefix(2).joined(separator: ", ")
        }

        var archStr = ""
        if let archs = configData?["architectures"] as? [String], let first = archs.first {
            archStr = first
        } else if let gArch = ggufDict?["architecture"] as? String {
            archStr = gArch
        } else if let mType = configData?["model_type"] as? String {
            archStr = mType
        }
        let ctxLen = (ggufDict?["context_length"] as? NSNumber)?.intValue ?? 0
        let langs: [String] = {
            if let arr = cardData?["language"] as? [String] { return Array(arr.prefix(8)) }
            if let s = cardData?["language"] as? String { return [s] }
            return []
        }()
        let usedStorageBytes = (meta["usedStorage"] as? NSNumber)?.doubleValue ?? 0.0
        let usedStorageGb = usedStorageBytes > 0 ? ((usedStorageBytes / 1_073_741_824.0) * 100).rounded() / 100 : 0.0

        var weightFiles: [HFModelWeightFileItem] = []
        var totalWeightFilesGb: Double = 0.0
        if let sibs = meta["siblings"] as? [[String: Any]] {
            for sib in sibs {
                let fname = ((sib["rfilename"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let fl = fname.lowercased()
                guard fl.hasSuffix(".gguf") || fl.hasSuffix(".safetensors") || fl.hasSuffix(".bin") || fl.hasSuffix(".pth") else { continue }
                let lfs = sib["lfs"] as? [String: Any]
                let fBytes = (sib["size"] as? NSNumber)?.doubleValue ?? (lfs?["size"] as? NSNumber)?.doubleValue ?? 0.0
                let sizeGb = fBytes > 0 ? ((fBytes / 1_073_741_824.0) * 100).rounded() / 100 : 0.0
                totalWeightFilesGb += sizeGb
                let vramNeed = sizeGb > 0 ? ((sizeGb * 1.12 + 1.0) * 10).rounded() / 10 : 0.0
                let fStatus: String
                let fZh: String
                let fEn: String
                if vramNeed <= 0 {
                    fStatus = "unknown"; fZh = "体积待测"; fEn = "Size TBD"
                } else if vramNeed <= 14.5 {
                    fStatus = "great"; fZh = "T4(15G)可跑"; fEn = "T4 15G Ready"
                } else if vramNeed <= 22.5 {
                    fStatus = "good"; fZh = "L4(24G)可跑"; fEn = "L4 24G Ready"
                } else if vramNeed <= 39.0 {
                    fStatus = "a100"; fZh = "需A100(40G)"; fEn = "A100 40G"
                } else if vramNeed <= 78.0 {
                    fStatus = "heavy"; fZh = "需A100(80G)"; fEn = "A100 80G"
                } else {
                    fStatus = "too_large"; fZh = "超单卡显存"; fEn = ">80G VRAM"
                }
                weightFiles.append(HFModelWeightFileItem(
                    filename: fname,
                    size_gb: sizeGb,
                    fit_status: fStatus,
                    fit_zh: fZh,
                    fit_en: fEn
                ))
                if weightFiles.count >= 36 { break }
            }
        }

        let fallbackGb = (!isGGUF && totalWeightFilesGb > 0) ? totalWeightFilesGb : usedStorageGb
        let sizing = analyzeHFModelSizing(meta, repoId: rid, isGGUF: isGGUF, fallbackStorageGb: fallbackGb)

        var readmeExcerpt = ""
        for host in ["https://huggingface.co", "https://hf-mirror.com"] {
            guard let rURL = URL(string: "\(host)/\(rid)/raw/main/README.md") else { continue }
            var rReq = URLRequest(url: rURL)
            rReq.timeoutInterval = 6
            rReq.setValue("EasyColab-macOS/2.0", forHTTPHeaderField: "User-Agent")
            if !tok.isEmpty {
                rReq.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
            }
            if let (rData, rResp) = try? await URLSession.shared.data(for: rReq),
               (rResp as? HTTPURLResponse)?.statusCode == 200,
               let rawMd = String(data: rData.prefix(32768), encoding: .utf8) {
                readmeExcerpt = cleanHFReadmeExcerpt(rawMd)
                if !readmeExcerpt.isEmpty { break }
            }
        }

        let shortName = rid.split(separator: "/").last.map(String.init) ?? rid
        let ownerName = (meta["author"] as? String) ?? (rid.split(separator: "/").first.map(String.init) ?? "")
        let lastMod = String(((meta["lastModified"] as? String) ?? "").prefix(10))

        activeHFModelDetail = HFModelDetailInfo(
            ok: true,
            repo_id: rid,
            name: shortName,
            author: ownerName,
            pipeline_tag: ptag.isEmpty ? (isGGUF ? "gguf" : "text-generation") : ptag,
            modality: modality,
            is_gguf: isGGUF,
            is_gated: isGated,
            license: lic,
            base_model: baseModel,
            architecture: archStr,
            context_length: ctxLen,
            languages: langs,
            likes: (meta["likes"] as? Int) ?? 0,
            downloads: (meta["downloads"] as? Int) ?? 0,
            last_modified: lastMod,
            used_storage_gb: usedStorageGb,
            param_count: sizing.paramCount,
            param_label: sizing.paramLabel,
            est_vram_gb: sizing.estVramGb,
            deploy_status: sizing.deployStatus,
            deploy_label_zh: sizing.deployZh,
            deploy_label_en: sizing.deployEn,
            weight_files: weightFiles,
            readme_excerpt: readmeExcerpt
        )
    }

    func registerCustomHFModel(autoDownload: Bool = false) async {
        let repo = normalizeHFRepoId(customRepoInput)
        guard repo.contains("/"), repo.split(separator: "/").count == 2 else {
            customModelErrorMessage = L(
                "请输入合法的 HuggingFace 仓库地址（格式：作者/仓库名，如 unsloth/Qwen3.8-27B-GGUF）",
                "Please enter a valid HuggingFace Repo ID (format: owner/repo, e.g. unsloth/Qwen3.8-27B-GGUF)"
            )
            return
        }
        customModelErrorMessage = ""
        isRegisteringCustomModel = true
        defer { isRegisteringCustomModel = false }

        let inc = customIncludePatternInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let customName = customDisplayNameInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let modPref = customModalityInput

        if repo.lowercased() == "minimaxai/minimax-h3-image" && inc.isEmpty,
           let builtinSpec = OPEN_MODEL_CATALOG.first(where: { $0.id == "minimax_h3_image" }) {
            customModels.removeAll { $0.repoId.lowercased() == "minimaxai/minimax-h3-image" }
            savePersistedCustomModels()
            switchSelectedModel(builtinSpec)
            showAddCustomModelSheet = false
            customRepoInput = ""
            customIncludePatternInput = ""
            customDisplayNameInput = ""
            statusMessage = L(
                "已切换至内置专属引擎「MiniMax-H3-Image (33B · 4K)」（支持 6 步原生 4K ModularPipeline 与编码器零拷贝共享）！",
                "Switched to built-in dedicated engine 'MiniMax-H3-Image (33B · 4K)' (6-step native 4K ModularPipeline + shared encoder)!"
            )
            if autoDownload && isConnected {
                await startRemoteDownloadWeights()
            }
            return
        }

        let base = normalizedBaseURL
        if isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/custom_model/register") {
            do {
                let decoded: ColabStatusResponse = try await performAdminJSON(
                    url: url,
                    method: "POST",
                    jsonBody: [
                        "repo_id": repo,
                        "include_pattern": inc,
                        "custom_name": customName,
                        "display_name": customName,
                        "modality": modPref,
                        "modality_hint": modPref,
                        "hf_token": hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
                    ],
                    timeout: 35
                )
                if decoded.action_ok == false {
                    let srvMsg = decoded.action_message ?? ""
                    if !srvMsg.contains("all_rfilenames") {
                        customModelErrorMessage = srvMsg.isEmpty ? L("无法解析该 HuggingFace 仓库", "Failed to resolve HuggingFace repository") : srvMsg
                        return
                    }
                } else {
                    applyStatusResponse(decoded)
                    if let reg = decoded.registered_model {
                        let spec = OpenModelSpec.fromCustomDTO(reg)
                        if let idx = customModels.firstIndex(where: { $0.id == spec.id }) {
                            customModels[idx] = spec
                        } else {
                            customModels.append(spec)
                        }
                        savePersistedCustomModels()
                        switchSelectedModel(spec)
                    }
                    if let am = decoded.action_message, !am.isEmpty {
                        statusMessage = am
                    }
                    showAddCustomModelSheet = false
                    customRepoInput = ""
                    customIncludePatternInput = ""
                    customDisplayNameInput = ""
                    if autoDownload {
                        await startRemoteDownloadWeights()
                    }
                    return
                }
            } catch let adminErr as AdminAPIError {
                if case .unauthorized = adminErr {
                    customModelErrorMessage = adminErr.localizedDescription
                    return
                }
                // 若远端旧版 (404) 或其他服务端波动，回退为本地先注册
            } catch {
                // 若远端旧版或网络波动，回退为本地先注册
            }
        }

        let slugBase = (repo + (inc.isEmpty ? "" : "_\(inc)"))
            .lowercased()
            .replacingOccurrences(of: "[^a-z0-9]+", with: "_", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "_"))
        let modelId = "custom_" + String(slugBase.prefix(40))
        let resolvedMod: String
        if modPref == "auto" {
            let lower = (repo + " " + inc).lowercased()
            if lower.contains("flux") || lower.contains("image") || lower.contains("sdxl") || lower.contains("z-image") {
                resolvedMod = "image"
            } else if lower.contains("video") || lower.contains("wan") || lower.contains("ltx") || lower.contains("minimax") || lower.contains("hunyuan") {
                resolvedMod = "video_audio"
            } else {
                resolvedMod = "llm_vlm"
            }
        } else {
            resolvedMod = modPref
        }
        let repoShort = String(repo.split(separator: "/").last ?? Substring(repo))
        let finalName = customName.isEmpty ? (inc.isEmpty ? repoShort : "\(repoShort) (\(inc))") : customName
        let archGuess = (repo.lowercased().contains("gguf") || inc.lowercased().contains(".gguf")) ? "gguf" : (resolvedMod == "image" ? "diffusers_image" : "transformers")
        let dto = CustomHFModelDTO(
            id: modelId,
            name: finalName,
            repo_id: repo,
            include_pattern: inc,
            modality: resolvedMod,
            pipeline_arch: archGuess,
            category: "自定义 HuggingFace 仓库 (\(repo))",
            approx_size_gb: 0.0,
            is_custom: true
        )
        let spec = OpenModelSpec.fromCustomDTO(dto)
        if let idx = customModels.firstIndex(where: { $0.id == spec.id }) {
            customModels[idx] = spec
        } else {
            customModels.append(spec)
        }
        savePersistedCustomModels()
        switchSelectedModel(spec)
        showAddCustomModelSheet = false
        customRepoInput = ""
        customIncludePatternInput = ""
        customDisplayNameInput = ""
        statusMessage = L(
            "已添加自定义模型「\(finalName)」(\(repo))，连接 Colab 后即可并发拉取至 Google Drive。",
            "Added custom model '\(finalName)' (\(repo)). Connect to Colab to download weights to Google Drive."
        )
    }

    func removeCustomHFModel(_ spec: OpenModelSpec) async {
        guard spec.isCustom else { return }
        customModels.removeAll { $0.id == spec.id }
        savePersistedCustomModels()
        if selectedModelId == spec.id {
            switchSelectedModel(OPEN_MODEL_CATALOG[0])
        }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/custom_model/remove") else { return }
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: [
                    "model_id": spec.id,
                    "delete_weights": false
                ],
                timeout: 20
            )
            applyStatusResponse(decoded)
        } catch {
            statusMessage = L(
                "远端移除自定义模型记录失败: \(error.localizedDescription)",
                "Failed to remove custom model on Colab: \(error.localizedDescription)"
            )
        }
    }

    private func clearTransientWorkspaceRuntimeState(forEndpoint endpointKey: String) {
        comfyRunning = false
        comfyStarting = false
        comfyPublicURL = ""
        simpaiComfyURL = ""
        simpaiComfyReady = false
        forgeNeoRunning = false
        forgeNeoStarting = false
        forgeNeoURL = ""
        forgeNeoStatus = ""
        remoteSimpAIMainPort = 28186
        remoteSimpAIComfyPort = 8187
        remoteForgeNeoPort = 27861
        comfyProgress = 0.0
        comfyPrewarmState = "idle"
        comfyPrewarmMessage = ""
        comfyQueueRunning = 0
        comfyQueuePending = 0
        clearPendingComfyStart(bumpGeneration: true)
        lastRemoteActiveProfile = nil
        lastSyncedRemotePrewarmGroups = nil

        if let ep = currentManagedOrSelectedEndpoint(),
           var conn = managedCardsByEndpoint[ep],
           !conn.comfyPublicURL.isEmpty {
            conn.comfyPublicURL = ""
            managedCardsByEndpoint[ep] = conn
            persistManagedCards()
        }
        stopSSHForward()
        stopWorkspaceProxies(forEndpoint: endpointKey)
        retargetOrClearFilebrowserProxy(forEndpoint: endpointKey)
    }

    func switchComfyWorkspaceProfile(_ profile: String, silent: Bool = false) async {
        guard !isComfyWorkspaceSwitching else { return }
        let normalized = Self.normalizeComfyWorkspaceProfile(profile)
        let prevProfile = comfyWorkspaceProfile
        let prevPersistRoot = comfyPersistRoot

        if !isConnected {
            comfyWorkspaceProfile = normalized
            comfyPersistRoot = Self.defaultComfyPersistRoot(for: normalized)
            remoteComfyProfileSynced = false
            return
        }

        let base = normalizedBaseURL
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/profile") else { return }
        let activeEp = proxyEndpointKey(for: nil)

        localComfySwitchGeneration += 1
        let mySwitchGen = localComfySwitchGeneration
        isSwitchingComfyProfile = true
        defer {
            if localComfySwitchGeneration == mySwitchGen {
                isSwitchingComfyProfile = false
            }
        }

        // 先清掉旧工作区运行态、代理与 SSH 通道，杜绝垂死旧画布 URL 泄漏到新工作区 UI
        clearTransientWorkspaceRuntimeState(forEndpoint: activeEp)
        comfyWorkspaceProfile = normalized
        comfyPersistRoot = Self.defaultComfyPersistRoot(for: normalized)
        remoteComfyProfileSynced = true
        lastComfyProfileSyncAttemptAt = Date()

        let switchingTip: String
        switch normalized {
        case "simpai":
            switchingTip = L("正在停止旧工作区并切换至 SimpAI 全能工作台...", "Stopping active workspace & switching to SimpAI Studio...")
        case "allinone":
            switchingTip = L("正在停止旧工作区并切换至全能整合工作区...", "Stopping active workspace & switching to All-in-One...")
        case "h3":
            switchingTip = L("正在停止旧工作区并切换至 MiniMax H3 独立工作区...", "Stopping active workspace & switching to MiniMax H3...")
        case "qwen21":
            switchingTip = L("正在停止旧工作区并切换至 Qwen 2.1 独立工作区...", "Stopping active workspace & switching to Qwen 2.1...")
        case "sdxl":
            switchingTip = L("正在停止旧工作区并切换至 SDXL 主力工作区...", "Stopping active workspace & switching to SDXL workspace...")
        default:
            switchingTip = L("正在停止旧工作区并切换至 \(normalized) 工作区...", "Stopping active workspace & switching to \(normalized)...")
        }
        resetSSHForwardCooldown()
        if !silent {
            isShowingDisconnectStatusBanner = false
            statusMessage = switchingTip
            comfyStatusMessage = switchingTip
        }

        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: ["profile": normalized],
                timeout: 120
            )
            guard base == normalizedBaseURL, localComfySwitchGeneration == mySwitchGen else { return }
            if decoded.action_ok == false {
                isSwitchingComfyProfile = false
                if let remoteProf = decoded.comfyui?.active_profile, !remoteProf.isEmpty {
                    let normRemote = Self.normalizeComfyWorkspaceProfile(remoteProf)
                    comfyWorkspaceProfile = normRemote
                    comfyPersistRoot = (decoded.comfyui?.persist_root?.isEmpty == false)
                        ? decoded.comfyui!.persist_root!
                        : Self.defaultComfyPersistRoot(for: normRemote)
                } else {
                    comfyWorkspaceProfile = prevProfile
                    comfyPersistRoot = prevPersistRoot
                }
                remoteComfyProfileSynced = true
                applyStatusResponse(decoded)
                let errMsg = decoded.action_message ?? L("切换 ComfyUI 工作区失败", "Failed to switch ComfyUI workspace")
                if !silent {
                    statusMessage = errMsg
                    comfyStatusMessage = errMsg
                }
                return
            }
            remoteComfyProfileSynced = true
            isSwitchingComfyProfile = false
            applyStatusResponse(decoded)
            if !silent, let msg = decoded.action_message, !msg.isEmpty {
                statusMessage = msg
                comfyStatusMessage = msg
            }
        } catch let adminErr as AdminAPIError {
            guard base == normalizedBaseURL, localComfySwitchGeneration == mySwitchGen else { return }
            isSwitchingComfyProfile = false
            remoteComfyProfileSynced = true
            if case .httpStatus(let code, _) = adminErr, code == 404 || code == 405 || code == 501 {
                comfyWorkspaceProfile = prevProfile
                comfyPersistRoot = prevPersistRoot
                if !silent {
                    let errMsg = L(
                        "切换 ComfyUI 工作区失败: \(adminErr.localizedDescription)",
                        "Failed to switch ComfyUI workspace: \(adminErr.localizedDescription)"
                    )
                    statusMessage = errMsg
                    comfyStatusMessage = errMsg
                }
                return
            }
            // 超时或网关抖动时，服务端可能仍在或已完成切换：主动查询远端真实状态对齐，绝不盲目回滚触发二次覆写
            await checkColabStatus(silent: true)
            guard base == normalizedBaseURL, localComfySwitchGeneration == mySwitchGen else { return }
            if !isConnected {
                comfyWorkspaceProfile = prevProfile
                comfyPersistRoot = prevPersistRoot
            }
            if !silent {
                let errMsg = L(
                    "切换请求超时或网络抖动（已同步服务端真实状态）: \(adminErr.localizedDescription)",
                    "Switch request timed out or hit a network error (reconciled with server state): \(adminErr.localizedDescription)"
                )
                statusMessage = errMsg
                comfyStatusMessage = errMsg
            }
        } catch {
            guard base == normalizedBaseURL, localComfySwitchGeneration == mySwitchGen else { return }
            isSwitchingComfyProfile = false
            remoteComfyProfileSynced = true
            await checkColabStatus(silent: true)
            guard base == normalizedBaseURL, localComfySwitchGeneration == mySwitchGen else { return }
            if !isConnected {
                comfyWorkspaceProfile = prevProfile
                comfyPersistRoot = prevPersistRoot
            }
            if !silent {
                let errMsg = L(
                    "切换请求超时或中断（已同步服务端真实状态）: \(error.localizedDescription)",
                    "Switch request interrupted (reconciled with server state): \(error.localizedDescription)"
                )
                statusMessage = errMsg
                comfyStatusMessage = errMsg
            }
        }
    }

    func startRemoteComfyUI(forceRestart: Bool = false, autoOpenBrowser: Bool = true) async {
        guard !comfyStarting, !isComfyWorkspaceSwitching else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/start") else {
            let errMsg = L(
                "请先唤醒或连接云端 G4 实例后再启动 ComfyUI。",
                "Please wake or connect to a cloud G4 instance before starting ComfyUI."
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            return
        }
        let startedProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
        if comfyWorkspaceProfile != startedProfile {
            comfyWorkspaceProfile = startedProfile
        }
        let isSimpAI = (startedProfile == "simpai")
        let activeEp = proxyEndpointKey(for: nil)

        resetSSHForwardCooldown()
        let myStartGen = beginPendingComfyStart(startedProfile)
        defer {
            if localComfyStartGeneration == myStartGen && pendingComfyStartProfile == startedProfile && !comfyStarting && !remoteComfySwitching {
                clearPendingComfyStart()
            }
        }
        if forceRestart || (lastRemoteActiveProfile != nil && lastRemoteActiveProfile != startedProfile) {
            comfyRunning = false
            comfyPublicURL = ""
            simpaiComfyURL = ""
            simpaiComfyReady = false
            forgeNeoRunning = false
            forgeNeoURL = ""
            stopSSHForward()
            stopWorkspaceProxies(forEndpoint: activeEp)
            retargetOrClearFilebrowserProxy(forEndpoint: activeEp)
        }
        comfyStarting = true
        comfyProgress = 0.04
        let tip: String
        if isSimpAI {
            tip = forceRestart
                ? L("正在重启 SimpAI 全能工作台与内置 ComfyUI...", "Restarting SimpAI Studio & embedded ComfyUI...")
                : L("正在部署 SimpAI 全能工作台并恢复云盘状态与模型...", "Deploying SimpAI Studio & restoring Drive state and models...")
        } else {
            tip = forceRestart
                ? L("正在重启云端 ComfyUI 并重新加载自定义节点...", "Restarting cloud ComfyUI & reloading custom nodes...")
                : L("正在部署云端 ComfyUI 并挂载 Google Drive 持久化软链...", "Deploying cloud ComfyUI & mounting Google Drive persistence symlinks...")
        }
        comfyStatusMessage = tip
        if autoOpenBrowser {
            isShowingDisconnectStatusBanner = false
            statusMessage = tip
        }

        do {
            var startBody: [String: Any] = [
                "unload_existing": comfyUnloadOthersOnStart,
                "force_restart": forceRestart,
                "profile": startedProfile,
                "prewarm_model": prewarmComfyModelsOnStart,
                "hf_token": hfToken,
                "hf_repo": comfyHFModelRepo
            ]
            if startedProfile == "allinone" {
                startBody["prewarm_groups"] = orderedAllInOnePrewarmGroups
            }
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: startBody,
                timeout: 45
            )
            guard base == normalizedBaseURL, localComfyStartGeneration == myStartGen else { return }
            if decoded.action_ok == false {
                comfyStarting = false
                comfyProgress = 0.0
                clearPendingComfyStart()
                let errMsg = decoded.action_message ?? L("启动工作台请求被拒绝", "Workspace start request failed")
                comfyStatusMessage = errMsg
                statusMessage = errMsg
                return
            }
            pendingComfyStartAwaitingServerAck = false
            let sawInitialStarting = (decoded.comfyui?.is_starting ?? false)
                || (decoded.comfyui?.is_running ?? false)
                || (decoded.comfyui?.is_switching ?? false)
            applyStatusResponse(decoded)
            if !sawInitialStarting && !remoteComfySwitching {
                comfyStarting = true
                if pendingComfyStartProfile == nil {
                    pendingComfyStartProfile = startedProfile
                    pendingComfyStartRequestedAt = Date()
                }
            }

            // 持续轮询直到启动完成并拿到公网画布地址（SimpAI 最长 720s，普通 ComfyUI 最长 300s）
            let maxPollIterations = isSimpAI ? 480 : 200
            for pollIdx in 0..<maxPollIterations {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                guard localComfyStartGeneration == myStartGen else { return }
                guard isConnected, base == normalizedBaseURL else {
                    if base == normalizedBaseURL {
                        comfyStarting = false
                        clearPendingComfyStart()
                    }
                    return
                }
                guard !isSwitchingAwayFromProfile(startedProfile),
                      Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile) == startedProfile else {
                    if pendingComfyStartProfile == startedProfile {
                        clearPendingComfyStart()
                    }
                    return
                }
                await checkColabStatus(silent: true)
                guard base == normalizedBaseURL, localComfyStartGeneration == myStartGen else { return }
                guard !isSwitchingAwayFromProfile(startedProfile),
                      Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile) == startedProfile else {
                    if pendingComfyStartProfile == startedProfile {
                        clearPendingComfyStart()
                    }
                    return
                }
                let userBusyElsewhere = isGenerating || isDownloadingWeights || isLoadingModel
                if autoOpenBrowser || !userBusyElsewhere {
                    statusMessage = comfyStatusMessage
                }
                let confirmedActiveProfile = lastRemoteActiveProfile.map {
                    Self.normalizeComfyWorkspaceProfile($0) == startedProfile
                } ?? true
                if !remoteComfySwitching && comfyRunning && !comfyPublicURL.isEmpty && !comfyStarting && confirmedActiveProfile {
                    clearPendingComfyStart()
                    if autoOpenBrowser || !userBusyElsewhere {
                        statusMessage = isSimpAI
                            ? L(
                                "SimpAI 全能工作台已就绪！正在为您在浏览器中打开主界面...",
                                "SimpAI Studio is ready! Opening Main UI in your browser..."
                            )
                            : L(
                                "ComfyUI 全屏节点工作台已就绪！正在为您在浏览器中打开画布...",
                                "ComfyUI fullscreen node canvas is ready! Opening in your browser..."
                            )
                    }
                    if autoOpenBrowser {
                        openComfyUIInBrowser()
                    }
                    return
                }
                if !remoteComfySwitching && !comfyStarting && !comfyRunning && (sawInitialStarting || pollIdx >= 2) {
                    clearPendingComfyStart()
                    if !comfyStatusMessage.isEmpty && (autoOpenBrowser || !userBusyElsewhere) {
                        statusMessage = comfyStatusMessage
                    }
                    return
                }
            }
            guard base == normalizedBaseURL,
                  localComfyStartGeneration == myStartGen,
                  !isSwitchingAwayFromProfile(startedProfile),
                  Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile) == startedProfile else {
                return
            }
            if comfyStarting || remoteComfySwitching {
                comfyStarting = false
                clearPendingComfyStart()
                let timeoutTip = isSimpAI
                    ? L(
                        "等待 SimpAI 全能工作台启动超时，请查看右侧运行日志。",
                        "Timed out waiting for SimpAI Studio to start. Check Run Logs for details."
                    )
                    : L(
                        "等待 ComfyUI 启动超时，请查看右侧运行日志。",
                        "Timed out waiting for ComfyUI to start. Check Run Logs for details."
                    )
                comfyStatusMessage = timeoutTip
                statusMessage = timeoutTip
            }
        } catch {
            guard base == normalizedBaseURL, localComfyStartGeneration == myStartGen else { return }
            comfyStarting = false
            clearPendingComfyStart()
            let errMsg = isSimpAI
                ? L(
                    "启动 SimpAI 请求失败: \(error.localizedDescription)",
                    "Failed to start SimpAI Studio: \(error.localizedDescription)"
                )
                : L(
                    "启动 ComfyUI 请求失败: \(error.localizedDescription)",
                    "Failed to start ComfyUI: \(error.localizedDescription)"
                )
            comfyStatusMessage = errMsg
            statusMessage = errMsg
        }
    }

    func stopRemoteComfyUI() async {
        guard !isComfyWorkspaceSwitching else { return }
        let activeEp = proxyEndpointKey(for: nil)
        let base = normalizedBaseURL
        let wasSimpAI = isSimpAIProfileSelected

        comfyRunning = false
        comfyStarting = false
        comfyPublicURL = ""
        simpaiComfyURL = ""
        simpaiComfyReady = false
        forgeNeoRunning = false
        forgeNeoStarting = false
        forgeNeoURL = ""
        remoteSimpAIMainPort = 28186
        remoteSimpAIComfyPort = 8187
        remoteForgeNeoPort = 27861
        clearPendingComfyStart(bumpGeneration: true)
        stopWorkspaceProxies(forEndpoint: activeEp)
        stopSSHForward()
        retargetOrClearFilebrowserProxy(forEndpoint: activeEp)

        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/stop") else { return }
        let tip = wasSimpAI
            ? L(
                "正在同步 SimpAI 状态至 Google Drive 并停止工作台...",
                "Syncing SimpAI state to Google Drive and stopping studio..."
            )
            : L(
                "正在同步自定义节点与工作流到 Google Drive 并停止 ComfyUI...",
                "Syncing custom nodes & workflows to Google Drive and stopping ComfyUI..."
            )
        statusMessage = tip
        comfyStatusMessage = tip
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                timeout: 90
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            statusMessage = comfyStatusMessage
        } catch {
            guard base == normalizedBaseURL else { return }
            let errMsg = wasSimpAI
                ? L(
                    "停止 SimpAI 失败: \(error.localizedDescription)",
                    "Failed to stop SimpAI Studio: \(error.localizedDescription)"
                )
                : L(
                    "停止 ComfyUI 失败: \(error.localizedDescription)",
                    "Failed to stop ComfyUI: \(error.localizedDescription)"
                )
            comfyStatusMessage = errMsg
            statusMessage = errMsg
        }
    }

    func triggerRemoteComfyPrewarmNow() async {
        guard !isTriggeringComfyPrewarm else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/prewarm") else {
            let errMsg = L("请先连接云端实例后再预热模型。", "Please connect to a cloud instance before prewarming models.")
            statusMessage = errMsg
            comfyPrewarmMessage = errMsg
            return
        }
        let targetProfile = Self.normalizeComfyWorkspaceProfile(comfyWorkspaceProfile)
        let selectedGroups = orderedAllInOnePrewarmGroups
        if targetProfile == "allinone" && selectedGroups.isEmpty {
            let errMsg = L("请至少勾选一个要预热的模型", "Please select at least one model group to prewarm")
            statusMessage = errMsg
            comfyPrewarmMessage = errMsg
            comfyPrewarmState = "error"
            return
        }

        isTriggeringComfyPrewarm = true
        defer { isTriggeringComfyPrewarm = false }

        let tip = L(
            "正在触发所选模型预热并同步默认工作流...",
            "Triggering model prewarm & updating default workflow..."
        )
        statusMessage = tip
        comfyPrewarmMessage = tip
        comfyPrewarmState = "warming"

        do {
            var body: [String: Any] = [
                "profile": targetProfile,
                "force": true,
                "update_default_workflow": true,
                "hf_token": hfToken,
                "hf_repo": comfyHFModelRepo
            ]
            if targetProfile == "allinone" {
                body["prewarm_groups"] = selectedGroups
            }
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: body,
                timeout: 30
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if let am = decoded.action_message, !am.isEmpty {
                statusMessage = am
                if decoded.action_ok == false || comfyPrewarmMessage.isEmpty {
                    comfyPrewarmMessage = am
                }
            }
            if decoded.action_ok == false {
                comfyPrewarmState = "error"
                if decoded.action_message?.isEmpty ?? true {
                    let errMsg = L("触发模型预热失败", "Failed to trigger model prewarm")
                    statusMessage = errMsg
                    comfyPrewarmMessage = errMsg
                }
            }
        } catch {
            guard base == normalizedBaseURL else { return }
            comfyPrewarmState = "error"
            let errMsg = L(
                "触发模型预热失败: \(error.localizedDescription)",
                "Failed to trigger model prewarm: \(error.localizedDescription)"
            )
            statusMessage = errMsg
            comfyPrewarmMessage = errMsg
        }
    }

    func freeRemoteComfyUIVRAM() async {
        guard !isFreeingComfyVRAM else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/free_vram") else { return }
        isFreeingComfyVRAM = true
        defer { isFreeingComfyVRAM = false }
        statusMessage = L("正在释放 ComfyUI 驻留模型与显存缓存...", "Freeing ComfyUI resident models & VRAM cache...")
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                timeout: 20
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if let am = decoded.action_message, !am.isEmpty {
                statusMessage = am
                comfyStatusMessage = am
            } else if decoded.action_ok == false {
                let errMsg = L("释放 ComfyUI 显存缓存失败", "Failed to free ComfyUI VRAM cache")
                statusMessage = errMsg
                comfyStatusMessage = errMsg
            } else {
                let okMsg = L("已释放 ComfyUI 驻留模型与显存缓存", "Released ComfyUI resident models & VRAM cache")
                statusMessage = okMsg
                comfyStatusMessage = okMsg
            }
        } catch {
            guard base == normalizedBaseURL else { return }
            let errMsg = L(
                "释放 ComfyUI 显存缓存失败: \(error.localizedDescription)",
                "Failed to free ComfyUI VRAM cache: \(error.localizedDescription)"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
        }
    }

    func syncRemoteComfyUIToDrive() async {
        guard !comfySyncingDrive else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/sync_drive") else {
            let errMsg = L("请先连接 Colab 实例后再同步至 Google Drive", "Please connect to a Colab instance before syncing to Google Drive")
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            return
        }
        comfySyncingDrive = true
        defer { comfySyncingDrive = false }
        let tip = L(
            "正在将 ComfyUI 自定义节点、模型与工作流同步至 Google Drive...",
            "Syncing ComfyUI custom nodes, models & workflows to Google Drive..."
        )
        statusMessage = tip
        comfyStatusMessage = tip
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                timeout: 90
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if decoded.action_ok == false {
                let errMsg = decoded.action_message ?? L("同步至 Google Drive 失败", "Failed to sync to Google Drive")
                statusMessage = errMsg
                comfyStatusMessage = errMsg
                return
            }
            if let am = decoded.action_message, !am.isEmpty {
                statusMessage = am
                comfyStatusMessage = am
            }
        } catch {
            let errMsg = L(
                "同步至 Google Drive 失败: \(error.localizedDescription)",
                "Failed to sync to Google Drive: \(error.localizedDescription)"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
        }
    }

    func toggleForgeNeo() async {
        guard !isTogglingForgeNeo else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty else {
            let errMsg = L("请先连接云端实例后再启停 Forge Neo", "Please connect to a cloud instance first")
            statusMessage = errMsg
            forgeNeoStatus = errMsg
            return
        }
        let stopping = forgeNeoRunning || forgeNeoStarting
        let endpointPath = stopping ? "/minimax_api/simpai/forge_neo/stop" : "/minimax_api/simpai/forge_neo/start"
        guard let url = URL(string: "\(base)\(endpointPath)") else { return }

        isTogglingForgeNeo = true
        defer { isTogglingForgeNeo = false }

        let tip = stopping
            ? L("正在停止 Forge Neo 并释放显存...", "Stopping Forge Neo & releasing VRAM...")
            : L("正在按需拉起 Forge Neo（共享 SDXL 与 LoRA 模型）...", "Starting Forge Neo on demand (sharing SDXL & LoRA models)...")
        statusMessage = tip
        forgeNeoStatus = tip

        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                timeout: 45
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if decoded.action_ok == false {
                let errMsg = decoded.action_message ?? L("Forge Neo 操作失败", "Forge Neo request failed")
                statusMessage = errMsg
                forgeNeoStatus = errMsg
                return
            }
            if let am = decoded.action_message, !am.isEmpty {
                statusMessage = am
                forgeNeoStatus = am
            }
            if !stopping && forgeNeoStarting && !forgeNeoRunning {
                for _ in 0..<80 {
                    try? await Task.sleep(nanoseconds: 1_500_000_000)
                    guard isConnected, base == normalizedBaseURL else { break }
                    await checkColabStatus(silent: true)
                    guard base == normalizedBaseURL else { break }
                    if forgeNeoRunning && (!forgeNeoURL.isEmpty || sshForwardActive) && !forgeNeoStarting {
                        statusMessage = L("Forge Neo 已就绪，可点击「打开 Forge Neo」使用。", "Forge Neo is ready — click 'Open Forge Neo'.")
                        break
                    }
                    if !forgeNeoStarting && !forgeNeoRunning {
                        break
                    }
                }
            }
        } catch {
            guard base == normalizedBaseURL else { return }
            let errMsg = L(
                "Forge Neo 请求失败: \(error.localizedDescription)",
                "Forge Neo request failed: \(error.localizedDescription)"
            )
            statusMessage = errMsg
            forgeNeoStatus = errMsg
        }
    }

    func syncSimpAIStateNow() async {
        guard !isSyncingSimpAIState else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/simpai/sync_state") else {
            let errMsg = L("请先连接云端实例后再同步云盘状态", "Please connect to a cloud instance before syncing state")
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            return
        }
        isSyncingSimpAIState = true
        defer { isSyncingSimpAIState = false }

        let tip = L(
            "正在将 SimpAI 设置、图库索引与工作流安全快照至 Google Drive...",
            "Snapshotting SimpAI settings, gallery DB & workflows to Google Drive..."
        )
        statusMessage = tip
        comfyStatusMessage = tip

        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                timeout: 90
            )
            guard base == normalizedBaseURL else { return }
            applyStatusResponse(decoded)
            if decoded.action_ok == false {
                let errMsg = decoded.action_message ?? L("同步 SimpAI 云盘状态失败", "Failed to sync SimpAI state to Drive")
                statusMessage = errMsg
                comfyStatusMessage = errMsg
                return
            }
            let okMsg = (decoded.action_message?.isEmpty == false)
                ? decoded.action_message!
                : L("SimpAI 云盘状态已完成同步", "SimpAI Drive state synced")
            statusMessage = okMsg
            comfyStatusMessage = okMsg
        } catch {
            guard base == normalizedBaseURL else { return }
            let errMsg = L(
                "同步 SimpAI 云盘状态失败: \(error.localizedDescription)",
                "Failed to sync SimpAI state: \(error.localizedDescription)"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
        }
    }

    func startComfyWeightDownload() async {
        guard !comfyDownloadingWeight else { return }
        let src = comfyWeightSourceInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let fname = comfyWeightFilenameInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !src.isEmpty else {
            let errMsg = L(
                "请先粘贴 HuggingFace 模型直链、下载 URL 或 仓库 ID",
                "Please paste a Hugging Face direct link, download URL, or repo ID first"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            return
        }
        let isURL = src.lowercased().hasPrefix("http://") || src.lowercased().hasPrefix("https://")
        if !isURL && fname.isEmpty {
            let errMsg = L(
                "填写 HuggingFace 仓库 ID 时请同时填写仓库内文件路径（如 split_files/vae/xxx.safetensors）",
                "When entering a HuggingFace Repo ID, please also fill the file subpath in the second box"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            return
        }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/download_weight") else {
            let errMsg = L("请先连接 Colab 实例后再下载权重", "Please connect to a Colab instance before downloading weights")
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            return
        }
        comfyDownloadingWeight = true
        comfyProgress = 0.05
        let tip = L(
            "正在通过云端 8 线程通道下载权重至 ComfyUI/models/\(comfyWeightSubfolder)...",
            "Downloading weights via 8-thread cloud channel to ComfyUI/models/\(comfyWeightSubfolder)..."
        )
        statusMessage = tip
        comfyStatusMessage = tip
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: [
                    "url_or_repo": src,
                    "filename": fname,
                    "subfolder": comfyWeightSubfolder,
                    "hf_token": hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
                ],
                timeout: 25
            )
            guard base == normalizedBaseURL else { return }
            if decoded.action_ok == false {
                comfyDownloadingWeight = false
                comfyProgress = 0.0
                let errMsg = decoded.action_message ?? L("提交权重下载失败", "Weight download request rejected")
                comfyStatusMessage = errMsg
                statusMessage = errMsg
                return
            }
            let sawInitialDownloading = decoded.comfyui?.is_downloading_weight ?? false
            applyStatusResponse(decoded)
            if !sawInitialDownloading {
                comfyDownloadingWeight = true
            }

            var pollIdx = 0
            while comfyDownloadingWeight && base == normalizedBaseURL {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                guard isConnected, base == normalizedBaseURL else {
                    if base == normalizedBaseURL {
                        comfyDownloadingWeight = false
                    }
                    break
                }
                pollIdx += 1
                await checkColabStatus(silent: true)
                guard base == normalizedBaseURL else { break }
                statusMessage = comfyStatusMessage
                if !comfyDownloadingWeight && (sawInitialDownloading || pollIdx >= 2) {
                    break
                }
                if !sawInitialDownloading && pollIdx < 2 {
                    comfyDownloadingWeight = true
                }
            }
        } catch {
            comfyDownloadingWeight = false
            let errMsg = L(
                "提交权重下载失败: \(error.localizedDescription)",
                "Failed to start weight download: \(error.localizedDescription)"
            )
            comfyStatusMessage = errMsg
            statusMessage = errMsg
        }
    }

    func installComfyPresetPack(_ pack: ComfyPresetPackItem, openWhenReady: Bool = true) async {
        guard !comfyDownloadingWeight, comfyInstallingPackId.isEmpty, !comfyStarting else { return }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/install_pack") else {
            let errMsg = L(
                "请先在左侧唤醒或连接云端 G4 实例后再一键配齐工作流包。",
                "Please wake or connect to a cloud G4 instance on the left before installing a workflow pack."
            )
            comfyStatusMessage = errMsg
            statusMessage = errMsg
            return
        }
        comfyDownloadingWeight = true
        comfyInstallingPackId = pack.id
        comfyProgress = 0.04
        let tip = L(
            "正在为您一键配齐「\(pack.localizedTitle)」模型权重与全中文工作流...",
            "Installing models & workflow templates for \"\(pack.localizedTitle)\"..."
        )
        comfyStatusMessage = tip
        statusMessage = tip

        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 30
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: [
                "pack_id": pack.id,
                "auto_start": true,
                "hf_token": hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
            ])
            let (data, resp) = try await adminSession.data(for: req)
            guard base == normalizedBaseURL else { return }
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 404 {
                comfyDownloadingWeight = false
                comfyInstallingPackId = ""
                let upgradeTip = L(
                    "当前云端实例仍在运行旧版服务，请点左侧「唤醒实例并部署」热更新服务端（不会释放现有 G4 实例与画布），随后即可一键配齐工作流！",
                    "The cloud instance is running an older server version. Click 'Wake & Deploy' on the left to hot-update app.py without releasing your G4 VM, then install the pack!"
                )
                comfyStatusMessage = upgradeTip
                statusMessage = upgradeTip
                return
            }
            if code == 401 || code == 403 {
                comfyDownloadingWeight = false
                comfyInstallingPackId = ""
                let authTip = AdminAPIError.unauthorized(code).localizedDescription
                comfyStatusMessage = authTip
                statusMessage = authTip
                return
            }
            guard (200..<300).contains(code) else {
                comfyDownloadingWeight = false
                comfyInstallingPackId = ""
                let detail = Self.extractServerErrorDetail(from: data)
                let errTip = AdminAPIError.httpStatus(code, detail).localizedDescription
                comfyStatusMessage = errTip
                statusMessage = errTip
                return
            }
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            if decoded.action_ok == false {
                comfyDownloadingWeight = false
                comfyInstallingPackId = ""
                let errTip = decoded.action_message ?? L("一键配齐预置工作流包失败", "Failed to install preset workflow pack")
                comfyStatusMessage = errTip
                statusMessage = errTip
                return
            }
            let sawInitialActive = (decoded.comfyui?.is_downloading_weight ?? false)
                || !(decoded.comfyui?.installing_pack_id ?? "").isEmpty
            applyStatusResponse(decoded)
            if !sawInitialActive {
                comfyDownloadingWeight = true
                comfyInstallingPackId = pack.id
            }

            for pollIdx in 0..<600 {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                guard isConnected, base == normalizedBaseURL else {
                    if base == normalizedBaseURL {
                        comfyDownloadingWeight = false
                        comfyInstallingPackId = ""
                    }
                    break
                }
                await checkColabStatus(silent: true)
                guard base == normalizedBaseURL else { break }
                statusMessage = comfyStatusMessage
                if !comfyDownloadingWeight && comfyInstallingPackId.isEmpty && !comfyStarting {
                    if sawInitialActive || pollIdx >= 2 {
                        break
                    }
                    comfyDownloadingWeight = true
                    comfyInstallingPackId = pack.id
                }
            }

            let packNowReady = comfyPresetPacks.first(where: { $0.id == pack.id })?.ready == true
            let lowerStatus = comfyStatusMessage.lowercased()
            let statusLooksFailed = comfyStatusMessage.contains("失败")
                || comfyStatusMessage.contains("未找到")
                || lowerStatus.contains("failed")
                || lowerStatus.contains("error")
            let installSucceeded = isConnected && !statusLooksFailed && (packNowReady || comfyProgress >= 0.99)
            if openWhenReady && installSucceeded && comfyRunning && !comfyPublicURL.isEmpty {
                openComfyUIInBrowser()
            }
        } catch {
            comfyDownloadingWeight = false
            comfyInstallingPackId = ""
            let errMsg = L(
                "一键配齐预置工作流包失败: \(error.localizedDescription)",
                "Failed to install preset workflow pack: \(error.localizedDescription)"
            )
            comfyStatusMessage = errMsg
            statusMessage = errMsg
        }
    }

    func downloadComfyOutputToMac(_ item: ComfyOutputMediaItem) async {
        let base = normalizedBaseURL
        let encodedRel = item.rel_path
            .split(separator: "/")
            .map { $0.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? String($0) }
            .joined(separator: "/")
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/output_media/\(encodedRel)") else { return }
        comfyPullingOutputRelPath = item.rel_path
        let pullingMsg = L(
            "正在从 ComfyUI 云端输出目录拉取 \(item.filename) 到本地 Mac...",
            "Pulling \(item.filename) from ComfyUI cloud output folder to Mac..."
        )
        statusMessage = pullingMsg
        comfyStatusMessage = pullingMsg
        defer { comfyPullingOutputRelPath = nil }
        do {
            let (tmpURL, resp) = try await adminSession.download(for: adminRequest(url))
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 401 || code == 403 {
                let errMsg = AdminAPIError.unauthorized(code).localizedDescription
                statusMessage = errMsg
                comfyStatusMessage = errMsg
                return
            }
            guard code == 200 else {
                let errMsg = L(
                    "拉取成片失败 (HTTP \(code)): 云端文件不存在或尚未写入完成",
                    "Failed to pull output (HTTP \(code)): remote file does not exist or is still being written"
                )
                statusMessage = errMsg
                comfyStatusMessage = errMsg
                return
            }
            let relSegments = item.rel_path
                .replacingOccurrences(of: "\\", with: "/")
                .split(separator: "/")
                .map(String.init)
                .filter { !$0.isEmpty && $0 != "." && $0 != ".." }
            let sanitizedRel = relSegments
                .joined(separator: "_")
                .replacingOccurrences(of: ":", with: "_")
            let fallbackName = (item.filename as NSString).lastPathComponent
            let safeName = "comfy_" + (sanitizedRel.isEmpty ? fallbackName : sanitizedRel)
            let dstURL = localSaveDir.appendingPathComponent(safeName)
            if FileManager.default.fileExists(atPath: dstURL.path) {
                try? FileManager.default.removeItem(at: dstURL)
            }
            try FileManager.default.moveItem(at: tmpURL, to: dstURL)
            refreshLocalMedia()
            let ext = dstURL.pathExtension.lowercased()
            currentMediaURL = dstURL
            if ["png", "jpg", "jpeg", "webp", "gif"].contains(ext), let img = NSImage(contentsOf: dstURL) {
                player?.pause()
                player = nil
                currentPreviewImage = img
            } else {
                currentPreviewImage = nil
                player = AVPlayer(url: dstURL)
                player?.play()
            }
            let doneMsg = L(
                "已将 ComfyUI 成片保存至本地目录: \(dstURL.lastPathComponent)",
                "Saved ComfyUI output to local folder: \(dstURL.lastPathComponent)"
            )
            statusMessage = doneMsg
            comfyStatusMessage = doneMsg
        } catch {
            let errMsg = L(
                "下载 ComfyUI 成片失败: \(error.localizedDescription)",
                "Failed to download ComfyUI output: \(error.localizedDescription)"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
        }
    }

    func regenerateApiKey() {
        apiAccessKey = "sk-colab-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(20).lowercased()
        Task { await syncApiKeyToColab() }
    }

    @discardableResult
    func syncApiKeyToColab(initializeOnly: Bool = false) async -> Bool {
        let base = normalizedBaseURL
        let payloadKey = apiAccessKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !payloadKey.isEmpty else {
            if !initializeOnly {
                statusMessage = L("API Key 不能为空，请先填写或重新生成。", "API Key cannot be empty. Enter or regenerate a key first.")
            }
            return false
        }
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/config_api_key") else {
            if !initializeOnly {
                statusMessage = L("请先连接 Colab 实例后再同步 API Key。", "Connect to a Colab instance before syncing the API Key.")
            }
            return false
        }
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: ["api_key": payloadKey, "initialize_only": initializeOnly],
                timeout: 20
            )
            guard base == normalizedBaseURL else { return false }
            remoteApiKeySynced = true
            applyStatusResponse(decoded)
            return true
        } catch {
            if !initializeOnly {
                statusMessage = L(
                    "同步 API Key 至云端失败: \(error.localizedDescription)",
                    "Failed to sync API Key to Colab: \(error.localizedDescription)"
                )
            } else {
                liveConsoleLines.append("[Colab] API Key sync error: \(error.localizedDescription)")
            }
            return false
        }
    }

    func syncContextLengthToColab(announce: Bool = false) async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/config_context") else { return }
        let targetTokens = contextLengthTokens
        do {
            let decoded: ColabStatusResponse = try await performAdminJSON(
                url: url,
                method: "POST",
                jsonBody: ["context_length": targetTokens],
                timeout: 20
            )
            guard base == normalizedBaseURL else { return }
            remoteContextSynced = true
            applyStatusResponse(decoded)
            if announce, let msg = decoded.task_message, !msg.isEmpty {
                statusMessage = msg
            }
        } catch {
            if announce {
                statusMessage = L(
                    "同步上下文窗口设置失败: \(error.localizedDescription)",
                    "Failed to sync context length: \(error.localizedDescription)"
                )
            } else {
                liveConsoleLines.append("[Colab] Context sync error: \(error.localizedDescription)")
            }
        }
    }

}
