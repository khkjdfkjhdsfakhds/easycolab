package app.easycolab.studio

import org.json.JSONObject
import java.util.Locale

const val PROFILE_SWITCH_TIMEOUT_SEC: Long = 120L
const val COMFY_START_TIMEOUT_SEC: Long = 45L
const val COMFY_STOP_TIMEOUT_SEC: Long = 90L
const val START_PROFILE_TRANSITION_GRACE_MS: Long = 45_000L

fun resolveProfileSwitchTimeoutSec(): Long = PROFILE_SWITCH_TIMEOUT_SEC

fun resolveStopComfyTimeoutSec(): Long = COMFY_STOP_TIMEOUT_SEC

fun resolveWorkspacePollMaxAttempts(profile: String): Int {
    // 1.5s per poll -> 480 * 1.5s = 720s for SimpAI cold boot; 180 * 1.5s = 270s for standard ComfyUI profiles
    return if (normalizeComfyProfileId(profile) == "simpai") 480 else 180
}

data class ApiJsonResult(
    val httpCode: Int,
    val json: JSONObject? = null,
    val rawBody: String = "",
    val errorMessage: String = "",
    val authFailed: Boolean = false,
    val timedOut: Boolean = false,
    val networkError: Boolean = false
) {
    val isHttpSuccess: Boolean
        get() = httpCode in 200..299 && json != null && !authFailed && !timedOut && !networkError
}

fun extractHttpErrorSummary(httpCode: Int, rawBody: String): String {
    val trimmed = rawBody.trim()
    if (trimmed.isNotEmpty()) {
        try {
            val obj = JSONObject(trimmed)
            for (key in listOf("action_message", "detail", "error", "message")) {
                val value = obj.optString(key, "").trim()
                if (value.isNotEmpty() && !value.equals("null", ignoreCase = true)) {
                    return if (httpCode > 0) "HTTP $httpCode: $value" else value
                }
            }
        } catch (_: Exception) {
        }
        val compact = trimmed.replace(Regex("\\s+"), " ").take(160)
        return if (httpCode > 0) "HTTP $httpCode: $compact" else compact
    }
    return if (httpCode > 0) "HTTP $httpCode" else "Network error"
}

fun isTransientSwitchFailure(result: ApiJsonResult): Boolean {
    if (result.authFailed) return false
    if (result.timedOut || result.networkError) return true
    return result.httpCode in setOf(502, 503, 504, 520, 522, 524)
}

fun buildTrustedWebViewUrls(
    initialUrl: String,
    baseUrl: String,
    comfyPublicUrl: String,
    simpaiComfyUrl: String,
    forgeNeoUrl: String
): List<String> {
    return listOf(initialUrl, baseUrl, comfyPublicUrl, simpaiComfyUrl, forgeNeoUrl)
        .map { it.trim().trimEnd('/') }
        .filter { it.startsWith("https://", ignoreCase = true) }
        .distinct()
}

enum class WebViewAuthDecision {
    PROCEED,
    CANCEL_SILENT,
    CANCEL_AND_TOAST_401
}

/**
 * Tracks Basic Auth challenges per (host, realm) and credential fingerprint.
 *
 * Parallel initial subrequests on SimpAI / Infinite Canvas / Gradio / ComfyUI all fire with
 * [useHttpAuthUsernamePassword] == true before Chromium warms its auth cache; these are allowed
 * up to a generous burst cap so parallel page loads never trip a false 401 failure.
 * Genuine credential rejections arrive with [useHttpAuthUsernamePassword] == false and are bounded
 * to [maxRejectedRetries] attempts before cancelling and surfacing a single 401 toast.
 */
