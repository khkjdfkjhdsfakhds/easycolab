package app.easycolab.studio

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkspaceSwitchHelpersTest {

    private fun statusPayload(
        activeProfile: String = "allinone",
        isRunning: Boolean = false,
        isStarting: Boolean = false,
        isSwitching: Boolean? = null,
        switchSeq: Int? = null,
        targetProfile: String? = null,
        publicUrl: String = "",
        simpaiComfyUrl: String = "",
        simpaiComfyReady: Boolean? = null,
        forgeNeoRunning: Boolean = false,
        forgeNeoUrl: String = "",
        progress: Double = 0.0,
        statusMessage: String = "",
        prewarmState: String = "idle",
        prewarmGroups: List<String>? = null
    ): JSONObject {
        val cf = JSONObject()
            .put("active_profile", activeProfile)
            .put("is_running", isRunning)
            .put("is_starting", isStarting)
            .put("public_url", publicUrl)
            .put("simpai_comfy_url", simpaiComfyUrl)
            .put("forge_neo_running", forgeNeoRunning)
            .put("forge_neo_starting", false)
            .put("forge_neo_url", forgeNeoUrl)
            .put("forge_neo_status", "")
            .put("progress", progress)
            .put("status_message", statusMessage)
            .put("prewarm_state", prewarmState)
            .put("queue_running", if (isRunning) 1 else 0)
            .put("queue_pending", 0)
        if (isSwitching != null) cf.put("is_switching", isSwitching)
        if (switchSeq != null) cf.put("switch_seq", switchSeq)
        if (targetProfile != null) cf.put("target_profile", targetProfile)
        if (simpaiComfyReady != null) cf.put("simpai_comfy_ready", simpaiComfyReady)
        if (prewarmGroups != null) cf.put("prewarm_groups", JSONArray(prewarmGroups))
        return JSONObject().put("comfyui", cf)
    }

    @Test
    fun timeoutAndPollPolicies_matchHardenedSwitchingLimits() {
        assertEquals(120L, resolveProfileSwitchTimeoutSec())
        assertEquals(90L, resolveStopComfyTimeoutSec())
        // 480 * 1.5s = 720s for SimpAI cold boot
        assertEquals(480, resolveWorkspacePollMaxAttempts("simpai"))
        assertEquals(480, resolveWorkspacePollMaxAttempts("simpai_studio"))
        assertEquals(180, resolveWorkspacePollMaxAttempts("allinone"))
        assertEquals(180, resolveWorkspacePollMaxAttempts("qwen21"))
    }

    @Test
    fun httpErrorSummaryAndTransientClassification_preserveDetailsWithoutSwallowing() {
        assertEquals(
            "HTTP 504: Gateway timeout waiting for stop",
            extractHttpErrorSummary(504, """{"action_message":"Gateway timeout waiting for stop"}""")
        )
        assertEquals(
            "HTTP 500: Internal failure",
            extractHttpErrorSummary(500, """{"detail":"Internal failure"}""")
        )
        assertEquals("HTTP 502: Bad Gateway HTML", extractHttpErrorSummary(502, "Bad   Gateway\nHTML"))
        assertEquals("HTTP 503", extractHttpErrorSummary(503, ""))

        assertTrue(isTransientSwitchFailure(ApiJsonResult(httpCode = 0, timedOut = true, networkError = true)))
        assertTrue(isTransientSwitchFailure(ApiJsonResult(httpCode = 0, networkError = true)))
        assertTrue(isTransientSwitchFailure(ApiJsonResult(httpCode = 502)))
        assertTrue(isTransientSwitchFailure(ApiJsonResult(httpCode = 503)))
        assertTrue(isTransientSwitchFailure(ApiJsonResult(httpCode = 504)))
        assertFalse(isTransientSwitchFailure(ApiJsonResult(httpCode = 400)))
        assertFalse(isTransientSwitchFailure(ApiJsonResult(httpCode = 401, authFailed = true)))
        assertFalse(isTransientSwitchFailure(ApiJsonResult(httpCode = 403, authFailed = true)))
        assertFalse(isTransientSwitchFailure(ApiJsonResult(httpCode = 500)))
    }

    @Test
    fun switchingBlocksDyingWorkspaceLeakage_forBothLocalAndRemoteSwitching() {
        val localSwitching = clearRuntimeForWorkspaceTransition(
            WorkspaceClientState(
                comfyWorkspaceProfile = "allinone",
                isSwitchingComfyProfile = true,
                switchingTargetProfile = "simpai",
                comfyRunning = true,
                comfyPublicURL = "https://old-allinone.trycloudflare.com",
                simpaiComfyURL = "https://stale-comfy.trycloudflare.com",
                forgeNeoRunning = true,
                forgeNeoURL = "https://stale-forge.trycloudflare.com",
                comfyProgress = 0.9f,
                comfyPrewarmState = "done"
            )
        )
        assertFalse(localSwitching.comfyRunning)
        assertEquals("", localSwitching.comfyPublicURL)
        assertEquals("", localSwitching.simpaiComfyURL)
        assertFalse(localSwitching.forgeNeoRunning)
        assertEquals("", localSwitching.forgeNeoURL)
        assertEquals(0f, localSwitching.comfyProgress)
        assertEquals("idle", localSwitching.comfyPrewarmState)

        // Heartbeat arrives mid-teardown with dying allinone running=true & public_url
        val dyingSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "allinone",
                isRunning = true,
                publicUrl = "https://old-allinone.trycloudflare.com",
                progress = 1.0,
                prewarmState = "done"
            )
        )!!
        val duringLocalSwitch = reconcileWorkspaceStatus(localSwitching, dyingSnap, nowMs = 10_000L)
        assertFalse(duringLocalSwitch.state.comfyRunning)
        assertEquals("", duringLocalSwitch.state.comfyPublicURL)
        assertEquals("allinone", duringLocalSwitch.state.comfyWorkspaceProfile)

        // Remote backend announces is_switching=true (e.g., from another device or api_comfyui_start)
        val steady = WorkspaceClientState(
            comfyWorkspaceProfile = "allinone",
            comfyRunning = true,
            comfyPublicURL = "https://old-allinone.trycloudflare.com"
        )
        val remoteSwitchingSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "allinone",
                isRunning = true,
                isSwitching = true,
                switchSeq = 7,
                targetProfile = "simpai",
                publicUrl = "https://old-allinone.trycloudflare.com",
                statusMessage = "Switching to SimpAI..."
            )
        )!!
        val duringRemoteSwitch = reconcileWorkspaceStatus(steady, remoteSwitchingSnap, nowMs = 10_000L)
        assertTrue(duringRemoteSwitch.state.remoteIsSwitching)
        assertEquals(7, duringRemoteSwitch.state.remoteSwitchSeq)
        assertEquals("simpai", duringRemoteSwitch.state.remoteTargetProfile)
        assertFalse(duringRemoteSwitch.state.comfyRunning)
        assertEquals("", duringRemoteSwitch.state.comfyPublicURL)
        assertTrue(duringRemoteSwitch.shouldClearEmbeddedWebView)
    }

    @Test
    fun switchSeqMonotonicGuard_dropsStaleOutOfOrderResponses() {
        val current = WorkspaceClientState(
            comfyWorkspaceProfile = "simpai",
            remoteSwitchSeq = 5,
            comfyRunning = true,
            comfyPublicURL = "https://new-simpai.trycloudflare.com"
        )
        val staleSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "allinone",
                isRunning = true,
                switchSeq = 4,
                publicUrl = "https://old-allinone.trycloudflare.com"
            )
        )!!
        val transition = reconcileWorkspaceStatus(current, staleSnap, nowMs = 20_000L)
        assertTrue(transition.ignoredStalePacket)
        assertEquals("simpai", transition.state.comfyWorkspaceProfile)
        assertEquals("https://new-simpai.trycloudflare.com", transition.state.comfyPublicURL)
    }

    @Test
    fun startTargetProfileProtection_preventsOldProfileOverwriteDuringTransition() {
        val startingSimpAI = WorkspaceClientState(
            comfyWorkspaceProfile = "simpai",
            comfyStarting = true,
            pendingStartTargetProfile = "simpai",
            pendingStartRequestedAtMs = 1_000L
        )
        // Older backend returns OLD active_profile while background start thread tears down allinone
        val transitionalSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "allinone",
                isRunning = true,
                isStarting = true,
                publicUrl = "https://dying-allinone.trycloudflare.com",
                statusMessage = "Stopping old workspace..."
            )
        )!!
        val t1 = reconcileWorkspaceStatus(startingSimpAI, transitionalSnap, nowMs = 5_000L)
        assertEquals("simpai", t1.state.comfyWorkspaceProfile)
        assertTrue(t1.state.comfyStarting)
        assertFalse(t1.state.comfyRunning)
        assertEquals("", t1.state.comfyPublicURL)
        assertEquals("simpai", t1.state.pendingStartTargetProfile)

        // Once backend finishes transitioning to simpai & boots up, pendingStartTargetProfile clears
        val readySnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "simpai",
                isRunning = true,
                isStarting = false,
                publicUrl = "https://live-simpai.trycloudflare.com",
                simpaiComfyUrl = "https://live-simpai-comfy.trycloudflare.com",
                simpaiComfyReady = true
            )
        )!!
        val t2 = reconcileWorkspaceStatus(t1.state, readySnap, nowMs = 20_000L)
        assertEquals("simpai", t2.state.comfyWorkspaceProfile)
        assertTrue(t2.state.comfyRunning)
        assertFalse(t2.state.comfyStarting)
        assertNull(t2.state.pendingStartTargetProfile)
        assertEquals("https://live-simpai.trycloudflare.com", t2.state.comfyPublicURL)
        assertTrue(t2.state.simpaiComfyReady)
    }

    @Test
    fun reconnectAdoptsStoppedRemoteWorkspace_andNeverTriggersSilentRevert() {
        val freshAndroidClient = WorkspaceClientState(
            comfyWorkspaceProfile = "qwen21",
            remoteComfyProfileSynced = false
        )
        val stoppedSimpAISnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "simpai",
                isRunning = false,
                isStarting = false
            )
        )!!
        val transition = reconcileWorkspaceStatus(freshAndroidClient, stoppedSimpAISnap, nowMs = 30_000L)
        assertEquals("simpai", transition.state.comfyWorkspaceProfile)
        assertTrue(transition.profileChanged)
        assertTrue(transition.state.remoteComfyProfileSynced)
        assertEquals("/content/drive/MyDrive/EasyColab_SimpAI", transition.state.comfyPersistRoot)
    }

    @Test
    fun pendingStartProtection_preventsPreStartHeartbeatRevert_inBothDirections() {
        for ((fromProfile, targetProfile) in listOf("simpai" to "allinone", "allinone" to "simpai")) {
            val starting = WorkspaceClientState(
                comfyWorkspaceProfile = targetProfile,
                remoteSwitchSeq = 3,
                remoteStatusSeq = 6,
                comfyRunning = false,
                comfyStarting = true,
                comfyProgress = 0.05f,
                pendingStartTargetProfile = targetProfile,
                pendingStartRequestedAtMs = 10_000L,
                pendingStartBaseSwitchSeq = 3,
                pendingStartAwaitingServerAck = true,
                comfyStatusMessage = "Stopped $fromProfile"
            )
            // Pre-start heartbeat: active_profile already equals targetProfile, same switch_seq=3, is_starting=false
            val preStartHb = parseRemoteComfyStatusSnapshot(
                statusPayload(
                    activeProfile = targetProfile,
                    isRunning = false,
                    isStarting = false,
                    isSwitching = false,
                    switchSeq = 3,
                    statusMessage = "Stopped $fromProfile"
                )
            )!!
            val t1 = reconcileWorkspaceStatus(starting, preStartHb, nowMs = 11_200L)
            assertTrue("$fromProfile->$targetProfile: comfyStarting must stay true", t1.state.comfyStarting)
            assertFalse("$fromProfile->$targetProfile: comfyRunning must stay false", t1.state.comfyRunning)
            assertTrue("$fromProfile->$targetProfile: progress must not reset to 0", t1.state.comfyProgress > 0f)
            assertEquals(targetProfile, t1.state.pendingStartTargetProfile)
            assertTrue(t1.state.pendingStartAwaitingServerAck)

            // Late mid-switch heartbeat with older status_seq (or same switch_seq while awaiting start ack)
            val staleMidSwitchJson = statusPayload(
                activeProfile = fromProfile,
                isRunning = false,
                isStarting = false,
                isSwitching = true,
                switchSeq = 3,
                targetProfile = targetProfile,
                statusMessage = "Switching..."
            )
            staleMidSwitchJson.getJSONObject("comfyui").put("status_seq", 5)
            val staleMidSwitchSnap = parseRemoteComfyStatusSnapshot(staleMidSwitchJson)!!
            val t2 = reconcileWorkspaceStatus(t1.state, staleMidSwitchSnap, nowMs = 11_500L)
            assertTrue("$fromProfile->$targetProfile: stale mid-switch packet must be ignored or held", t2.state.comfyStarting)
            assertFalse("$fromProfile->$targetProfile: remoteIsSwitching must not flicker true", t2.state.remoteIsSwitching)

            // Once server accepts /start (switchSeq=4, isStarting=true), normal tracking resumes
            val ackJson = statusPayload(
                activeProfile = targetProfile,
                isRunning = false,
                isStarting = true,
                isSwitching = false,
                switchSeq = 4,
                progress = 0.12,
                statusMessage = "Starting $targetProfile"
            )
            ackJson.getJSONObject("comfyui").put("status_seq", 7)
            val t3 = reconcileWorkspaceStatus(t2.state, parseRemoteComfyStatusSnapshot(ackJson)!!, nowMs = 12_000L)
            assertTrue(t3.state.comfyStarting)
            assertFalse(t3.state.pendingStartAwaitingServerAck)
            assertEquals(4, t3.state.remoteSwitchSeq)
            assertEquals(7, t3.state.remoteStatusSeq)

            // Ready packet clears pendingStartTargetProfile
            val readyJson = statusPayload(
                activeProfile = targetProfile,
                isRunning = true,
                isStarting = false,
                isSwitching = false,
                switchSeq = 4,
                publicUrl = "https://live-$targetProfile.trycloudflare.com",
                progress = 1.0
            )
            readyJson.getJSONObject("comfyui").put("status_seq", 8)
            val t4 = reconcileWorkspaceStatus(t3.state, parseRemoteComfyStatusSnapshot(readyJson)!!, nowMs = 20_000L)
            assertTrue(t4.state.comfyRunning)
            assertFalse(t4.state.comfyStarting)
            assertNull(t4.state.pendingStartTargetProfile)
        }
    }

    @Test
    fun pendingStartProtection_releasesAfterGraceExpiresWhenStartNeverReachedServer() {
        val starting = WorkspaceClientState(
            comfyWorkspaceProfile = "simpai",
            remoteSwitchSeq = 3,
            remoteStatusSeq = 6,
            comfyRunning = false,
            comfyStarting = true,
            comfyProgress = 0.05f,
            pendingStartTargetProfile = "simpai",
            pendingStartRequestedAtMs = 10_000L,
            pendingStartBaseSwitchSeq = 3,
            pendingStartAwaitingServerAck = true
        )
        val stoppedHb = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "simpai",
                isRunning = false,
                isStarting = false,
                isSwitching = false,
                switchSeq = 3
            )
        )!!
        val expired = reconcileWorkspaceStatus(
            starting,
            stoppedHb,
            nowMs = 10_000L + START_PROFILE_TRANSITION_GRACE_MS + 1_000L
        )
        assertFalse(expired.state.comfyStarting)
        assertNull(expired.state.pendingStartTargetProfile)
        assertFalse(expired.state.pendingStartAwaitingServerAck)
    }

    @Test
    fun prewarmGroupsSync_adoptsInitialAndRemoteChangesWithoutClobberingLocalEdits() {
        val initial = WorkspaceClientState(
            comfyWorkspaceProfile = "allinone",
            allInOnePrewarmGroups = listOf("qwen21"),
            remotePrewarmGroupsSynced = false
        )
        val snap1 = parseRemoteComfyStatusSnapshot(
            statusPayload(activeProfile = "allinone", prewarmGroups = listOf("sdxl", "h3_image"))
        )!!
        val t1 = reconcileWorkspaceStatus(initial, snap1, nowMs = 1_000L)
        assertTrue(t1.prewarmGroupsUpdated)
        assertEquals(listOf("sdxl", "h3_image"), t1.state.allInOnePrewarmGroups)
        assertTrue(t1.state.remotePrewarmGroupsSynced)

        // User toggles a chip locally before clicking Prewarm; server still reports old prewarm_groups
        val afterLocalToggle = t1.state.copy(allInOnePrewarmGroups = listOf("qwen21", "sdxl", "h3_image"))
        val t2 = reconcileWorkspaceStatus(afterLocalToggle, snap1, nowMs = 4_000L)
        assertFalse(t2.prewarmGroupsUpdated)
        assertEquals(listOf("qwen21", "sdxl", "h3_image"), t2.state.allInOnePrewarmGroups)

        // Another client or server updates prewarm_groups -> client adopts new remote list
        val snap2 = parseRemoteComfyStatusSnapshot(
            statusPayload(activeProfile = "allinone", prewarmGroups = listOf("h3_video"))
        )!!
        val t3 = reconcileWorkspaceStatus(t2.state, snap2, nowMs = 7_000L)
        assertTrue(t3.prewarmGroupsUpdated)
        assertEquals(listOf("h3_video"), t3.state.allInOnePrewarmGroups)
    }

    @Test
    fun optionalBackendFields_remainBackwardCompatibleWithOlderServers() {
        val legacyPayload = JSONObject().put(
            "comfyui",
            JSONObject()
                .put("active_profile", "simpai")
                .put("is_running", true)
                .put("is_starting", false)
                .put("public_url", "https://legacy-simpai.trycloudflare.com")
                .put("simpai_comfy_url", "https://legacy-comfy.trycloudflare.com")
        )
        val snap = parseRemoteComfyStatusSnapshot(legacyPayload)
        assertNotNull(snap)
        assertFalse(snap!!.isSwitching)
        assertNull(snap.switchSeq)
        assertEquals("", snap.targetProfile)
        // Fallback when simpai_comfy_ready is absent: derived from simpai_comfy_url presence
        assertTrue(snap.simpaiComfyReady)

        // Explicit simpai_comfy_ready=false overrides non-empty URL
        val explicitNotReady = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "simpai",
                isRunning = true,
                publicUrl = "https://live-simpai.trycloudflare.com",
                simpaiComfyUrl = "https://dead-comfy.trycloudflare.com",
                simpaiComfyReady = false
            )
        )!!
        assertFalse(explicitNotReady.simpaiComfyReady)
    }

    @Test
    fun trustedWebViewUrls_alwaysIncludesInitialUrlAndRotatedTunnels() {
        // Even if comfyPublicUrl briefly flickers blank, initialUrl stays trusted (prevents blank WebView)
        val trusted = buildTrustedWebViewUrls(
            initialUrl = "https://simpai-main.trycloudflare.com/canvas-workbench/app",
            baseUrl = "https://control-plane.gradio.live/",
            comfyPublicUrl = "",
            simpaiComfyUrl = "https://simpai-comfy.trycloudflare.com/",
            forgeNeoUrl = "http://insecure.example.com"
        )
        assertTrue(isTrustedTunnelUrl("https://simpai-main.trycloudflare.com/canvas-workbench/app", trusted))
        assertTrue(isTrustedTunnelUrl("https://control-plane.gradio.live/minimax_api/status", trusted))
        assertTrue(isTrustedTunnelUrl("https://simpai-comfy.trycloudflare.com/", trusted))
        assertFalse(isTrustedTunnelUrl("http://insecure.example.com", trusted))

        // After workspace switch / tunnel rotation, dynamic rebuild trusts the new host
        val rotated = buildTrustedWebViewUrls(
            initialUrl = "https://new-qwen21.trycloudflare.com/",
            baseUrl = "https://control-plane.gradio.live",
            comfyPublicUrl = "https://new-qwen21.trycloudflare.com/",
            simpaiComfyUrl = "",
            forgeNeoUrl = ""
        )
        assertTrue(isTrustedTunnelUrl("https://new-qwen21.trycloudflare.com/api/queue", rotated))
        assertFalse(isTrustedTunnelUrl("https://simpai-main.trycloudflare.com/", rotated))
    }

    @Test
    fun webViewHttpAuthGate_allowsParallelInitialSubrequestsAndCancelsReal401Loops() {
        val gate = WebViewHttpAuthGate(maxRejectedRetries = 2, maxInitialBurstPerLoad = 48)
        val host = "simpai-main.trycloudflare.com"
        val realm = "EasyColab"

        // 20 concurrent subresource / API / iframe Basic Auth challenges with valid password must ALL proceed
        repeat(20) {
            assertEquals(
                WebViewAuthDecision.PROCEED,
                gate.evaluateChallenge(host, realm, "GoodPassword123456789012", useHttpAuthUsernamePassword = true)
            )
        }
        gate.onPageFinished()

        // Wrong password: first challenge (useCached=true), then 2 retries (useCached=false), then 3rd fails + toasts ONCE
        assertEquals(
            WebViewAuthDecision.PROCEED,
            gate.evaluateChallenge(host, realm, "WrongPassword12345678901", useHttpAuthUsernamePassword = true)
        )
        assertEquals(
            WebViewAuthDecision.PROCEED,
            gate.evaluateChallenge(host, realm, "WrongPassword12345678901", useHttpAuthUsernamePassword = false)
        )
        assertEquals(
            WebViewAuthDecision.PROCEED,
            gate.evaluateChallenge(host, realm, "WrongPassword12345678901", useHttpAuthUsernamePassword = false)
        )
        assertEquals(
            WebViewAuthDecision.CANCEL_AND_TOAST_401,
            gate.evaluateChallenge(host, realm, "WrongPassword12345678901", useHttpAuthUsernamePassword = false)
        )
        // Subsequent failures with same wrong password cancel silently without spamming toasts
        assertEquals(
            WebViewAuthDecision.CANCEL_SILENT,
            gate.evaluateChallenge(host, realm, "WrongPassword12345678901", useHttpAuthUsernamePassword = false)
        )

        // Updating password automatically resets gate for that host/realm
        assertEquals(
            WebViewAuthDecision.PROCEED,
            gate.evaluateChallenge(host, realm, "FixedPassword12345678901", useHttpAuthUsernamePassword = false)
        )
    }

    @Test
    fun resetWorkspaceStateAndFallbackAutostartGuard_clearAllStaleFieldsSafely() {
        val reset = createResetWorkspaceClientState(
            currentProfile = "simpai",
            defaultStatusMessage = "Cloud ComfyUI Studio Not Started",
            currentPrewarmGroups = listOf("qwen21", "sdxl")
        )
        assertEquals("simpai", reset.comfyWorkspaceProfile)
        assertFalse(reset.isSwitchingComfyProfile)
        assertNull(reset.switchingTargetProfile)
        assertFalse(reset.remoteIsSwitching)
        assertEquals(0, reset.remoteSwitchSeq)
        assertEquals("", reset.remoteTargetProfile)
        assertFalse(reset.isStoppingComfyUI)
        assertNull(reset.pendingStartTargetProfile)
        assertEquals(0L, reset.pendingStartRequestedAtMs)
        assertFalse(reset.comfyRunning)
        assertFalse(reset.comfyStarting)
        assertEquals("", reset.comfyPublicURL)
        assertEquals("", reset.simpaiComfyURL)
        assertFalse(reset.simpaiComfyReady)
        assertFalse(reset.forgeNeoRunning)
        assertFalse(reset.forgeNeoStarting)
        assertEquals("", reset.forgeNeoURL)
        assertEquals("", reset.forgeNeoStatus)
        assertEquals(0f, reset.comfyProgress)
        assertEquals("idle", reset.comfyPrewarmState)
        assertEquals("", reset.comfyPrewarmMessage)
        assertEquals(0, reset.comfyQueueRunning)
        assertEquals(0, reset.comfyQueuePending)
        assertFalse(reset.remoteComfyProfileSynced)
        assertFalse(reset.remotePrewarmGroupsSynced)
        assertNull(reset.lastRemotePrewarmGroups)
        assertEquals(listOf("qwen21", "sdxl"), reset.allInOnePrewarmGroups)

        // Fallback autostart triggers when idle, NOT when already failed with error
        assertTrue(
            shouldTriggerFallbackAutostartAfterWake(
                isRunning = false,
                isStarting = false,
                isSwitching = false,
                progress = 0f,
                statusMessage = "尚未启动云端 ComfyUI 工作台"
            )
        )
        assertFalse(
            shouldTriggerFallbackAutostartAfterWake(
                isRunning = false,
                isStarting = false,
                isSwitching = false,
                progress = 0.4f,
                statusMessage = "SimpAI 启动失败：端口 28186 冲突"
            )
        )
        assertFalse(
            shouldTriggerFallbackAutostartAfterWake(
                isRunning = false,
                isStarting = true,
                isSwitching = false,
                progress = 0.2f,
                statusMessage = "正在启动..."
            )
        )
    }

    @Test
    fun startToRemoteIsSwitchingToStartingToRunning_tracksThroughFullBackendLifecycle() {
        // 1. Client requests start(profile=simpai)
        val initial = WorkspaceClientState(
            comfyWorkspaceProfile = "simpai",
            comfyStarting = true,
            pendingStartTargetProfile = "simpai",
            pendingStartRequestedAtMs = 1_000L
        )
        // 2. Backend immediately returns is_switching=true, target_profile=simpai while stopping OLD allinone
        val switchingSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "allinone",
                isRunning = false,
                isStarting = true,
                isSwitching = true,
                switchSeq = 3,
                targetProfile = "simpai",
                statusMessage = "Stopping allinone & switching to simpai..."
            )
        )!!
        val t1 = reconcileWorkspaceStatus(initial, switchingSnap, nowMs = 2_000L)
        assertTrue(t1.state.remoteIsSwitching)
        assertEquals("simpai", t1.state.remoteTargetProfile)
        assertEquals("simpai", t1.state.pendingStartTargetProfile)
        assertFalse(t1.state.comfyRunning)
        // Poll MUST continue (not abort!) because remoteIsSwitching targets the same profile "simpai"
        assertFalse(
            shouldAbortStartPollForSwitch(
                isLocalSwitching = t1.state.isSwitchingComfyProfile,
                remoteIsSwitching = t1.state.remoteIsSwitching,
                remoteTargetProfile = t1.state.remoteTargetProfile,
                currentProfile = t1.state.comfyWorkspaceProfile,
                targetProfile = "simpai"
            )
        )
        // Poll MUST abort if remote switch targets a DIFFERENT profile (e.g. qwen21) or local switch starts
        assertTrue(
            shouldAbortStartPollForSwitch(
                isLocalSwitching = false,
                remoteIsSwitching = true,
                remoteTargetProfile = "qwen21",
                currentProfile = "simpai",
                targetProfile = "simpai"
            )
        )
        assertTrue(
            shouldAbortStartPollForSwitch(
                isLocalSwitching = true,
                remoteIsSwitching = false,
                remoteTargetProfile = "",
                currentProfile = "simpai",
                targetProfile = "simpai"
            )
        )

        // 3. Backend finishes switching -> is_switching=false, active_profile=simpai, is_starting=true
        val bootingSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "simpai",
                isRunning = false,
                isStarting = true,
                isSwitching = false,
                switchSeq = 3,
                progress = 0.45,
                statusMessage = "Booting SimpAI Studio..."
            )
        )!!
        val t2 = reconcileWorkspaceStatus(t1.state, bootingSnap, nowMs = 12_000L)
        assertFalse(t2.state.remoteIsSwitching)
        assertTrue(t2.state.comfyStarting)
        assertEquals("simpai", t2.state.comfyWorkspaceProfile)
        assertFalse(
            shouldAbortStartPollForSwitch(
                isLocalSwitching = t2.state.isSwitchingComfyProfile,
                remoteIsSwitching = t2.state.remoteIsSwitching,
                remoteTargetProfile = t2.state.remoteTargetProfile,
                currentProfile = t2.state.comfyWorkspaceProfile,
                targetProfile = "simpai"
            )
        )

        // 4. Backend becomes ready -> is_running=true, public_url set, pendingStartTargetProfile cleared
        val runningSnap = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "simpai",
                isRunning = true,
                isStarting = false,
                isSwitching = false,
                switchSeq = 3,
                publicUrl = "https://simpai-ready.trycloudflare.com",
                simpaiComfyUrl = "https://simpai-comfy-ready.trycloudflare.com",
                simpaiComfyReady = true
            )
        )!!
        val t3 = reconcileWorkspaceStatus(t2.state, runningSnap, nowMs = 30_000L)
        assertTrue(t3.state.comfyRunning)
        assertFalse(t3.state.comfyStarting)
        assertFalse(t3.state.remoteIsSwitching)
        assertNull(t3.state.pendingStartTargetProfile)
        assertEquals("https://simpai-ready.trycloudflare.com", t3.state.comfyPublicURL)
        assertTrue(t3.state.simpaiComfyReady)
    }

    @Test
    fun asyncProfileSwitchPollOutcome_andExpiredPendingStartCleanup_neverReportFakeSuccess() {
        // Still switching at poll exhaustion -> STILL_SWITCHING_TIMEOUT
        val stillSwitching = parseRemoteComfyStatusSnapshot(
            statusPayload(activeProfile = "allinone", isSwitching = true, targetProfile = "simpai")
        )
        val timeoutOutcome = evaluateAsyncProfileSwitchPollOutcome(stillSwitching, "simpai", "allinone")
        assertEquals(AsyncSwitchPollStatus.STILL_SWITCHING_TIMEOUT, timeoutOutcome.status)
        assertEquals("allinone", timeoutOutcome.resolvedProfile)

        // Switching finished but backend stayed on old profile -> MISMATCHED_PROFILE
        val stayedOld = parseRemoteComfyStatusSnapshot(
            statusPayload(activeProfile = "allinone", isSwitching = false)
        )
        val mismatchOutcome = evaluateAsyncProfileSwitchPollOutcome(stayedOld, "simpai", "allinone")
        assertEquals(AsyncSwitchPollStatus.MISMATCHED_PROFILE, mismatchOutcome.status)
        assertEquals("allinone", mismatchOutcome.resolvedProfile)

        // Switching finished and backend confirmed target -> CONFIRMED_TARGET
        val confirmedNew = parseRemoteComfyStatusSnapshot(
            statusPayload(activeProfile = "simpai", isSwitching = false)
        )
        val okOutcome = evaluateAsyncProfileSwitchPollOutcome(confirmedNew, "simpai", "allinone")
        assertEquals(AsyncSwitchPollStatus.CONFIRMED_TARGET, okOutcome.status)
        assertEquals("simpai", okOutcome.resolvedProfile)

        // Steady-state Step 4 clears expired pendingStartTargetProfile even if OLD profile is still running
        val expiredStart = WorkspaceClientState(
            comfyWorkspaceProfile = "simpai",
            comfyStarting = true,
            pendingStartTargetProfile = "simpai",
            pendingStartRequestedAtMs = 1_000L
        )
        val oldStillRunning = parseRemoteComfyStatusSnapshot(
            statusPayload(
                activeProfile = "allinone",
                isRunning = true,
                isStarting = false,
                publicUrl = "https://still-allinone.trycloudflare.com"
            )
        )!!
        val afterGrace = reconcileWorkspaceStatus(
            expiredStart,
            oldStillRunning,
            nowMs = 1_000L + START_PROFILE_TRANSITION_GRACE_MS + 5_000L
        )
        assertNull(afterGrace.state.pendingStartTargetProfile)
        assertEquals("allinone", afterGrace.state.comfyWorkspaceProfile)
    }

    @Test
    fun androidBootScriptBody_hasFuseRemountStashBoundedRcloneCredsAndIngressShutdownParity() {
        val script = buildAndroidRemoteBootScriptBody()

        // 1. Stale ENOTCONN FUSE mount recovery via lazy unmount
        assertTrue(script.contains("_stale_fuse = True"))
        assertTrue(script.contains("""["fusermount3", "-uz", _drive_mount_dir]"""))
        assertTrue(script.contains("""["fusermount", "-uz", _drive_mount_dir]"""))
        assertTrue(script.contains("""["umount", "-l", _drive_mount_dir]"""))

        // 2. Real-machine Colab FUSE 2.9.9 + rclone v1.76.0 non-empty mountpoint stash (+ EBUSY entry-move fallback)
        assertTrue(script.contains(".MyDrive_premount_backup_"))
        assertTrue(script.contains("os.rename(_drive_mount_dir, _stash_dir)"))
        assertTrue(script.contains("shutil.move(os.path.join(_drive_mount_dir, _entry), os.path.join(_stash_dir, _entry))"))
        assertTrue(script.contains("os.makedirs(_drive_mount_dir, exist_ok=True)"))
        assertTrue(
            script.indexOf("os.rename(_drive_mount_dir, _stash_dir)") <
                script.indexOf(""" "rclone", "mount", "easycolab_gdrive:EasyColab_Drive" """.trim())
        )

        // 3. Bounded rclone mount timeout/retry flags
        for (flag in listOf(
            """"--timeout", "30s"""",
            """"--contimeout", "15s"""",
            """"--low-level-retries", "3"""",
            """"--retries", "2"""",
            """"--retries-sleep", "2s""""
        )) {
            assertTrue("Missing bounded rclone flag $flag", script.contains(flag))
        }

        // 4. Private client_id/client_secret preservation & VFS sibling refresh
        assertTrue(script.contains("def _preserve_private_creds_in_conf("))
        assertTrue(script.contains("_preserve_private_creds_in_conf(rc_stage, rc_existing)"))
        assertTrue(script.contains("EasyColab_AllInOne"))
        assertTrue(script.contains("EasyColab_SimpAI"))
        assertTrue(script.contains("_trigger_vfs_refresh()"))

        // 5. Graceful bounded wait for old app.py & nginx ingress shutdown
        assertTrue(script.contains("def _wait_old_app_and_ingress_shutdown():"))
        assertTrue(script.contains("_ingress_ports = (7860, 27860, 8188, 8186, 8191, 8192)"))
        assertTrue(script.contains("easycolab-auth.*nginx"))
        assertTrue(script.contains("_wait_old_app_and_ingress_shutdown()"))
    }

    @Test
    fun statusRecoveryHelpers_relaxFailureLimitDuringTransitionsAndClearStaleDisconnectBanner() {
        assertEquals(6, resolveStatusFailureLimit(isBusyTransition = false))
        assertEquals(8, resolveStatusFailureLimit(isBusyTransition = true))

        assertTrue(isDisconnectOrErrorStatusMessage("与云端连接中断，可点「连接」重试。"))
        assertTrue(isDisconnectOrErrorStatusMessage("Lost connection to cloud server."))
        assertTrue(isDisconnectOrErrorStatusMessage("云端连接不可用 (HTTP 502)，实例可能已休眠或释放。"))
        assertFalse(isDisconnectOrErrorStatusMessage("已连接 NVIDIA L4 · ComfyUI 画布在线就绪！"))

        // Explicit poll always refreshes
        assertTrue(
            shouldRefreshStatusMessageOnRecovery(
                silent = false,
                wasConnected = true,
                currentStatusMessage = "已连接 NVIDIA L4 · ComfyUI 画布在线就绪！"
            )
        )
        // Silent reconnect from disconnected or stuck disconnect banner clears banner
        assertTrue(
            shouldRefreshStatusMessageOnRecovery(
                silent = true,
                wasConnected = false,
                currentStatusMessage = "与云端连接中断，可点「连接」重试。"
            )
        )
        assertTrue(
            shouldRefreshStatusMessageOnRecovery(
                silent = true,
                wasConnected = true,
                currentStatusMessage = "与云端连接中断，可点「连接」重试。"
            )
        )
        // Steady connected silent heartbeat leaves custom/progress banner intact
        assertFalse(
            shouldRefreshStatusMessageOnRecovery(
                silent = true,
                wasConnected = true,
                currentStatusMessage = "正在部署 SimpAI 全能工作台..."
            )
        )
    }
}