class WebViewHttpAuthGate(
    private val maxRejectedRetries: Int = 2,
    private val maxInitialBurstPerLoad: Int = 48
) {
    private data class ScopeKey(val host: String, val realm: String)
    private data class ScopeState(
        var credentialFingerprint: String = "",
        var initialBurstCount: Int = 0,
        var rejectedRetryCount: Int = 0,
        var toasted401: Boolean = false
    )

    private val scopes = mutableMapOf<ScopeKey, ScopeState>()

    fun evaluateChallenge(
        host: String?,
        realm: String?,
        password: String,
        useHttpAuthUsernamePassword: Boolean
    ): WebViewAuthDecision {
        if (password.isBlank()) return WebViewAuthDecision.CANCEL_SILENT
        val key = ScopeKey(
            host = host.orEmpty().trim().lowercase(Locale.US),
            realm = realm.orEmpty().trim()
        )
        val state = scopes.getOrPut(key) { ScopeState() }
        if (state.credentialFingerprint != password) {
            state.credentialFingerprint = password
            state.initialBurstCount = 0
            state.rejectedRetryCount = 0
            state.toasted401 = false
        }

        return if (useHttpAuthUsernamePassword) {
            state.initialBurstCount += 1
            if (state.initialBurstCount > maxInitialBurstPerLoad) {
                val shouldToast = !state.toasted401
                state.toasted401 = true
                if (shouldToast) WebViewAuthDecision.CANCEL_AND_TOAST_401 else WebViewAuthDecision.CANCEL_SILENT
            } else {
                WebViewAuthDecision.PROCEED
            }
        } else {
            state.rejectedRetryCount += 1
            if (state.rejectedRetryCount > maxRejectedRetries) {
                val shouldToast = !state.toasted401
                state.toasted401 = true
                if (shouldToast) WebViewAuthDecision.CANCEL_AND_TOAST_401 else WebViewAuthDecision.CANCEL_SILENT
            } else {
                WebViewAuthDecision.PROCEED
            }
        }
    }

    fun onPageFinished() {
        scopes.values.forEach { state ->
            state.initialBurstCount = 0
            state.rejectedRetryCount = 0
            state.toasted401 = false
        }
    }

    fun resetAll() {
        scopes.clear()
    }
}

data class RemoteComfyStatusSnapshot(
    val isRunning: Boolean,
    val isStarting: Boolean,
    val isSwitching: Boolean,
    val switchSeq: Int?,
    val statusSeq: Int? = null,
    val targetProfile: String,
    val activeProfile: String?,
    val publicUrl: String,
    val simpaiComfyUrl: String,
    val simpaiComfyReady: Boolean,
    val forgeNeoRunning: Boolean,
    val forgeNeoStarting: Boolean,
    val forgeNeoUrl: String,
    val forgeNeoStatus: String,
    val progress: Float,
    val statusMessage: String,
    val prewarmState: String,
    val prewarmMessage: String?,
    val prewarmGroups: List<String>?,
    val queueRunning: Int,
    val queuePending: Int,
    val persistenceLabel: String?,
    val persistRoot: String?
)

fun parseRemoteComfyStatusSnapshot(rootJson: JSONObject): RemoteComfyStatusSnapshot? {
    val cf = rootJson.optJSONObject("comfyui") ?: return null
    val isSwitching = when {
        cf.has("is_switching") && !cf.isNull("is_switching") -> cf.optBoolean("is_switching", false)
        rootJson.has("is_switching") && !rootJson.isNull("is_switching") -> rootJson.optBoolean("is_switching", false)
        else -> false
    }
    val switchSeq = when {
        cf.has("switch_seq") && !cf.isNull("switch_seq") -> cf.optInt("switch_seq")
        rootJson.has("switch_seq") && !rootJson.isNull("switch_seq") -> rootJson.optInt("switch_seq")
        else -> null
    }
    val statusSeq = when {
        cf.has("status_seq") && !cf.isNull("status_seq") -> cf.optInt("status_seq")
        rootJson.has("status_seq") && !rootJson.isNull("status_seq") -> rootJson.optInt("status_seq")
        else -> null
    }
    val rawTarget = when {
        cf.has("target_profile") && !cf.isNull("target_profile") -> cf.optString("target_profile", "").trim()
        rootJson.has("target_profile") && !rootJson.isNull("target_profile") -> rootJson.optString("target_profile", "").trim()
        else -> ""
    }
    val targetProfile = if (rawTarget.isNotEmpty() && !rawTarget.equals("null", ignoreCase = true)) {
        normalizeComfyProfileId(rawTarget)
    } else {
        ""
    }
    val rawActive = when {
        cf.has("active_profile") && !cf.isNull("active_profile") -> cf.optString("active_profile", "").trim()
        rootJson.has("active_profile") && !rootJson.isNull("active_profile") -> rootJson.optString("active_profile", "").trim()
        else -> ""
    }
    val activeProfile = if (rawActive.isNotEmpty() && !rawActive.equals("null", ignoreCase = true)) {
        normalizeComfyProfileId(rawActive)
    } else {
        null
    }
    val simpaiComfyUrl = cf.optString("simpai_comfy_url", "").trim()
    val simpaiComfyReady = when {
        cf.has("simpai_comfy_ready") && !cf.isNull("simpai_comfy_ready") -> cf.optBoolean("simpai_comfy_ready", false)
        rootJson.has("simpai_comfy_ready") && !rootJson.isNull("simpai_comfy_ready") -> rootJson.optBoolean("simpai_comfy_ready", false)
        else -> simpaiComfyUrl.isNotBlank()
    }
    val prewarmGroups = cf.optJSONArray("prewarm_groups")?.let { arr ->
        val raw = mutableListOf<String>()
        for (i in 0 until arr.length()) {
            val s = arr.optString(i, "").trim()
            if (s.isNotEmpty()) raw.add(s)
        }
        normalizeAllInOnePrewarmGroups(raw)
    }
    val prewarmMessage = if (cf.has("prewarm_message") && !cf.isNull("prewarm_message")) {
        cf.optString("prewarm_message", "")
    } else {
        null
    }
    val persistenceLabel = cf.optString("persistence_label", "").trim().takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
    val persistRoot = cf.optString("persist_root", "").trim().takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }

    return RemoteComfyStatusSnapshot(
        isRunning = cf.optBoolean("is_running", false),
        isStarting = cf.optBoolean("is_starting", false),
        isSwitching = isSwitching,
        switchSeq = switchSeq,
        statusSeq = statusSeq,
        targetProfile = targetProfile,
        activeProfile = activeProfile,
        publicUrl = cf.optString("public_url", "").trim(),
        simpaiComfyUrl = simpaiComfyUrl,
        simpaiComfyReady = simpaiComfyReady,
        forgeNeoRunning = cf.optBoolean("forge_neo_running", false),
        forgeNeoStarting = cf.optBoolean("forge_neo_starting", false),
        forgeNeoUrl = cf.optString("forge_neo_url", "").trim(),
        forgeNeoStatus = cf.optString("forge_neo_status", "").trim(),
        progress = cf.optDouble("progress", 0.0).toFloat(),
        statusMessage = cf.optString("status_message", "").trim(),
        prewarmState = cf.optString("prewarm_state", "").trim(),
        prewarmMessage = prewarmMessage,
        prewarmGroups = prewarmGroups,
        queueRunning = cf.optInt("queue_running", 0),
        queuePending = cf.optInt("queue_pending", 0),
        persistenceLabel = persistenceLabel,
        persistRoot = persistRoot
    )
}

data class WorkspaceClientState(
    val comfyWorkspaceProfile: String = "qwen21",
    val isSwitchingComfyProfile: Boolean = false,
    val switchingTargetProfile: String? = null,
    val remoteIsSwitching: Boolean = false,
    val remoteSwitchSeq: Int = 0,
    val remoteStatusSeq: Int = 0,
    val remoteTargetProfile: String = "",
    val isStoppingComfyUI: Boolean = false,
    val pendingStartTargetProfile: String? = null,
    val pendingStartRequestedAtMs: Long = 0L,
    val pendingStartBaseSwitchSeq: Int = 0,
    val pendingStartAwaitingServerAck: Boolean = false,
    val comfyRunning: Boolean = false,
    val comfyStarting: Boolean = false,
    val comfyPublicURL: String = "",
    val simpaiComfyURL: String = "",
    val simpaiComfyReady: Boolean = false,
    val forgeNeoRunning: Boolean = false,
    val forgeNeoStarting: Boolean = false,
    val forgeNeoURL: String = "",
    val forgeNeoStatus: String = "",
    val comfyProgress: Float = 0f,
    val comfyStatusMessage: String = "",
    val comfyPrewarmState: String = "idle",
    val comfyPrewarmMessage: String = "",
    val comfyQueueRunning: Int = 0,
    val comfyQueuePending: Int = 0,
    val comfyPersistenceLabel: String = "",
    val comfyPersistRoot: String = "",
    val remoteComfyProfileSynced: Boolean = false,
    val allInOnePrewarmGroups: List<String> = listOf("qwen21"),
    val remotePrewarmGroupsSynced: Boolean = false,
    val lastRemotePrewarmGroups: List<String>? = null
)

data class WorkspaceStatusTransition(
    val state: WorkspaceClientState,
    val ignoredStalePacket: Boolean = false,
    val profileChanged: Boolean = false,
    val prewarmGroupsUpdated: Boolean = false,
    val shouldClearEmbeddedWebView: Boolean = false
)

fun createResetWorkspaceClientState(
    currentProfile: String = "qwen21",
    defaultStatusMessage: String = "",
    currentPrewarmGroups: List<String> = listOf("qwen21")
): WorkspaceClientState {
    val normProfile = normalizeComfyProfileId(currentProfile)
    return WorkspaceClientState(
        comfyWorkspaceProfile = normProfile,
        isSwitchingComfyProfile = false,
        switchingTargetProfile = null,
        remoteIsSwitching = false,
        remoteSwitchSeq = 0,
        remoteStatusSeq = 0,
        remoteTargetProfile = "",
        isStoppingComfyUI = false,
        pendingStartTargetProfile = null,
        pendingStartRequestedAtMs = 0L,
        pendingStartBaseSwitchSeq = 0,
        pendingStartAwaitingServerAck = false,
        comfyRunning = false,
        comfyStarting = false,
        comfyPublicURL = "",
        simpaiComfyURL = "",
        simpaiComfyReady = false,
        forgeNeoRunning = false,
        forgeNeoStarting = false,
        forgeNeoURL = "",
        forgeNeoStatus = "",
        comfyProgress = 0f,
        comfyStatusMessage = defaultStatusMessage,
        comfyPrewarmState = "idle",
        comfyPrewarmMessage = "",
        comfyQueueRunning = 0,
        comfyQueuePending = 0,
        comfyPersistenceLabel = "",
        comfyPersistRoot = "/content/drive/MyDrive/${defaultComfyPersistDir(normProfile)}",
        remoteComfyProfileSynced = false,
        allInOnePrewarmGroups = currentPrewarmGroups,
        remotePrewarmGroupsSynced = false,
        lastRemotePrewarmGroups = null
    )
}

fun clearRuntimeForWorkspaceTransition(current: WorkspaceClientState): WorkspaceClientState {
    return current.copy(
        comfyRunning = false,
        comfyStarting = false,
        comfyPublicURL = "",
        simpaiComfyURL = "",
        simpaiComfyReady = false,
        forgeNeoRunning = false,
        forgeNeoStarting = false,
        forgeNeoURL = "",
        forgeNeoStatus = "",
        comfyProgress = 0f,
        comfyPrewarmState = "idle",
        comfyPrewarmMessage = "",
        comfyQueueRunning = 0,
        comfyQueuePending = 0
    )
}

fun reconcileWorkspaceStatus(
    current: WorkspaceClientState,
    snapshot: RemoteComfyStatusSnapshot,
    nowMs: Long
): WorkspaceStatusTransition {
    // 1. Drop out-of-order status responses from an older switch generation or status generation
    val incomingSeq = snapshot.switchSeq
    if (incomingSeq != null && current.remoteSwitchSeq > 0 && incomingSeq < current.remoteSwitchSeq) {
        return WorkspaceStatusTransition(state = current, ignoredStalePacket = true)
    }
    val incomingStatusSeq = snapshot.statusSeq
    val sameOrUnorderedSwitchSeq = incomingSeq == null || current.remoteSwitchSeq == 0 || incomingSeq == current.remoteSwitchSeq
    if (sameOrUnorderedSwitchSeq && incomingStatusSeq != null && current.remoteStatusSeq > 0 && incomingStatusSeq < current.remoteStatusSeq) {
        return WorkspaceStatusTransition(state = current, ignoredStalePacket = true)
    }
    val nextSwitchSeq = if (incomingSeq != null && incomingSeq > current.remoteSwitchSeq) {
        incomingSeq
    } else {
        current.remoteSwitchSeq
    }
    val nextStatusSeq = if (incomingStatusSeq != null && incomingStatusSeq > current.remoteStatusSeq) {
        incomingStatusSeq
    } else {
        current.remoteStatusSeq
    }

    val startTarget = current.pendingStartTargetProfile?.let(::normalizeComfyProfileId)
    val withinGrace = startTarget != null &&
        current.pendingStartRequestedAtMs > 0L &&
        (nowMs - current.pendingStartRequestedAtMs) < START_PROFILE_TRANSITION_GRACE_MS
    val seqAdvanced = incomingSeq != null &&
        current.pendingStartBaseSwitchSeq > 0 &&
        incomingSeq > current.pendingStartBaseSwitchSeq

    // 1.5 Hold local pending start when awaiting POST /start ack so pre-start heartbeats
    //     (where active_profile already equals startTarget) or stale mid-switch packets cannot revert UI to stopped.
    if (!current.isSwitchingComfyProfile &&
        startTarget != null &&
        current.pendingStartAwaitingServerAck &&
        withinGrace &&
        !seqAdvanced &&
        !snapshot.isStarting &&
        !snapshot.isRunning
    ) {
        val staleSameSwitchPacket = snapshot.isSwitching &&
            (snapshot.targetProfile.isEmpty() || snapshot.targetProfile == startTarget)
        if (!snapshot.isSwitching || staleSameSwitchPacket) {
            val held = clearRuntimeForWorkspaceTransition(current).copy(
                comfyWorkspaceProfile = startTarget,
                remoteIsSwitching = false,
                remoteSwitchSeq = nextSwitchSeq,
                remoteStatusSeq = nextStatusSeq,
                remoteTargetProfile = "",
                pendingStartTargetProfile = current.pendingStartTargetProfile,
                pendingStartRequestedAtMs = current.pendingStartRequestedAtMs,
                pendingStartBaseSwitchSeq = current.pendingStartBaseSwitchSeq,
                pendingStartAwaitingServerAck = true,
                comfyStarting = true,
                comfyProgress = maxOf(current.comfyProgress, 0.05f),
                comfyStatusMessage = current.comfyStatusMessage
            )
            return WorkspaceStatusTransition(state = held)
        }
    }

    // 2. While switching (either local RPC or backend is_switching), NEVER leak dying workspace
    //    is_running / public_url / simpai_comfy_url / forge_neo_* / progress / prewarm state.
    if (current.isSwitchingComfyProfile || snapshot.isSwitching) {
        val keepPendingStart = !current.isSwitchingComfyProfile &&
            startTarget != null &&
            (snapshot.targetProfile.isEmpty() || snapshot.targetProfile == startTarget)
        val cleared = clearRuntimeForWorkspaceTransition(current).copy(
            remoteIsSwitching = snapshot.isSwitching,
            remoteSwitchSeq = nextSwitchSeq,
            remoteStatusSeq = nextStatusSeq,
            remoteTargetProfile = snapshot.targetProfile.ifEmpty { current.remoteTargetProfile },
            pendingStartTargetProfile = if (keepPendingStart) current.pendingStartTargetProfile else null,
            pendingStartRequestedAtMs = if (keepPendingStart) current.pendingStartRequestedAtMs else 0L,
            pendingStartBaseSwitchSeq = if (keepPendingStart) current.pendingStartBaseSwitchSeq else 0,
            pendingStartAwaitingServerAck = if (keepPendingStart && !snapshot.isStarting) current.pendingStartAwaitingServerAck else false,
            comfyStatusMessage = if (snapshot.isSwitching && snapshot.statusMessage.isNotEmpty()) {
                snapshot.statusMessage
            } else {
                current.comfyStatusMessage
            }
        )
        return WorkspaceStatusTransition(
            state = cleared,
            shouldClearEmbeddedWebView = !current.remoteIsSwitching && snapshot.isSwitching
        )
    }

    // 3. While starting a user-requested target profile, protect against backend still reporting
    //    OLD active_profile during the stop-OLD -> start-NEW handoff (C3).
    if (startTarget != null) {
        val remoteActive = snapshot.activeProfile
        if (remoteActive != null && remoteActive != startTarget) {
            if (snapshot.isStarting || snapshot.targetProfile == startTarget || withinGrace) {
                val protected = clearRuntimeForWorkspaceTransition(current).copy(
                    comfyWorkspaceProfile = startTarget,
                    remoteIsSwitching = false,
                    remoteSwitchSeq = nextSwitchSeq,
                    remoteStatusSeq = nextStatusSeq,
                    remoteTargetProfile = snapshot.targetProfile,
                    pendingStartAwaitingServerAck = if (snapshot.isStarting) false else current.pendingStartAwaitingServerAck,
                    comfyStarting = true,
                    comfyProgress = if (snapshot.isStarting) snapshot.progress else current.comfyProgress,
                    comfyStatusMessage = snapshot.statusMessage.ifEmpty { current.comfyStatusMessage }
                )
                return WorkspaceStatusTransition(state = protected)
            }
        }
    }

    // 4. Steady-state update: adopt remote runtime & active_profile cleanly (never silently push back OLD profile)
    val prevProfile = normalizeComfyProfileId(current.comfyWorkspaceProfile)
    val resolvedProfile = snapshot.activeProfile ?: prevProfile
    val profileChanged = resolvedProfile != prevProfile
    val nextPersistRoot = snapshot.persistRoot ?: if (profileChanged) {
        "/content/drive/MyDrive/${defaultComfyPersistDir(resolvedProfile)}"
    } else {
        current.comfyPersistRoot
    }
    val nextPendingStart = if (startTarget != null && !snapshot.isStarting) {
        null
    } else {
        current.pendingStartTargetProfile
    }
    val nextAwaitingAck = if (nextPendingStart == null || snapshot.isStarting || snapshot.isRunning || seqAdvanced) {
        false
    } else {
        current.pendingStartAwaitingServerAck
    }

    var nextPrewarmGroups = current.allInOnePrewarmGroups
    var nextPrewarmSynced = current.remotePrewarmGroupsSynced
    var nextLastRemoteGroups = current.lastRemotePrewarmGroups
    var prewarmGroupsUpdated = false
    if (snapshot.prewarmGroups != null) {
        val remoteGroupsChanged = current.lastRemotePrewarmGroups != snapshot.prewarmGroups
        if (!current.remotePrewarmGroupsSynced || remoteGroupsChanged) {
            nextPrewarmGroups = snapshot.prewarmGroups
            prewarmGroupsUpdated = true
        }
        nextLastRemoteGroups = snapshot.prewarmGroups
        nextPrewarmSynced = true
    }

    val nextState = current.copy(
        comfyWorkspaceProfile = resolvedProfile,
        remoteIsSwitching = false,
        remoteSwitchSeq = nextSwitchSeq,
        remoteStatusSeq = nextStatusSeq,
        remoteTargetProfile = "",
        pendingStartTargetProfile = nextPendingStart,
        pendingStartRequestedAtMs = if (nextPendingStart == null) 0L else current.pendingStartRequestedAtMs,
        pendingStartBaseSwitchSeq = if (nextPendingStart == null) 0 else current.pendingStartBaseSwitchSeq,
        pendingStartAwaitingServerAck = nextAwaitingAck,
        comfyRunning = snapshot.isRunning,
        comfyStarting = snapshot.isStarting,
        comfyPublicURL = snapshot.publicUrl,
        simpaiComfyURL = snapshot.simpaiComfyUrl,
        simpaiComfyReady = snapshot.simpaiComfyReady,
        forgeNeoRunning = snapshot.forgeNeoRunning,
        forgeNeoStarting = snapshot.forgeNeoStarting,
        forgeNeoURL = snapshot.forgeNeoUrl,
        forgeNeoStatus = snapshot.forgeNeoStatus,
        comfyProgress = snapshot.progress,
        comfyStatusMessage = snapshot.statusMessage.ifEmpty { current.comfyStatusMessage },
        comfyPrewarmState = snapshot.prewarmState.ifEmpty { current.comfyPrewarmState },
        comfyPrewarmMessage = snapshot.prewarmMessage ?: current.comfyPrewarmMessage,
        comfyQueueRunning = snapshot.queueRunning,
        comfyQueuePending = snapshot.queuePending,
        comfyPersistenceLabel = snapshot.persistenceLabel ?: current.comfyPersistenceLabel,
        comfyPersistRoot = nextPersistRoot,
        remoteComfyProfileSynced = true,
        allInOnePrewarmGroups = nextPrewarmGroups,
        remotePrewarmGroupsSynced = nextPrewarmSynced,
        lastRemotePrewarmGroups = nextLastRemoteGroups
    )
    return WorkspaceStatusTransition(
        state = nextState,
        profileChanged = profileChanged,
        prewarmGroupsUpdated = prewarmGroupsUpdated,
        shouldClearEmbeddedWebView = profileChanged
    )
}

fun shouldAbortStartPollForSwitch(
    isLocalSwitching: Boolean,
    remoteIsSwitching: Boolean,
    remoteTargetProfile: String,
    currentProfile: String,
    targetProfile: String
): Boolean {
    val normTarget = normalizeComfyProfileId(targetProfile)
    if (isLocalSwitching) return true
    if (remoteIsSwitching) {
        val normRemoteTarget = remoteTargetProfile.trim()
            .takeIf { it.isNotEmpty() }
            ?.let(::normalizeComfyProfileId)
        return normRemoteTarget != null && normRemoteTarget != normTarget
    }
    return normalizeComfyProfileId(currentProfile) != normTarget
}

enum class AsyncSwitchPollStatus {
    CONFIRMED_TARGET,
    STILL_SWITCHING_TIMEOUT,
    MISMATCHED_PROFILE
}

data class AsyncSwitchPollOutcome(
    val status: AsyncSwitchPollStatus,
    val resolvedProfile: String
)

fun evaluateAsyncProfileSwitchPollOutcome(
    finalSnapshot: RemoteComfyStatusSnapshot?,
    requestedProfile: String,
    previousProfile: String
): AsyncSwitchPollOutcome {
    val normReq = normalizeComfyProfileId(requestedProfile)
    val normPrev = normalizeComfyProfileId(previousProfile)
    if (finalSnapshot == null || finalSnapshot.isSwitching) {
        return AsyncSwitchPollOutcome(
            status = AsyncSwitchPollStatus.STILL_SWITCHING_TIMEOUT,
            resolvedProfile = finalSnapshot?.activeProfile ?: normPrev
        )
    }
    val actual = finalSnapshot.activeProfile ?: normPrev
    return if (actual == normReq) {
        AsyncSwitchPollOutcome(
            status = AsyncSwitchPollStatus.CONFIRMED_TARGET,
            resolvedProfile = normReq
        )
    } else {
        AsyncSwitchPollOutcome(
            status = AsyncSwitchPollStatus.MISMATCHED_PROFILE,
            resolvedProfile = actual
        )
    }
}

fun shouldTriggerFallbackAutostartAfterWake(
    isRunning: Boolean,
    isStarting: Boolean,
    isSwitching: Boolean,
    progress: Float,
    statusMessage: String
): Boolean {
    if (isRunning || isStarting || isSwitching) return false
    val low = statusMessage.trim().lowercase(Locale.US)
    val looksFailed = listOf(
        "失败", "异常", "报错", "超时", "拒绝", "未能", "中止", "端口",
        "failed", "error", "timeout", "timed out", "abort", "crash", "refused"
    ).any { it in low }
    if (looksFailed) return false
    // Trigger fallback start only when backend appears idle/unstarted
    return progress <= 0.01f || low.isEmpty() || "未启动" in low || "not started" in low || "已切换" in low || "switched" in low
}

fun resolveStatusFailureLimit(isBusyTransition: Boolean): Int {
    return if (isBusyTransition) 8 else 6
}

fun isDisconnectOrErrorStatusMessage(message: String): Boolean {
    val lower = message.trim().lowercase(Locale.US)
    if (lower.isEmpty()) return false
    val markers = listOf(
        "连接中断", "连接不可用", "连接失败", "已重置本地常驻状态", "鉴权未通过",
        "lost connection", "unreachable", "connection failed", "unauthorized", "disconnected from colab"
    )
    return markers.any { it in lower }
}

fun shouldRefreshStatusMessageOnRecovery(
    silent: Boolean,
    wasConnected: Boolean,
    currentStatusMessage: String
): Boolean {
    return !silent || !wasConnected || isDisconnectOrErrorStatusMessage(currentStatusMessage)
}
