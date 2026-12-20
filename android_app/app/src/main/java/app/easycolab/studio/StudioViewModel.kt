package app.easycolab.studio

import android.app.Activity
import android.app.Application
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Base64
import android.widget.Toast
import androidx.browser.customtabs.CustomTabsIntent
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableDoubleStateOf
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.FileProvider
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InterruptedIOException
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URLEncoder
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit

enum class AppTab(val index: Int) {
    CREATE(0),
    CLOUD(1),
    GALLERY(2),
    SETTINGS(3)
}

class StudioViewModel(application: Application) : AndroidViewModel(application) {

    internal val appContext: Context = application.applicationContext
    internal val prefs = appContext.getSharedPreferences("easycolab_prefs", Context.MODE_PRIVATE)
    internal val bridge = ColabNativeBridge.getInstance(appContext)

    internal val apiClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .build()

    val localGalleryDir: File = File(appContext.filesDir, "gallery").apply { mkdirs() }

    var selectedTab by mutableStateOf(AppTab.CREATE)

    // Preferences & Privacy
    var maskServerURL by mutableStateOf(prefs.getBoolean("maskServerURL", false))
        private set

    fun updateMaskServerURL(enabled: Boolean) {
        maskServerURL = enabled
        prefs.edit().putBoolean("maskServerURL", enabled).apply()
    }

    var colabServerURL by mutableStateOf(prefs.getString("colabServerURL", "") ?: "")
        private set

    fun updateColabServerURL(url: String) {
        val prev = normalizedBaseURL
        colabServerURL = url
        prefs.edit().putString("colabServerURL", url).apply()
        if (prev != normalizedBaseURL) {
            localSwitchGeneration += 1
            localStartGeneration += 1
            localStopGeneration += 1
            isSwitchingComfyProfile = false
            switchingTargetProfile = null
            isStoppingComfyUI = false
            comfyStarting = false
            remoteApiKeySynced = false
            remoteIdleSynced = false
            remoteContextSynced = false
            remoteComfyProfileSynced = false
            remotePrewarmGroupsSynced = false
            lastRemotePrewarmGroups = null
            remoteSwitchSeq = 0
            remoteStatusSeq = 0
            remoteIsSwitching = false
            remoteTargetProfile = ""
            pendingStartTargetProfile = null
            pendingStartRequestedAtMs = 0L
            pendingStartBaseSwitchSeq = 0
            pendingStartAwaitingServerAck = false
            remoteManifestFetchedForUrl = ""
            closeAndClearEmbeddedWebView()
        }
    }

    var adminPassword by mutableStateOf(
        prefs.getString("adminPassword", null)?.takeIf { isValidAdminPassword(it) } ?: run {
            val gen = generateUrlSafeAdminPassword(24)
            prefs.edit().putString("adminPassword", gen).apply()
            gen
        }
    )
        private set

    fun updateAdminPassword(newPassword: String) {
        val prev = adminPassword
        val clean = newPassword.trim()
        if (clean.isEmpty()) {
            val gen = generateUrlSafeAdminPassword(24)
            adminPassword = gen
            prefs.edit().putString("adminPassword", gen).apply()
            if (prev != gen) clearEmbeddedWebViewAuthAndCache()
            return
        }
        adminPassword = clean
        prefs.edit().putString("adminPassword", clean).apply()
        if (prev != clean) clearEmbeddedWebViewAuthAndCache()
    }

    fun regenerateAdminPassword(): String {
        val gen = generateUrlSafeAdminPassword(24)
        adminPassword = gen
        prefs.edit().putString("adminPassword", gen).apply()
        clearEmbeddedWebViewAuthAndCache()
        return gen
    }

    fun ensureValidAdminPassword(): String {
        if (!isValidAdminPassword(adminPassword)) {
            return regenerateAdminPassword()
        }
        return adminPassword
    }

    var hfToken by mutableStateOf(
        prefs.getString("hfToken", "")?.takeIf { it.isNotBlank() }
            ?: bridge.loadHfMirrorConfig().second
    )
        private set

    fun updateHfToken(token: String) {
        hfToken = token
        prefs.edit().putString("hfToken", token).apply()
        bridge.saveHfMirrorConfig(comfyHFModelRepo, token)
        refreshPortableChannelStatus()
    }

    var comfyHFModelRepo by mutableStateOf(
        prefs.getString("comfyHFModelRepo", "")?.takeIf { it.isNotBlank() }
            ?: bridge.loadHfMirrorConfig().first
    )
        private set

    fun updateComfyHFModelRepo(repo: String) {
        comfyHFModelRepo = repo
        prefs.edit().putString("comfyHFModelRepo", repo).apply()
        bridge.saveHfMirrorConfig(repo, hfToken)
        refreshPortableChannelStatus()
    }

    var autoSaveToGallery by mutableStateOf(prefs.getBoolean("autoSaveToGallery", true))
        private set

    fun updateAutoSaveToGallery(enabled: Boolean) {
        autoSaveToGallery = enabled
        prefs.edit().putBoolean("autoSaveToGallery", enabled).apply()
    }

    var showOnboardingDialog by mutableStateOf(!prefs.getBoolean("hasSeenAndroidOnboardingV1", false))
        private set

    fun setOnboardingVisible(visible: Boolean) {
        showOnboardingDialog = visible
        if (!visible) {
            prefs.edit().putBoolean("hasSeenAndroidOnboardingV1", true).apply()
        }
    }

    // Native Google OAuth & Cloud Billing State
    var cliLoggedIn by mutableStateOf(false)
    var isAuthenticatingGoogle by mutableStateOf(false)
    var isSwitchingGoogleAccount by mutableStateOf(false)
    var accountEmail by mutableStateOf("")
    var savedGoogleAccounts by mutableStateOf(bridge.listSavedAccounts())
    var showOAuthCodeDialog by mutableStateOf(false)
    var oauthCodeText by mutableStateOf("")
    var officialCUBalance by mutableStateOf<Double?>(null)
    var officialBurnRate by mutableStateOf<Double?>(null)
    var activeVMCount by mutableIntStateOf(0)
    var activeCloudAssignments by mutableStateOf<List<CloudAssignmentItem>>(emptyList())
    var releasingAssignmentEndpoints by mutableStateOf<Set<String>>(emptySet())
    var pendingReleaseAssignment by mutableStateOf<CloudAssignmentItem?>(null)
    var hasCustomOAuth by mutableStateOf(bridge.hasCustomOAuthConfig())
    var hasDriveDirectChannel by mutableStateOf(bridge.hasRcloneDriveConf())
    var hasHfMirrorChannel by mutableStateOf(bridge.hasHfMirrorConfig())
    var hfMirrorRepoDisplay by mutableStateOf(bridge.loadHfMirrorConfig().first)
    var enableDriveHotUpdate by mutableStateOf(prefs.getBoolean("enableDriveHotUpdate", true))
        private set

    fun updateEnableDriveHotUpdate(enabled: Boolean) {
        enableDriveHotUpdate = enabled
        prefs.edit().putBoolean("enableDriveHotUpdate", enabled).apply()
    }

    var showGpuPriorityDialog by mutableStateOf(false)
    internal var hasEditedGpuPrefsInSession = false

    var gpuPreferences by mutableStateOf(
        parseGpuPreferencesJson(prefs.getString("gpuPreferencesJsonV1", null), DEFAULT_GPU_OPTIONS)
    )
        private set

    var wakeGPUChoice by mutableStateOf(
        ensureSelectedGpuEnabled(
            prefs.getString("wakeGPUChoiceV3", "L4") ?: "L4",
            gpuPreferences,
            DEFAULT_GPU_OPTIONS
        )
    )
        private set

    fun updateWakeGPUChoice(gpu: String) {
        val norm = normalizeGpuChoiceId(gpu, availableGpuOptions).ifEmpty {
            ensureSelectedGpuEnabled(gpu, gpuPreferences, availableGpuOptions)
        }
        wakeGPUChoice = norm
        prefs.edit().putString("wakeGPUChoiceV3", norm).apply()
    }

    var isWakingColab by mutableStateOf(false)
    var isAutoFallbackWake by mutableStateOf(false)
    var autoWakeRound by mutableIntStateOf(0)
    var isDisconnecting by mutableStateOf(false)
    var showDisconnectConfirm by mutableStateOf(false)
    internal var activeWakeJob: Job? = null

    // Remote GPU & Telemetry State
    var isConnected by mutableStateOf(false)
    var gpuName by mutableStateOf(L("未连接 Colab 服务端", "Colab Server Disconnected"))
    var vramFreeGB by mutableDoubleStateOf(0.0)
    var vramTotalGB by mutableDoubleStateOf(0.0)
    var vramUsedGB by mutableDoubleStateOf(0.0)
    var ramTotalGB by mutableDoubleStateOf(0.0)
    var ramUsedGB by mutableDoubleStateOf(0.0)
    var ramFreeGB by mutableDoubleStateOf(0.0)
    var diskTotalGB by mutableDoubleStateOf(0.0)
    var diskUsedGB by mutableDoubleStateOf(0.0)
    var diskFreeGB by mutableDoubleStateOf(0.0)
    var driveTotalGB by mutableDoubleStateOf(0.0)
    var driveUsedGB by mutableDoubleStateOf(0.0)
    var driveFreeGB by mutableDoubleStateOf(0.0)
    val vramHistoryPct = mutableStateListOf<Float>()
    val ramHistoryPct = mutableStateListOf<Float>()
    val diskHistoryPct = mutableStateListOf<Float>()
    var combinedTelemetryChartMode by mutableStateOf(true)

    // Active Model & VRAM Residency
    var selectedModelId by mutableStateOf(
        prefs.getString("selectedModelIdV2", "comfyui_studio") ?: "comfyui_studio"
    )
        internal set
    var customModels by mutableStateOf<List<OpenModelSpec>>(emptyList())
    var clientManifest by mutableStateOf(ClientManifestData())
    var runtimeVersion by mutableStateOf("")
    var runtimeSource by mutableStateOf("")
    var isRefreshingManifest by mutableStateOf(false)
    var showAddCustomModelDialog by mutableStateOf(false)
    var customRepoInput by mutableStateOf("")
    var customIncludePatternInput by mutableStateOf("")
    var customDisplayNameInput by mutableStateOf("")
    var customModalityInput by mutableStateOf("auto")
    var isRegisteringCustomModel by mutableStateOf(false)
    var customModelErrorMessage by mutableStateOf("")
    var trendingHFModels by mutableStateOf<List<HFTrendingModelItem>>(emptyList())
    var trendingHFCategory by mutableStateOf("all")
    var isLoadingTrendingHF by mutableStateOf(false)
    var activeHFModelDetail by mutableStateOf<HFModelDetailInfo?>(null)
    var isLoadingHFModelDetail by mutableStateOf(false)
    var showHFModelDetailDialog by mutableStateOf(false)
    var loadedModelId by mutableStateOf<String?>(null)
    var loadedModelIds by mutableStateOf<List<String>>(emptyList())
    var loadedModelsDetail by mutableStateOf<List<LoadedModelSummary>>(emptyList())
    var modelLoaded by mutableStateOf(false)
    var isUnloadingModel by mutableStateOf(false)
    var currentModelName by mutableStateOf(L("未加载", "Not Loaded"))

    var uptimeSeconds by mutableIntStateOf(0)
    var cuBurnRatePerHour by mutableDoubleStateOf(0.0)
    var sessionCUUsed by mutableDoubleStateOf(0.0)
    var idleTimeoutMinutes by mutableIntStateOf(
        prefs.getInt("idleTimeoutMinutes", 30).let { if (it in listOf(0, 15, 30, 60)) it else 30 }
    )
        private set
    var idleRemainingSeconds by mutableIntStateOf(1800)
    var drivePersisted by mutableStateOf(false)
    val liveConsoleLines = mutableStateListOf(
        L("欢迎使用 EasyColab Android 多模态云端工作台", "Welcome to EasyColab Android Multimodal Cloud Studio"),
        L("纯 Kotlin 原生直连 Google Colab G4 (96GB)，支持一键免网页唤醒、生视频/生图自动存系统相册与闲置省额度保护。", "Pure-Kotlin native Colab G4 (96GB) client — 1-tap headless wake, auto-save to Gallery & idle CU protection.")
    )

    // Model Weights State
    var modelFiles by mutableStateOf(OPEN_MODEL_CATALOG[0].defaultFiles)
    var downloadedCount by mutableIntStateOf(0)
    var totalFileCount by mutableIntStateOf(OPEN_MODEL_CATALOG[0].defaultFiles.size)
    var allDownloaded by mutableStateOf(false)
    var totalDiskSizeGB by mutableDoubleStateOf(0.0)
    var isDownloadingWeights by mutableStateOf(false)
    var isLoadingModel by mutableStateOf(false)
    var modelTaskProgress by mutableFloatStateOf(0f)
    var selectedOffload by mutableStateOf("disk")

    // ComfyUI Cloud State
    var comfyWorkspaceProfile by mutableStateOf(
        normalizeComfyProfileId(prefs.getString("comfyWorkspaceProfileV1", "qwen21"))
    )
    var autoStartComfyOnWake by mutableStateOf(prefs.getBoolean("autoStartComfyOnWake", true))
        private set

    fun updateAutoStartComfyOnWake(enabled: Boolean) {
        autoStartComfyOnWake = enabled
        prefs.edit().putBoolean("autoStartComfyOnWake", enabled).apply()
    }

    var prewarmComfyModelsOnStart by mutableStateOf(prefs.getBoolean("prewarmComfyModelsOnStart", false))
        private set

    fun updatePrewarmComfyModelsOnStart(enabled: Boolean) {
        prewarmComfyModelsOnStart = enabled
        prefs.edit().putBoolean("prewarmComfyModelsOnStart", enabled).apply()
    }

    var isSwitchingComfyProfile by mutableStateOf(false)
    var switchingTargetProfile by mutableStateOf<String?>(null)
    var remoteIsSwitching by mutableStateOf(false)
    var remoteSwitchSeq by mutableIntStateOf(0)
    internal var remoteStatusSeq: Int = 0
    var remoteTargetProfile by mutableStateOf("")
    var isStoppingComfyUI by mutableStateOf(false)
    var pendingStartTargetProfile by mutableStateOf<String?>(null)
    internal var pendingStartRequestedAtMs: Long = 0L
    internal var pendingStartBaseSwitchSeq: Int = 0
    internal var pendingStartAwaitingServerAck: Boolean = false
    internal var localSwitchGeneration: Int = 0
    internal var localStartGeneration: Int = 0
    internal var localStopGeneration: Int = 0
    internal var remotePrewarmGroupsSynced: Boolean = false
    internal var lastRemotePrewarmGroups: List<String>? = null
    var comfyRunning by mutableStateOf(false)
    var comfyStarting by mutableStateOf(false)
    var comfySyncingDrive by mutableStateOf(false)
    var comfyDownloadingWeight by mutableStateOf(false)
    var comfyInstallingPackId by mutableStateOf("")
    var comfyPresetPacks by mutableStateOf(DEFAULT_COMFY_PRESET_PACKS)
    var comfyProgress by mutableFloatStateOf(0f)
    var comfyStatusMessage by mutableStateOf(L("尚未启动云端 ComfyUI 工作台", "Cloud ComfyUI Studio Not Started"))
    var comfyPublicURL by mutableStateOf("")
    var simpaiComfyURL by mutableStateOf("")
    var simpaiComfyReady by mutableStateOf(false)
    var forgeNeoRunning by mutableStateOf(false)
    var forgeNeoStarting by mutableStateOf(false)
    var forgeNeoURL by mutableStateOf("")
    var forgeNeoStatus by mutableStateOf("")
    var isTogglingForgeNeo by mutableStateOf(false)
    var isSyncingSimpAIState by mutableStateOf(false)
    var comfyQueueRunning by mutableIntStateOf(0)
    var comfyQueuePending by mutableIntStateOf(0)
    var comfyPersistenceLabel by mutableStateOf(L("Google Drive 自动软链持久化", "Google Drive Auto-Symlink Persistence"))
    var comfyPersistRoot by mutableStateOf("/content/drive/MyDrive/${defaultComfyPersistDir(comfyWorkspaceProfile)}")
    var comfyLastSyncTs by mutableIntStateOf(0)
    var comfyCustomNodesCount by mutableIntStateOf(0)
    var comfyModelsCount by mutableIntStateOf(0)
    var comfyWorkflowsCount by mutableIntStateOf(0)
    var comfyActiveWorkflows by mutableStateOf<List<String>>(emptyList())
    var comfyAvailableProfiles by mutableStateOf<List<ComfyProfileItem>>(DEFAULT_COMFY_PROFILES)
    var comfyPrewarmState by mutableStateOf("idle")
    var comfyPrewarmMessage by mutableStateOf("")
    var isTriggeringComfyPrewarm by mutableStateOf(false)
    var isFreeingComfyVRAM by mutableStateOf(false)
    var allInOnePrewarmGroups by mutableStateOf(
        if (prefs.contains("allInOnePrewarmGroupsV1")) {
            parseAllInOnePrewarmGroupsCsv(prefs.getString("allInOnePrewarmGroupsV1", ""))
        } else {
            listOf("qwen21")
        }
    )
        internal set

    fun toggleAllInOnePrewarmGroup(groupId: String) {
        if (groupId !in ALLINONE_PREWARM_GROUP_ORDER) return
        val current = allInOnePrewarmGroups.toMutableSet()
        if (groupId in current) {
            current.remove(groupId)
        } else {
            current.add(groupId)
        }
        val ordered = normalizeAllInOnePrewarmGroups(current)
        allInOnePrewarmGroups = ordered
        prefs.edit().putString("allInOnePrewarmGroupsV1", ordered.joinToString(",")).apply()
    }
    var comfyIsBuildingCache by mutableStateOf(false)
    var comfyCacheBuildMessage by mutableStateOf("")
    var comfyRecentOutputs by mutableStateOf<List<ComfyOutputMediaItem>>(emptyList())
    var comfyUnloadOthersOnStart by mutableStateOf(false)
    var comfyWeightSourceInput by mutableStateOf("")
    var comfyWeightFilenameInput by mutableStateOf("")
    var comfyWeightSubfolder by mutableStateOf("diffusion_models")
    var comfyPullingOutputRelPath by mutableStateOf<String?>(null)

    // Embedded In-App Authenticated WebView Modal
    var embeddedWebUrl by mutableStateOf<String?>(null)
    var embeddedWebTitle by mutableStateOf("")
    var webViewSessionEpoch by mutableIntStateOf(0)

    val isWorkspaceSwitching: Boolean
        get() = isSwitchingComfyProfile || remoteIsSwitching

    fun closeAndClearEmbeddedWebView() {
        embeddedWebUrl = null
        webViewSessionEpoch += 1
        clearEmbeddedWebViewStorage(appContext)
    }

    internal fun clearEmbeddedWebViewAuthAndCache() {
        webViewSessionEpoch += 1
        clearEmbeddedWebViewStorage(appContext)
    }

    internal fun snapshotWorkspaceClientState(): WorkspaceClientState {
        return WorkspaceClientState(
            comfyWorkspaceProfile = comfyWorkspaceProfile,
            isSwitchingComfyProfile = isSwitchingComfyProfile,
            switchingTargetProfile = switchingTargetProfile,
            remoteIsSwitching = remoteIsSwitching,
            remoteSwitchSeq = remoteSwitchSeq,
            remoteStatusSeq = remoteStatusSeq,
            remoteTargetProfile = remoteTargetProfile,
            isStoppingComfyUI = isStoppingComfyUI,
            pendingStartTargetProfile = pendingStartTargetProfile,
            pendingStartRequestedAtMs = pendingStartRequestedAtMs,
            pendingStartBaseSwitchSeq = pendingStartBaseSwitchSeq,
            pendingStartAwaitingServerAck = pendingStartAwaitingServerAck,
            comfyRunning = comfyRunning,
            comfyStarting = comfyStarting,
            comfyPublicURL = comfyPublicURL,
            simpaiComfyURL = simpaiComfyURL,
            simpaiComfyReady = simpaiComfyReady,
            forgeNeoRunning = forgeNeoRunning,
            forgeNeoStarting = forgeNeoStarting,
            forgeNeoURL = forgeNeoURL,
            forgeNeoStatus = forgeNeoStatus,
            comfyProgress = comfyProgress,
            comfyStatusMessage = comfyStatusMessage,
            comfyPrewarmState = comfyPrewarmState,
            comfyPrewarmMessage = comfyPrewarmMessage,
            comfyQueueRunning = comfyQueueRunning,
            comfyQueuePending = comfyQueuePending,
            comfyPersistenceLabel = comfyPersistenceLabel,
            comfyPersistRoot = comfyPersistRoot,
            remoteComfyProfileSynced = remoteComfyProfileSynced,
            allInOnePrewarmGroups = allInOnePrewarmGroups,
            remotePrewarmGroupsSynced = remotePrewarmGroupsSynced,
            lastRemotePrewarmGroups = lastRemotePrewarmGroups
        )
    }

    internal fun applyWorkspaceClientState(
        state: WorkspaceClientState,
        persistProfile: Boolean = false,
        persistPrewarmGroups: Boolean = false
    ) {
        comfyWorkspaceProfile = state.comfyWorkspaceProfile
        if (persistProfile) {
            prefs.edit().putString("comfyWorkspaceProfileV1", state.comfyWorkspaceProfile).apply()
        }
        isSwitchingComfyProfile = state.isSwitchingComfyProfile
        switchingTargetProfile = state.switchingTargetProfile
        remoteIsSwitching = state.remoteIsSwitching
        remoteSwitchSeq = state.remoteSwitchSeq
        remoteStatusSeq = state.remoteStatusSeq
        remoteTargetProfile = state.remoteTargetProfile
        isStoppingComfyUI = state.isStoppingComfyUI
        pendingStartTargetProfile = state.pendingStartTargetProfile
        pendingStartRequestedAtMs = state.pendingStartRequestedAtMs
        pendingStartBaseSwitchSeq = state.pendingStartBaseSwitchSeq
        pendingStartAwaitingServerAck = state.pendingStartAwaitingServerAck
        comfyRunning = state.comfyRunning
        comfyStarting = state.comfyStarting
        comfyPublicURL = state.comfyPublicURL
        simpaiComfyURL = state.simpaiComfyURL
        simpaiComfyReady = state.simpaiComfyReady
        forgeNeoRunning = state.forgeNeoRunning
        forgeNeoStarting = state.forgeNeoStarting
        forgeNeoURL = state.forgeNeoURL
        forgeNeoStatus = state.forgeNeoStatus
        comfyProgress = state.comfyProgress
        comfyStatusMessage = stripEmoji(state.comfyStatusMessage)
        comfyPrewarmState = state.comfyPrewarmState
        comfyPrewarmMessage = stripEmoji(state.comfyPrewarmMessage)
        comfyQueueRunning = state.comfyQueueRunning
        comfyQueuePending = state.comfyQueuePending
        if (state.comfyPersistenceLabel.isNotEmpty()) {
            comfyPersistenceLabel = state.comfyPersistenceLabel
        }
        if (state.comfyPersistRoot.isNotEmpty()) {
            comfyPersistRoot = state.comfyPersistRoot
        }
        remoteComfyProfileSynced = state.remoteComfyProfileSynced
        allInOnePrewarmGroups = state.allInOnePrewarmGroups
        if (persistPrewarmGroups) {
            prefs.edit().putString("allInOnePrewarmGroupsV1", state.allInOnePrewarmGroups.joinToString(",")).apply()
        }
        remotePrewarmGroupsSynced = state.remotePrewarmGroupsSynced
        lastRemotePrewarmGroups = state.lastRemotePrewarmGroups
    }

    // Generation Parameters
    var taskModeId by mutableStateOf(
        if (selectedModelId == "comfyui_studio") "comfy_canvas" else "t2va"
    )
    var visualPrompt by mutableStateOf(PRESET_TEMPLATES[0].visual)
    var negativePrompt by mutableStateOf("")
    var soundscapePrompt by mutableStateOf(PRESET_TEMPLATES[0].soundscape)
    var musicPrompt by mutableStateOf(PRESET_TEMPLATES[0].music)
    var firstFrameBitmap by mutableStateOf<Bitmap?>(null)
    var lastFrameBitmap by mutableStateOf<Bitmap?>(null)
    var selectedVideoResolution by mutableStateOf(VIDEO_RESOLUTIONS[0])
    var selectedImageResolution by mutableStateOf(IMAGE_RESOLUTIONS[0])
    var numFrames by mutableFloatStateOf(124f)
    var inferenceSteps by mutableFloatStateOf(35f)
    var fps by mutableFloatStateOf(24f)
    var seed by mutableIntStateOf(42)
    var randomizeSeed by mutableStateOf(true)
    var batchCount by mutableIntStateOf(1)
    var denoisingStrength by mutableFloatStateOf(0.70f)

    // Qwen3.8 LLM/VLM & API Gateway
    var contextLengthK by mutableIntStateOf(prefs.getInt("qwenContextLengthK", 32).coerceIn(4, 256))
        private set

    fun updateContextLengthK(newVal: Int) {
        val clamped = newVal.coerceIn(4, 256)
        contextLengthK = clamped
        prefs.edit().putInt("qwenContextLengthK", clamped).apply()
    }

    var loadedContextLengthTokens by mutableIntStateOf(0)
    var enableThinking by mutableStateOf(true)
        private set

    fun updateEnableThinking(enabled: Boolean) {
        enableThinking = enabled
        if (enabled) {
            temperature = 1.0f
            topP = 0.95f
            presencePenalty = 0.0f
        } else {
            temperature = 0.7f
            topP = 0.80f
            presencePenalty = 1.5f
        }
    }

    var reasoningEffort by mutableStateOf("medium")
    var maxNewTokens by mutableFloatStateOf(8192f)
    var temperature by mutableFloatStateOf(1.0f)
    var topP by mutableFloatStateOf(0.95f)
    var presencePenalty by mutableFloatStateOf(0.0f)
    val chatHistory = mutableStateListOf<ChatTurnItem>()

    var apiKeyEnabled by mutableStateOf(prefs.getBoolean("apiKeyEnabled", true))
        private set

    fun updateApiKeyEnabled(enabled: Boolean) {
        apiKeyEnabled = enabled
        prefs.edit().putBoolean("apiKeyEnabled", enabled).apply()
        viewModelScope.launch { syncApiKeyToColab() }
    }

    var apiAccessKey by mutableStateOf(
        prefs.getString("apiAccessKey", null)?.takeIf { it.isNotBlank() } ?: run {
            val gen = "sk-colab-" + UUID.randomUUID().toString().replace("-", "").take(20).lowercase(Locale.US)
            prefs.edit().putString("apiAccessKey", gen).apply()
            gen
        }
    )
        private set

    fun updateApiAccessKey(newKey: String) {
        apiAccessKey = newKey
        prefs.edit().putString("apiAccessKey", newKey).apply()
    }

    var apiRequestCount by mutableIntStateOf(0)

    // Active Job & Media Preview
    var isGenerating by mutableStateOf(false)
    var progressValue by mutableFloatStateOf(0f)
    var currentJobElapsed by mutableDoubleStateOf(0.0)
    var lastCompletedElapsed by mutableStateOf<Double?>(null)
    var statusMessage by mutableStateOf(
        L(
            "就绪：可在「云算力」页绑定账号一键唤醒 L4/G4，或粘贴已有 gradio.live 地址连接。",
            "Ready: Bind Google account in Cloud tab for 1-tap L4/G4 wake, or paste an active gradio.live URL."
        )
    )
    var toastBanner by mutableStateOf<String?>(null)
    var persistentAlertBanner by mutableStateOf<String?>(null)

    var currentMediaFile by mutableStateOf<File?>(null)
    var currentPreviewBitmap by mutableStateOf<Bitmap?>(null)
    var localMediaItems by mutableStateOf<List<LocalMediaItem>>(emptyList())

    internal var pendingJobId: String?
        get() = prefs.getString("pendingAndroidJobId", null)
        set(value) {
            if (value.isNullOrEmpty()) prefs.edit().remove("pendingAndroidJobId").apply()
            else prefs.edit().putString("pendingAndroidJobId", value).apply()
        }

    internal var pendingAssistantIndex: Int? = null
    internal var activeGenerationToken: String = UUID.randomUUID().toString()
    internal var heartbeatJob: Job? = null
    internal var generationTimerJob: Job? = null
    internal var toastJob: Job? = null
    internal var generationStartedAtMs: Long = 0L
    internal var consecutiveStatusFailures: Int = 0
    internal var silentStatusCheckJob: Job? = null
    internal var silentStatusCheckBase: String = ""
    internal var lastTelemetrySampleMs: Long = 0L
    internal var remoteContextSynced = false
    internal var remoteIdleSynced = false
    internal var remoteApiKeySynced = false
    internal var remoteComfyProfileSynced = false
    internal var lastComfyProfileSyncAttemptMs = 0L
    internal var remoteManifestFetchedForUrl = ""
    internal var idleAutoReleaseInFlight = false
    internal var consecutiveIdleZeroTicks = 0

    val normalizedBaseURL: String
        get() = colabServerURL.trim().trimEnd('/')

    val availableGpuOptions: List<ManifestGpuOption>
        get() = clientManifest.gpuOptions.takeIf { it.isNotEmpty() } ?: DEFAULT_GPU_OPTIONS

    val orderedGpuPriorityRows: List<GpuPriorityRow>
        get() = buildGpuPriorityRows(gpuPreferences, availableGpuOptions)

    val enabledGpuOptions: List<ManifestGpuOption>
        get() = resolveEnabledGpuOptions(gpuPreferences, availableGpuOptions)

    val autoGpuQueueSummary: String
        get() = formatAutoGpuQueueSummary(gpuPreferences, availableGpuOptions)

    internal fun persistGpuPreferences(updated: List<GpuPreferenceItem>) {
        hasEditedGpuPrefsInSession = true
        val catalog = availableGpuOptions
        val normalized = normalizeGpuPreferences(updated, catalog)
        if (gpuPreferences != normalized) {
            gpuPreferences = normalized
        }
        prefs.edit().putString("gpuPreferencesJsonV1", serializeGpuPreferencesJson(normalized)).apply()
        val nextSelected = ensureSelectedGpuEnabled(wakeGPUChoice, normalized, catalog)
        if (wakeGPUChoice != nextSelected) {
            updateWakeGPUChoice(nextSelected)
        }
    }

    fun syncGpuPreferencesWithCatalog(reloadFromPrefs: Boolean = false) {
        val catalog = availableGpuOptions
        val base = if (reloadFromPrefs) {
            parseGpuPreferencesJson(prefs.getString("gpuPreferencesJsonV1", null), catalog)
        } else {
            normalizeGpuPreferences(gpuPreferences, catalog)
        }
        if (gpuPreferences != base) {
            gpuPreferences = base
        }
        val nextSelected = ensureSelectedGpuEnabled(wakeGPUChoice, base, catalog)
        if (wakeGPUChoice != nextSelected) {
            updateWakeGPUChoice(nextSelected)
        }
    }

    fun setGpuPreferenceEnabled(id: String, enabled: Boolean) {
        persistGpuPreferences(toggleGpuPreference(gpuPreferences, id, enabled, availableGpuOptions))
    }

    fun moveGpuPreference(id: String, direction: Int) {
        persistGpuPreferences(app.easycolab.studio.moveGpuPreference(gpuPreferences, id, direction, availableGpuOptions))
    }

    fun resetGpuPreferences() {
        val catalog = availableGpuOptions
        val defaults = defaultGpuPreferences(catalog)
        hasEditedGpuPrefsInSession = true
        gpuPreferences = defaults
        prefs.edit().putString("gpuPreferencesJsonV1", serializeGpuPreferencesJson(defaults)).apply()
        defaults.firstOrNull()?.id?.let { updateWakeGPUChoice(it) }
    }

    val availableComfyProfiles: List<ComfyProfileItem>
        get() {
            val baseList = DEFAULT_COMFY_PROFILES.associateBy { it.id }.toMutableMap()
            clientManifest.comfyProfiles.forEach { baseList[it.id] = it }
            comfyAvailableProfiles.forEach { baseList[it.id] = it }
            val preferredOrder = listOf("simpai", "allinone", "qwen21", "h3", "sdxl")
            val ordered = preferredOrder.mapNotNull { baseList.remove(it) } + baseList.values
            return ordered
        }

    val activeComfyProfileSpec: ComfyProfileItem
        get() {
            val norm = normalizeComfyProfileId(comfyWorkspaceProfile)
            return availableComfyProfiles.firstOrNull { it.id == norm } ?: DEFAULT_COMFY_PROFILES[0]
        }

    val isSimpAIProfileSelected: Boolean
        get() = normalizeComfyProfileId(comfyWorkspaceProfile) == "simpai"

    val allAvailableModels: List<OpenModelSpec>
        get() {
            val builtinIds = OPEN_MODEL_CATALOG.mapTo(mutableSetOf()) { it.id }
            val extras = clientManifest.modelCatalogExtras
                .filter { it.id !in builtinIds }
                .map { it.toOpenModelSpec() }
            return OPEN_MODEL_CATALOG + extras + customModels
        }

    val allPromptTemplates: List<PresetTemplate>
        get() {
            val builtinIds = PRESET_TEMPLATES.mapTo(mutableSetOf()) { it.id }
            val extras = clientManifest.promptTemplates
                .filter { it.id !in builtinIds }
                .map { it.toPresetTemplate() }
            return PRESET_TEMPLATES + extras
        }

    val manifestAnnouncements: List<ManifestAnnouncement>
        get() = clientManifest.announcements

    val effectiveRuntimeVersion: String
        get() = runtimeVersion.ifEmpty { clientManifest.runtimeVersion }

    val effectiveRuntimeSource: String
        get() = runtimeSource.ifEmpty { clientManifest.runtimeSource }

    fun refreshPortableChannelStatus() {
        hasDriveDirectChannel = bridge.hasRcloneDriveConf()
        hasHfMirrorChannel = bridge.hasHfMirrorConfig() || hfToken.isNotBlank() || comfyHFModelRepo.isNotBlank()
        hfMirrorRepoDisplay = comfyHFModelRepo.ifBlank { bridge.loadHfMirrorConfig().first }
    }

    fun adminRequestBuilder(url: String): Request.Builder {
        val base = normalizedBaseURL
        val trusted = listOfNotNull(
            base.takeIf { it.isNotEmpty() },
            comfyPublicURL.trim().trimEnd('/').takeIf { it.isNotEmpty() },
            simpaiComfyURL.trim().trimEnd('/').takeIf { it.isNotEmpty() },
            forgeNeoURL.trim().trimEnd('/').takeIf { it.isNotEmpty() }
        )
        if (!isTrustedTunnelUrl(url, trusted)) {
            throw ColabBridgeException(
                L(
                    "服务端地址无效或未使用 HTTPS 安全隧道",
                    "Invalid or non-HTTPS Colab server URL"
                )
            )
        }
        val pwd = ensureValidAdminPassword()
        return Request.Builder()
            .url(url)
            .header("Authorization", encodeBasicAuthHeader("easycolab", pwd))
    }

    internal fun handleAdminAuthFailure(code: Int, alsoUpdateComfy: Boolean = false) {
        val msg = L(
            "管理密码错误或鉴权未通过 (HTTP $code)，请核对「设置 / 云算力」中的管理密码。",
            "Invalid management password or unauthorized (HTTP $code). Check your Management Password."
        )
        statusMessage = msg
        if (alsoUpdateComfy) comfyStatusMessage = msg
    }

    val activeModelSpec: OpenModelSpec
        get() = allAvailableModels.firstOrNull { it.id == selectedModelId } ?: OPEN_MODEL_CATALOG[0]

    val activeModeItem: TaskModeItem
        get() = activeModelSpec.modes.firstOrNull { it.id == taskModeId } ?: activeModelSpec.modes[0]

    val isSelectedModelLoadedInVRAM: Boolean
        get() = loadedModelIds.contains(selectedModelId) || (modelLoaded && loadedModelId == selectedModelId)

    val contextLengthTokens: Int
        get() = contextLengthK.coerceIn(4, 256) * 1024

    val displayAccountLabel: String
        get() {
            if (!cliLoggedIn) return L("未绑定", "Unbound")
            val raw = accountEmail.trim()
            if (raw.isEmpty()) return L("已授权", "Authorized")
            if (maskServerURL && raw.contains("@")) {
                val prefix = raw.substringBefore("@").take(2)
                val domain = raw.substringAfter("@")
                return "$prefix•••@$domain"
            }
            return raw
        }

    val displayRemainingCU: Double
        get() = officialCUBalance ?: 0.0

    val displayBurnRate: Double
        get() {
            val rate = officialBurnRate
            if (rate != null && (rate > 0.0 || !isConnected)) return rate
            return cuBurnRatePerHour
        }

    val formattedUptime: String
        get() {
            val h = uptimeSeconds / 3600
            val m = (uptimeSeconds % 3600) / 60
            val s = uptimeSeconds % 60
            return String.format(Locale.US, "%02d:%02d:%02d", h, m, s)
        }

    val formattedIdleRemaining: String
        get() {
            if (idleTimeoutMinutes <= 0 || idleRemainingSeconds < 0) {
                return L("已关闭自动休眠", "Auto-sleep off")
            }
            val m = idleRemainingSeconds / 60
            val s = idleRemainingSeconds % 60
            return L(
                "${m}分${String.format(Locale.US, "%02d", s)}秒后释放",
                "Auto-stop in ${m}m ${String.format(Locale.US, "%02d", s)}s"
            )
        }

    fun maskedURLDisplay(rawURL: String): String {
        val trimmed = rawURL.trim()
        if (!maskServerURL || trimmed.isEmpty()) return trimmed
        return try {
            val uri = URI(trimmed)
            val scheme = uri.scheme ?: "https"
            val host = uri.host ?: return "https://••••••••"
            val parts = host.split(".")
            val suffix = if (parts.size >= 2) parts.takeLast(2).joinToString(".") else host
            "$scheme://••••••••.$suffix"
        } catch (_: Exception) {
            "https://••••••••"
        }
    }

    init {
        LanguageManager.init(appContext)
        loadPersistedCustomModels()
        refreshLocalMedia()
        refreshPortableChannelStatus()
        bridge.loadCachedClientManifest()?.let { cached ->
            applyClientManifestJson(cached)
        }
        startBackgroundTelemetryLoop()
        viewModelScope.launch {
            hasCustomOAuth = bridge.hasCustomOAuthConfig()
            refreshDriveClientManifest(silent = true)
            refreshOfficialColabAccountUsage()
            if (!pendingJobId.isNullOrEmpty() && normalizedBaseURL.isNotEmpty()) {
                resumePendingJobIfNeeded()
            }
        }
    }

    fun showToast(message: String) {
        toastBanner = message
        toastJob?.cancel()
        toastJob = viewModelScope.launch {
            delay(2800)
            if (toastBanner == message) {
                toastBanner = null
            }
        }
    }

    fun dismissPersistentAlertBanner() {
        persistentAlertBanner = null
    }

    internal fun notifyGpuAllocated(gpuId: String, endpoint: String, round: Int?) {
        val opt = availableGpuOptions.firstOrNull { it.id.equals(gpuId, ignoreCase = true) }
        val gpuLabel = opt?.let { L(it.labelZh, it.labelEn) } ?: gpuId
        val shortTag = endpoint.trim().takeLast(6)
        val tagSuffix = if (shortTag.isNotEmpty()) " (#$shortTag)" else ""
        val bannerText = if (round != null && round > 1) {
            L(
                "第 $round 轮已申请到 $gpuLabel$tagSuffix，已开始计费并正在启动服务",
                "Round $round: $gpuLabel$tagSuffix allocated — billing started"
            )
        } else {
            L(
                "已申请到云端显卡：$gpuLabel$tagSuffix，已开始计费并正在启动服务",
                "Cloud GPU allocated: $gpuLabel$tagSuffix — billing started"
            )
        }
        persistentAlertBanner = bannerText
        GpuNotificationHelper.showGpuAllocatedNotification(
            context = getApplication(),
            gpuLabel = gpuLabel,
            endpoint = endpoint,
            round = round
        )
    }

    val isTaskStreaming: Boolean
        get() = isAuthenticatingGoogle ||
            isSwitchingGoogleAccount ||
            isWakingColab ||
            isDisconnecting ||
            isDownloadingWeights ||
            isLoadingModel ||
            isUnloadingModel ||
            isGenerating ||
            isWorkspaceSwitching ||
            isStoppingComfyUI ||
            comfyStarting ||
            comfyPrewarmState == "warming" ||
            isTriggeringComfyPrewarm ||
            isFreeingComfyVRAM ||
            forgeNeoStarting ||
            isTogglingForgeNeo ||
            isSyncingSimpAIState ||
            comfyDownloadingWeight ||
            comfySyncingDrive ||
            comfyQueueRunning > 0

    internal fun appendConsoleLine(line: String) {
        val cleaned = stripEmoji(line)
        if (cleaned.isNotEmpty()) {
            liveConsoleLines.add(cleaned)
            if (liveConsoleLines.size > 160) {
                liveConsoleLines.removeRange(0, liveConsoleLines.size - 160)
            }
        }
    }

    fun clearConsoleLogs() {
        liveConsoleLines.clear()
        liveConsoleLines.add(L("运行日志已清空。", "Console logs cleared."))
    }

    internal fun loadElapsedMap(): MutableMap<String, Double> {
        val raw = prefs.getString("mediaElapsedJson", null) ?: return mutableMapOf()
        return try {
            val obj = JSONObject(raw)
            val map = mutableMapOf<String, Double>()
            val keys = obj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                map[k] = obj.optDouble(k, 0.0)
            }
            map
        } catch (_: Exception) {
            mutableMapOf()
        }
    }

    internal fun recordMediaElapsed(filename: String, elapsed: Double) {
        val map = loadElapsedMap()
        map[filename] = elapsed
        val obj = JSONObject()
        for ((k, v) in map) obj.put(k, v)
        prefs.edit().putString("mediaElapsedJson", obj.toString()).apply()
    }

    // MARK: - Browser Helper (Chrome Custom Tabs -> System Browser Fallback)

    fun openExternalOrCustomTab(context: Context, urlString: String) {
        val clean = urlString.trim()
        if (clean.isEmpty()) return
        val uri = try { Uri.parse(clean) } catch (_: Exception) { return }
        try {
            val customTab = CustomTabsIntent.Builder()
                .setShowTitle(true)
                .build()
            customTab.launchUrl(context, uri)
        } catch (_: Exception) {
            try {
                val viewIntent = Intent(Intent.ACTION_VIEW, uri).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(viewIntent)
            } catch (e: Exception) {
                showToast(L("无法打开浏览器: ${e.message}", "Cannot open browser: ${e.message}"))
            }
        }
    }

    fun copyToClipboard(context: Context, label: String, text: String, toastText: String? = null) {
        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
        cm?.setPrimaryClip(ClipData.newPlainText(label, text))
        toastText?.let { showToast(it) }
    }

    // MARK: - App Foreground Resume & Photo Picker Decoding

    fun onAppResumed(context: Context) {
        startBackgroundTelemetryLoop()
        if (showOAuthCodeDialog && oauthCodeText.isEmpty()) {
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            val clip = cm?.primaryClip?.getItemAt(0)?.coerceToText(context)?.toString()?.trim().orEmpty()
            if (clip.startsWith("4/") && clip.length > 20 && !clip.contains(" ")) {
                oauthCodeText = clip
            }
        }
        viewModelScope.launch {
            if (normalizedBaseURL.isNotEmpty()) {
                checkColabStatus(silent = true)
            }
            if (cliLoggedIn) {
                refreshOfficialColabAccountUsage()
            }
            resumePendingJobIfNeeded()
        }
    }

    internal suspend fun resumePendingJobIfNeeded() {
        val jobId = pendingJobId?.takeIf { it.isNotEmpty() } ?: return
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
        if (isGenerating) return
        val tok = UUID.randomUUID().toString()
        activeGenerationToken = tok
        isGenerating = true
        startLiveGenerationTimer()
        pollColabJob(base, jobId, pendingAssistantIndex, tok)
    }

    fun pickKeyframeFromUri(context: Context, uri: Uri?, isFirstFrame: Boolean) {
        if (uri == null) return
        viewModelScope.launch {
            val bmp = withContext(Dispatchers.IO) { decodeSampledBitmap(context, uri, maxEdge = 1920) }
            if (bmp != null) {
                if (isFirstFrame) firstFrameBitmap = bmp else lastFrameBitmap = bmp
            } else {
                showToast(L("读取所选图片失败", "Failed to decode selected photo"))
            }
        }
    }

    internal fun decodeSampledBitmap(context: Context, uri: Uri, maxEdge: Int): Bitmap? {
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                val src = ImageDecoder.createSource(context.contentResolver, uri)
                ImageDecoder.decodeBitmap(src) { decoder, info, _ ->
                    decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                    decoder.isMutableRequired = false
                    val w = info.size.width
                    val h = info.size.height
                    val longest = maxOf(w, h)
                    if (longest > maxEdge) {
                        val scale = maxEdge.toFloat() / longest.toFloat()
                        decoder.setTargetSize(
                            (w * scale).toInt().coerceAtLeast(1),
                            (h * scale).toInt().coerceAtLeast(1)
                        )
                    }
                }
            } else {
                context.contentResolver.openInputStream(uri)?.use { stream ->
                    BitmapFactory.decodeStream(stream)
                }
            }
        } catch (_: Exception) {
            null
        }
    }

    // MARK: - Native Google OAuth2 PKCE (Chrome Custom Tabs + Reverse Client Scheme)

    suspend fun refreshOfficialColabAccountUsage() {
        val res = bridge.fetchAuthStatus()
        cliLoggedIn = res.loggedIn
        if (res.email.isNotEmpty()) {
            accountEmail = res.email
        } else if (!res.loggedIn) {
            accountEmail = ""
        }
        savedGoogleAccounts = res.savedAccounts
        res.paidBalance?.let { officialCUBalance = it }
        res.burnRateHourly?.let { officialBurnRate = it }
        activeVMCount = res.activeAssignments
        activeCloudAssignments = if (res.loggedIn) res.assignments else emptyList()
        if (res.activeAssignments == 0 && !isConnected && (loadedModelsDetail.isNotEmpty() || vramTotalGB > 0.0)) {
            resetStaleRemoteRuntimeState(
                L("云端实例当前未运行，已清理旧显存记录。", "No active cloud runtime detected; cleared stale VRAM state.")
            )
        }
    }

    fun refreshAccountAndRemoteStatus() {
        viewModelScope.launch {
            refreshOfficialColabAccountUsage()
            if (normalizedBaseURL.isNotEmpty()) {
                checkColabStatus(silent = false)
            } else {
                showToast(L("已刷新账号额度与实例列表", "Account quota & instances refreshed"))
            }
        }
    }

    fun startGoogleOAuthLogin(context: Context) {
        if (isAuthenticatingGoogle) return
        viewModelScope.launch {
            showOAuthCodeDialog = false
            try {
                val sessionReq = bridge.generateAuthSession(preferCustomScheme = true)
                if (sessionReq.callbackScheme == null) {
                    // Custom Web OAuth JSON without Android reverse scheme -> open manual dialog + browser
                    oauthCodeText = ""
                    showOAuthCodeDialog = true
                    openExternalOrCustomTab(context, sessionReq.authUrl)
                } else {
                    statusMessage = L(
                        "请在弹出的 Google 页面登录并点击允许，授权后将自动返回 App...",
                        "Sign in on the Google page and tap Allow — you will return to the app automatically..."
                    )
                    openExternalOrCustomTab(context, sessionReq.authUrl)
                }
            } catch (e: Exception) {
                statusMessage = L("生成登录会话失败: ${e.message}", "Failed to start auth session: ${e.message}")
            }
        }
    }

    fun handleOAuthCallbackIntent(intent: Intent?): Boolean {
        val uri = intent?.data ?: return false
        val scheme = uri.scheme.orEmpty()
        if (!scheme.startsWith("com.googleusercontent.apps.")) return false
        val fullCallback = uri.toString()
        viewModelScope.launch {
            isAuthenticatingGoogle = true
            statusMessage = L("正在验证 Google 授权令牌...", "Verifying Google authorization token...")
            val res = bridge.exchangeAuthCode(fullCallback)
            isAuthenticatingGoogle = false
            if (res.savedAccounts.isNotEmpty()) {
                savedGoogleAccounts = res.savedAccounts
            }
            if (res.ok && res.loggedIn) {
                showOAuthCodeDialog = false
                oauthCodeText = ""
                refreshOfficialColabAccountUsage()
                val welcome = if (accountEmail.isEmpty()) {
                    L("Google 账号绑定成功！", "Google Account Bound!")
                } else {
                    L("已绑定: $accountEmail", "Signed in: $accountEmail")
                }
                statusMessage = welcome
                showToast(welcome)
            } else {
                val err = res.error ?: "OAuth Error"
                statusMessage = L("授权未完成: $err", "Sign-in incomplete: $err")
                showToast(L("授权失败: $err", "Auth failed: $err"))
            }
        }
        return true
    }

    fun openManualOAuthDialog(context: Context?) {
        viewModelScope.launch {
            try {
                val req = bridge.generateAuthSession(preferCustomScheme = false)
                oauthCodeText = ""
                showOAuthCodeDialog = true
                if (context != null) {
                    openExternalOrCustomTab(context, req.authUrl)
                }
            } catch (e: Exception) {
                statusMessage = L("生成手动授权链接失败: ${e.message}", "Failed to create auth URL: ${e.message}")
            }
        }
    }

    fun copyManualOAuthLink(context: Context) {
        viewModelScope.launch {
            try {
                val req = bridge.generateAuthSession(preferCustomScheme = false)
                copyToClipboard(
                    context,
                    "Google OAuth URL",
                    req.authUrl,
                    L("已复制登录链接，可粘贴到任意浏览器打开", "Auth URL copied — open in any browser")
                )
            } catch (_: Exception) {
            }
        }
    }

    fun submitManualOAuthCode() {
        val code = oauthCodeText.trim()
        if (code.isEmpty()) return
        viewModelScope.launch {
            isAuthenticatingGoogle = true
            val res = bridge.exchangeAuthCode(code)
            isAuthenticatingGoogle = false
            if (res.savedAccounts.isNotEmpty()) {
                savedGoogleAccounts = res.savedAccounts
            }
            if (res.ok && res.loggedIn) {
                showOAuthCodeDialog = false
                oauthCodeText = ""
                refreshOfficialColabAccountUsage()
                val welcome = if (accountEmail.isEmpty()) {
                    L("Google 账号绑定成功！", "Google Account Bound!")
                } else {
                    L("已绑定: $accountEmail", "Signed in: $accountEmail")
                }
                statusMessage = welcome
                showToast(welcome)
            } else {
                statusMessage = L("授权码验证失败: ${res.error ?: "Invalid code"}", "Code verification failed: ${res.error ?: "Invalid code"}")
            }
        }
    }

    fun logoutGoogleAccount() {
        viewModelScope.launch {
            val remainingAccounts = bridge.logout()
            cliLoggedIn = false
            accountEmail = ""
            savedGoogleAccounts = remainingAccounts
            officialCUBalance = null
            officialBurnRate = null
            activeVMCount = 0
            activeCloudAssignments = emptyList()
            pendingJobId = null
            resetStaleRemoteRuntimeState(
                L("已退出当前 Google 账号绑定；可从「绑定」直接切换已记住账号。", "Signed out of Google account. Pick a saved account or sign in.")
            )
        }
    }

    fun switchSavedGoogleAccount(context: Context, email: String) {
        val target = email.trim()
        if (target.isEmpty() || isSwitchingGoogleAccount) return
        if (cliLoggedIn && accountEmail.equals(target, ignoreCase = true)) {
            viewModelScope.launch { refreshOfficialColabAccountUsage() }
            return
        }
        viewModelScope.launch {
            isSwitchingGoogleAccount = true
            pendingJobId = null
            resetStaleRemoteRuntimeState(
                L(
                    "正在切换至 Google 账号 ${formatSavedAccountLabel(target, null, maskServerURL)}...",
                    "Switching to ${formatSavedAccountLabel(target, null, maskServerURL)}..."
                )
            )
            try {
                val res = bridge.switchSavedAccount(target)
                savedGoogleAccounts = res.savedAccounts
                if (res.needsReauth) {
                    cliLoggedIn = false
                    accountEmail = ""
                    officialCUBalance = null
                    officialBurnRate = null
                    activeVMCount = 0
                    activeCloudAssignments = emptyList()
                    val msg = L(
                        "账号 ${formatSavedAccountLabel(target, null, maskServerURL)} 授权已过期，请重新登录。",
                        "Session expired for ${formatSavedAccountLabel(target, null, maskServerURL)}. Please sign in again."
                    )
                    statusMessage = msg
                    showToast(msg)
                    startGoogleOAuthLogin(context)
                } else if (res.ok && res.loggedIn) {
                    cliLoggedIn = true
                    accountEmail = res.email.ifEmpty { target }
                    officialCUBalance = res.paidBalance
                    officialBurnRate = res.burnRateHourly
                    activeVMCount = res.activeAssignments
                    activeCloudAssignments = res.assignments
                    val label = formatSavedAccountLabel(accountEmail, res.paidBalance, maskServerURL)
                    val msg = L("已切换至 $label", "Switched to $label")
                    statusMessage = msg
                    showToast(msg)
                } else {
                    val err = res.error ?: "Switch error"
                    val msg = L("切换账号失败: $err", "Account switch failed: $err")
                    statusMessage = msg
                    showToast(msg)
                    refreshOfficialColabAccountUsage()
                }
            } finally {
                isSwitchingGoogleAccount = false
            }
        }
    }

    fun removeSavedGoogleAccount(email: String) {
        val target = email.trim()
        if (target.isEmpty() || isSwitchingGoogleAccount) return
        viewModelScope.launch {
            isSwitchingGoogleAccount = true
            try {
                val wasActive = cliLoggedIn && accountEmail.equals(target, ignoreCase = true)
                val res = bridge.removeSavedAccount(target)
                savedGoogleAccounts = res.savedAccounts
                if (wasActive || !res.loggedIn) {
                    cliLoggedIn = false
                    accountEmail = ""
                    officialCUBalance = null
                    officialBurnRate = null
                    activeVMCount = 0
                    activeCloudAssignments = emptyList()
                    pendingJobId = null
                    resetStaleRemoteRuntimeState(
                        L("已忘记并退出账号 ${formatSavedAccountLabel(target, null, maskServerURL)}。", "Forgot and signed out of ${formatSavedAccountLabel(target, null, maskServerURL)}.")
                    )
                } else {
                    val msg = L("已忘记账号 ${formatSavedAccountLabel(target, null, maskServerURL)}", "Forgot ${formatSavedAccountLabel(target, null, maskServerURL)}")
                    statusMessage = msg
                    showToast(msg)
                }
            } finally {
                isSwitchingGoogleAccount = false
            }
        }
    }

    fun saveCustomOAuthConfig(rawJson: String) {
        viewModelScope.launch {
            try {
                val enabled = bridge.saveCustomOAuthJson(rawJson)
                hasCustomOAuth = enabled
                showToast(
                    if (enabled) L("已保存自定义 OAuth 客户端配置", "Saved custom OAuth client JSON")
                    else L("已恢复内置默认 OAuth 配置", "Restored built-in OAuth client")
                )
            } catch (e: Exception) {
                showToast(e.message ?: "Invalid JSON")
            }
        }
    }

    // MARK: - Headless Wake & Cloud Shutdown

    fun wakeColabAutoByPriority() {
        wakeColabHeadless(autoFallback = true)
    }

    fun cancelActiveWake() {
        activeWakeJob?.cancel()
        activeWakeJob = null
        isWakingColab = false
        isAutoFallbackWake = false
        autoWakeRound = 0
        val msg = L("已停止当前云端 GPU 唤醒尝试。", "Stopped cloud GPU wake attempt.")
        statusMessage = msg
        appendConsoleLine(msg)
    }

    fun wakeColabHeadless(autoFallback: Boolean = false) {
        if (!cliLoggedIn) {
            statusMessage = L("请先点击「一键绑定 Google 账号」完成授权。", "Please sign in with Google first.")
            return
        }
        if (isWakingColab) return

        activeWakeJob = viewModelScope.launch {
            val (appPyBytes, runtimeAuthBytes) = try {
                withContext(Dispatchers.IO) {
                    val appBytes = appContext.assets.open("app.py").use { it.readBytes() }
                    val authBytes = appContext.assets.open("runtime_auth.py").use { it.readBytes() }
                    appBytes to authBytes
                }
            } catch (e: Exception) {
                statusMessage = L("读取内置服务端资产失败: ${e.message}", "Missing bundled server assets in APK: ${e.message}")
                return@launch
            }

            val deployPassword = ensureValidAdminPassword()
            val autostartProf = if (autoStartComfyOnWake && activeModelSpec.modality == ModelModality.COMFY_UI) {
                normalizeComfyProfileId(comfyWorkspaceProfile)
            } else {
                ""
            }
            val wakePrewarmGroups = if (normalizeComfyProfileId(comfyWorkspaceProfile) == "allinone" && prewarmComfyModelsOnStart) {
                val ordered = normalizeAllInOnePrewarmGroups(allInOnePrewarmGroups)
                if (ordered.isEmpty()) "none" else ordered.joinToString(",")
            } else {
                ""
            }

            val candidateQueue = if (autoFallback) {
                buildAutoWakeCandidateQueue(gpuPreferences, availableGpuOptions)
            } else {
                listOf(wakeGPUChoice)
            }

            isWakingColab = true
            isAutoFallbackWake = autoFallback
            autoWakeRound = if (autoFallback) 1 else 0
            idleAutoReleaseInFlight = false
            consecutiveIdleZeroTicks = 0
            try {
                var succeeded = false
                var lastErr: Exception? = null
                if (!autoFallback) {
                    val gpuTarget = candidateQueue.first()
                    statusMessage = L("正在云端免网页申请 $gpuTarget GPU 并部署多模态服务端...", "Allocating $gpuTarget GPU & deploying server headlessly...")
                    appendConsoleLine(L("=== 启动原生免网页唤醒 ($gpuTarget) ===", "=== Starting Native Headless Wake ($gpuTarget) ==="))
                    try {
                        val tunnelUrl = bridge.wakeAndDeploy(
                            gpuType = gpuTarget,
                            appPyBytes = appPyBytes,
                            runtimeAuthBytes = runtimeAuthBytes,
                            adminPassword = deployPassword,
                            idleTimeoutMinutes = idleTimeoutMinutes,
                            autostartComfyProfile = autostartProf,
                            prewarmModel = prewarmComfyModelsOnStart,
                            prewarmGroups = wakePrewarmGroups,
                            enableDriveHotUpdate = enableDriveHotUpdate,
                            hfToken = hfToken,
                            hfRepo = comfyHFModelRepo,
                            maxAssignAttempts = 3,
                            onGpuAssigned = { assignedGpu, ep ->
                                viewModelScope.launch { notifyGpuAllocated(assignedGpu, ep, null) }
                            }
                        ) { logLine ->
                            viewModelScope.launch {
                                val localized = localizeServerText(stripEmoji(logLine))
                                appendConsoleLine(localized)
                                statusMessage = localized
                            }
                        }
                        if (wakeGPUChoice != gpuTarget) {
                            updateWakeGPUChoice(gpuTarget)
                        }
                        updateColabServerURL(tunnelUrl)
                        showToast(L("云端 $gpuTarget 已唤醒并自动连接！", "Cloud $gpuTarget Ready & Connected!"))
                        checkColabStatus(silent = false)
                        fetchRemoteClientManifest()
                        refreshOfficialColabAccountUsage()
                        if (autostartProf.isNotEmpty() && normalizedBaseURL == tunnelUrl.trim().trimEnd('/')) {
                            viewModelScope.launch {
                                awaitAutostartReadinessAfterWake(
                                    base = normalizedBaseURL,
                                    requestedProfile = autostartProf,
                                    allowFallbackStart = true
                                )
                            }
                        }
                        succeeded = true
                    } catch (e: kotlinx.coroutines.CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        lastErr = e
                    }
                } else {
                    val activeQueue = candidateQueue.toMutableList()
                    val perm400Errors = mutableListOf<String>()
                    val queueDesc = activeQueue.joinToString(" -> ")
                    appendConsoleLine(
                        L(
                            "启动持续按序自动申请：$queueDesc（防风控节奏：每轮约 35±5 秒自动重试，遇限流阶梯降速，点「停止」可随时取消）",
                            "Starting continuous priority auto-request: $queueDesc (anti-rate-limit pacing: ~35±5s/round with backoff)"
                        )
                    )
                    var consecutiveRateLimitRounds = 0
                    var consecutiveAll412Rounds = 0
                    val rateLimitBackoffMs = longArrayOf(60_000L, 120_000L, 300_000L)
                    var round = 1
                    while (activeQueue.isNotEmpty()) {
                        autoWakeRound = round
                        if (round > 1) {
                            val roundOrderDesc = activeQueue.joinToString(" -> ")
                            appendConsoleLine(
                                L(
                                    "开始第 $round 轮按序自动申请：$roundOrderDesc",
                                    "Starting priority auto-request Round $round: $roundOrderDesc"
                                )
                            )
                        }
                        val roundQueue = activeQueue.toList()
                        val roundFailures = mutableListOf<String>()
                        var hitRateLimit = false
                        var authBlocked = false
                        var round412Count = 0

                        for ((idx, gpuTarget) in roundQueue.withIndex()) {
                            statusMessage = if (round == 1 && idx == 0) {
                                L(
                                    "正在按优先级持续申请显卡 ($gpuTarget)...",
                                    "Continuously requesting GPU ($gpuTarget)..."
                                )
                            } else {
                                L(
                                    "第 $round 轮按序申请中 · 当前尝试 $gpuTarget...",
                                    "Round $round auto-trying · $gpuTarget..."
                                )
                            }
                            appendConsoleLine(L("=== 第 $round 轮原生免网页唤醒 ($gpuTarget) ===", "=== Round $round Native Headless Wake ($gpuTarget) ==="))
                            try {
                                val tunnelUrl = bridge.wakeAndDeploy(
                                    gpuType = gpuTarget,
                                    appPyBytes = appPyBytes,
                                    runtimeAuthBytes = runtimeAuthBytes,
                                    adminPassword = deployPassword,
                                    idleTimeoutMinutes = idleTimeoutMinutes,
                                    autostartComfyProfile = autostartProf,
                                    prewarmModel = prewarmComfyModelsOnStart,
                                    prewarmGroups = wakePrewarmGroups,
                                    enableDriveHotUpdate = enableDriveHotUpdate,
                                    hfToken = hfToken,
                                    hfRepo = comfyHFModelRepo,
                                    maxAssignAttempts = 1,
                                    onGpuAssigned = { assignedGpu, ep ->
                                        viewModelScope.launch { notifyGpuAllocated(assignedGpu, ep, round) }
                                    }
                                ) { logLine ->
                                    viewModelScope.launch {
                                        val localized = localizeServerText(stripEmoji(logLine))
                                        appendConsoleLine(localized)
                                        statusMessage = localized
                                    }
                                }
                                if (wakeGPUChoice != gpuTarget) {
                                    updateWakeGPUChoice(gpuTarget)
                                }
                                updateColabServerURL(tunnelUrl)
                                showToast(L("第 $round 轮已唤醒云端 $gpuTarget 并自动连接！", "Round $round: Cloud $gpuTarget Ready & Connected!"))
                                checkColabStatus(silent = false)
                                fetchRemoteClientManifest()
                                refreshOfficialColabAccountUsage()
                                if (autostartProf.isNotEmpty() && normalizedBaseURL == tunnelUrl.trim().trimEnd('/')) {
                                    viewModelScope.launch {
                                        awaitAutostartReadinessAfterWake(
                                            base = normalizedBaseURL,
                                            requestedProfile = autostartProf,
                                            allowFallbackStart = true
                                        )
                                    }
                                }
                                succeeded = true
                                break
                            } catch (e: kotlinx.coroutines.CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                lastErr = e
                                val errMsg = e.message.orEmpty()
                                val errLower = errMsg.lowercase(Locale.US)
                                val code = (e as? ColabBridgeException)?.httpCode ?: 0
                                val isAuthErr = code in setOf(401, 403) ||
                                    errLower.contains("invalid_grant") ||
                                    errLower.contains("unauthorized") ||
                                    errLower.contains("token expired") ||
                                    errLower.contains("尚未绑定") ||
                                    errLower.contains("登录凭证已过期") ||
                                    errLower.contains("not bound") ||
                                    errLower.contains("session expired")
                                if (isAuthErr) {
                                    authBlocked = true
                                    lastErr = ColabBridgeException(
                                        L("Google 账号授权已失效，已停止持续申请：$errMsg", "Google account authorization expired; stopped auto-requesting: $errMsg"),
                                        code
                                    )
                                    break
                                }
                                if (code == 429 || errMsg.contains("429")) {
                                    hitRateLimit = true
                                }
                                if (code == 412 || errMsg.contains("HTTP 412") || errMsg.contains("412")) {
                                    round412Count += 1
                                }
                                if (code == 400 || errMsg.contains("HTTP 400")) {
                                    activeQueue.remove(gpuTarget)
                                    perm400Errors.add("$gpuTarget: HTTP 400")
                                } else {
                                    roundFailures.add("$gpuTarget: ${errMsg.ifBlank { "HTTP $code" }}")
                                }
                                if (idx + 1 < roundQueue.size) {
                                    val nextGpu = roundQueue[idx + 1]
                                    appendConsoleLine(
                                        L(
                                            "$gpuTarget 暂不可用 (${errMsg})，顺延下一张：$nextGpu...",
                                            "$gpuTarget unavailable (${errMsg}); trying next GPU: $nextGpu..."
                                        )
                                    )
                                    delay(2_000L + kotlin.random.Random.nextLong(0L, 1_001L))
                                }
                            }
                        }

                        if (succeeded || authBlocked) {
                            break
                        }
                        if (activeQueue.isEmpty()) {
                            lastErr = ColabBridgeException(
                                L(
                                    "所有启用显卡均返回 HTTP 400（当前账号订阅暂不支持或计算单元不足），已停止持续申请：${perm400Errors.joinToString("；")}",
                                    "All enabled GPUs returned HTTP 400 (unsupported tier or insufficient CU balance); stopped auto-requesting: ${perm400Errors.joinToString("; ")}"
                                ),
                                400
                            )
                            break
                        }

                        if (round412Count == roundQueue.size && (activeVMCount > 0 || activeCloudAssignments.isNotEmpty())) {
                            consecutiveAll412Rounds += 1
                            if (consecutiveAll412Rounds >= 2) {
                                lastErr = ColabBridgeException(
                                    L(
                                        "连续 2 轮全部启用显卡均触发并发配额上限 (HTTP 412)，当前账号已有运行中实例，已自动停止持续申请；请先释放一张已有实例后再试。",
                                        "All enabled GPUs hit concurrent quota limit (HTTP 412) for 2 consecutive rounds while VMs are active; stopped auto-requesting."
                                    ),
                                    412
                                )
                                break
                            }
                        } else {
                            consecutiveAll412Rounds = 0
                        }

                        if (hitRateLimit) {
                            consecutiveRateLimitRounds += 1
                        } else {
                            consecutiveRateLimitRounds = (consecutiveRateLimitRounds - 1).coerceAtLeast(0)
                        }
                        val baseCooldownMs = if (hitRateLimit) {
                            rateLimitBackoffMs[minOf(consecutiveRateLimitRounds - 1, rateLimitBackoffMs.lastIndex)]
                        } else {
                            35_000L
                        }
                        val jitterMs = kotlin.random.Random.nextLong(-5_000L, 5_001L)
                        val cooldownMs = (baseCooldownMs + jitterMs).coerceAtLeast(10_000L)
                        val backoffNoteZh = if (hitRateLimit) "（触发 429 限流，已阶梯降速）" else ""
                        val backoffNoteEn = if (hitRateLimit) " (429 backoff)" else ""
                        val waitMsg = L(
                            "第 $round 轮暂未分到显卡；${cooldownMs / 1000} 秒后开始第 ${round + 1} 轮$backoffNoteZh（点「停止」可随时取消）...",
                            "Round $round did not allocate a GPU; starting Round ${round + 1} in ${cooldownMs / 1000}s$backoffNoteEn (click Stop anytime)..."
                        )
                        statusMessage = waitMsg
                        appendConsoleLine(waitMsg)
                        delay(cooldownMs)
                        round += 1
                    }
                }
                if (!succeeded && lastErr != null) {
                    val msg = lastErr.message ?: "Wake error"
                    appendConsoleLine(L("唤醒失败: $msg", "Wake failed: $msg"))
                    statusMessage = L("唤醒失败: $msg", "Wake failed: $msg")
                    refreshOfficialColabAccountUsage()
                }
            } finally {
                isWakingColab = false
                isAutoFallbackWake = false
                autoWakeRound = 0
                activeWakeJob = null
            }
        }
    }

    fun reloadOrAttachCloudAssignment(item: CloudAssignmentItem) {
        val cleanEp = item.endpoint.trim()
        if (cleanEp.isEmpty() || isWakingColab || isDisconnecting || cleanEp in releasingAssignmentEndpoints) return
        val gpuTarget = item.accelerator.trim().ifEmpty { wakeGPUChoice }
        val isHotReload = item.isCurrent && isConnected

        activeWakeJob = viewModelScope.launch {
            val deployPassword = ensureValidAdminPassword()
            val (appPyBytes, runtimeAuthBytes) = try {
                withContext(Dispatchers.IO) {
                    val appBytes = appContext.assets.open("app.py").use { it.readBytes() }
                    val authBytes = appContext.assets.open("runtime_auth.py").use { it.readBytes() }
                    appBytes to authBytes
                }
            } catch (e: Exception) {
                statusMessage = L("读取内置服务端资产失败: ${e.message}", "Missing bundled server assets in APK: ${e.message}")
                return@launch
            }

            // Preserve/adopt existing VM's active workspace on attach/hot-reload instead of forcing local profile
            val autostartProf = ""
            val wakePrewarmGroups = ""

            isWakingColab = true
            isAutoFallbackWake = false
            autoWakeRound = 0
            idleAutoReleaseInFlight = false
            consecutiveIdleZeroTicks = 0
            val actionZh = if (isHotReload) "重载" else "接入"
            val actionEn = if (isHotReload) "reloading" else "attaching"
            statusMessage = L(
                "正在${actionZh}云端 ${item.displayName} (#${item.shortTag})...",
                "Hot-${actionEn} cloud ${item.displayName} (#${item.shortTag})..."
            )
            appendConsoleLine(
                L(
                    "=== ${actionZh}云端实例 (${item.displayName} #${item.shortTag}) ===",
                    "=== ${if (isHotReload) "Reloading" else "Attaching"} Cloud Runtime (${item.displayName} #${item.shortTag}) ==="
                )
            )
            try {
                val tunnelUrl = bridge.wakeAndDeploy(
                    gpuType = gpuTarget,
                    appPyBytes = appPyBytes,
                    runtimeAuthBytes = runtimeAuthBytes,
                    adminPassword = deployPassword,
                    idleTimeoutMinutes = idleTimeoutMinutes,
                    autostartComfyProfile = autostartProf,
                    prewarmModel = prewarmComfyModelsOnStart,
                    prewarmGroups = wakePrewarmGroups,
                    enableDriveHotUpdate = enableDriveHotUpdate,
                    hfToken = hfToken,
                    hfRepo = comfyHFModelRepo,
                    maxAssignAttempts = 1,
                    targetEndpoint = cleanEp,
                    onGpuAssigned = null
                ) { logLine ->
                    viewModelScope.launch {
                        val localized = localizeServerText(stripEmoji(logLine))
                        appendConsoleLine(localized)
                        statusMessage = localized
                    }
                }
                if (wakeGPUChoice != gpuTarget) {
                    updateWakeGPUChoice(gpuTarget)
                }
                updateColabServerURL(tunnelUrl)
                showToast(
                    if (isHotReload) L("云端实例服务端已热重载并重连！", "Cloud runtime server hot-reloaded & reconnected!")
                    else L("已接入云端 ${item.displayName} 并自动连接！", "Attached cloud ${item.displayName} & connected!")
                )
                checkColabStatus(silent = false)
                fetchRemoteClientManifest()
                refreshOfficialColabAccountUsage()
                if ((comfyStarting || remoteIsSwitching) && normalizedBaseURL == tunnelUrl.trim().trimEnd('/')) {
                    val adoptedProfile = if (remoteIsSwitching && remoteTargetProfile.isNotBlank()) {
                        normalizeComfyProfileId(remoteTargetProfile)
                    } else {
                        normalizeComfyProfileId(comfyWorkspaceProfile)
                    }
                    viewModelScope.launch {
                        awaitAutostartReadinessAfterWake(
                            base = normalizedBaseURL,
                            requestedProfile = adoptedProfile,
                            allowFallbackStart = false
                        )
                    }
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                val msg = e.message ?: "Attach/Reload error"
                appendConsoleLine(L("${actionZh}失败: $msg", "${if (isHotReload) "Reload" else "Attach"} failed: $msg"))
                statusMessage = L("${actionZh}失败: $msg", "${if (isHotReload) "Reload" else "Attach"} failed: $msg")
                refreshOfficialColabAccountUsage()
            } finally {
                isWakingColab = false
                isAutoFallbackWake = false
                autoWakeRound = 0
                activeWakeJob = null
            }
        }
    }

    fun releaseSingleAssignment(item: CloudAssignmentItem) {
        val ep = item.endpoint.trim()
        if (ep.isEmpty() || ep in releasingAssignmentEndpoints) return
        viewModelScope.launch {
            releasingAssignmentEndpoints = releasingAssignmentEndpoints + ep
            statusMessage = L(
                "正在同步云盘并仅释放 ${item.displayName} (#${item.shortTag})...",
                "Syncing Drive & releasing ${item.displayName} (#${item.shortTag})..."
            )
            try {
                val (res, releasedCurrent) = bridge.releaseAssignment(ep, adminPassword)
                res.paidBalance?.let { officialCUBalance = it }
                officialBurnRate = res.burnRateHourly
                activeVMCount = res.activeAssignments
                activeCloudAssignments = res.assignments
                if (releasedCurrent || res.activeAssignments == 0) {
                    pendingJobId = null
                    resetStaleRemoteRuntimeState(
                        L("已释放实例 ${item.displayName} (#${item.shortTag})。", "Released ${item.displayName} (#${item.shortTag}).")
                    )
                } else {
                    val msg = L("已释放实例 ${item.displayName} (#${item.shortTag})。", "Released ${item.displayName} (#${item.shortTag}).")
                    statusMessage = msg
                    showToast(msg)
                }
            } catch (e: Exception) {
                val err = L("释放单个实例失败: ${e.message}", "Failed to release instance: ${e.message}")
                statusMessage = err
                showToast(err)
            } finally {
                releasingAssignmentEndpoints = releasingAssignmentEndpoints - ep
            }
        }
    }

    fun disconnectRemoteColab() {
        if (isDisconnecting) return
        viewModelScope.launch {
            isDisconnecting = true
            try {
                statusMessage = L("正在释放全部云端 Colab 实例并归零计费...", "Terminating all cloud Colab VMs & stopping billing...")
                val base = normalizedBaseURL
                if (base.isNotEmpty()) {
                    withContext(Dispatchers.IO) {
                        try {
                            val req = adminRequestBuilder("$base/minimax_api/disconnect")
                                .post("{}".toRequestBody("application/json".toMediaType()))
                                .build()
                            apiClient.newCall(req).execute().close()
                        } catch (_: Exception) {
                        }
                    }
                }
                if (cliLoggedIn) {
                    val res = bridge.stopAll(adminPassword = adminPassword)
                    res.paidBalance?.let { officialCUBalance = it }
                    officialBurnRate = res.burnRateHourly ?: 0.0
                    activeVMCount = res.activeAssignments
                    activeCloudAssignments = res.assignments
                    statusMessage = res.message ?: L("已彻底释放全部云端实例，计费归零。", "All cloud instances terminated (0 CU/h).")
                    showToast(L("已释放实例 · 0.00 CU/h", "Instances Terminated · 0 CU/h"))
                } else {
                    activeCloudAssignments = emptyList()
                    statusMessage = L("已向服务端发送释放关机指令。", "Sent shutdown command to cloud runtime.")
                }
                pendingJobId = null
                resetStaleRemoteRuntimeState("")
            } finally {
                isDisconnecting = false
            }
        }
    }

    // MARK: - Telemetry & Model Management

    internal fun recordTelemetrySample() {
        val now = System.currentTimeMillis()
        if (now - lastTelemetrySampleMs < 850L) return
        lastTelemetrySampleMs = now
        val maxSamples = 40

        if (vramTotalGB > 0.0) {
            val pct = (vramUsedGB / vramTotalGB).toFloat().coerceIn(0f, 1f)
            if (vramHistoryPct.isEmpty()) repeat(12) { vramHistoryPct.add(pct) }
            else {
                vramHistoryPct.add(pct)
                if (vramHistoryPct.size > maxSamples) vramHistoryPct.removeAt(0)
            }
        }
        if (ramTotalGB > 0.0) {
            val pct = (ramUsedGB / ramTotalGB).toFloat().coerceIn(0f, 1f)
            if (ramHistoryPct.isEmpty()) repeat(12) { ramHistoryPct.add(pct) }
            else {
                ramHistoryPct.add(pct)
                if (ramHistoryPct.size > maxSamples) ramHistoryPct.removeAt(0)
            }
        }
        if (diskTotalGB > 0.0) {
            val pct = (diskUsedGB / diskTotalGB).toFloat().coerceIn(0f, 1f)
            if (diskHistoryPct.isEmpty()) repeat(12) { diskHistoryPct.add(pct) }
            else {
                diskHistoryPct.add(pct)
                if (diskHistoryPct.size > maxSamples) diskHistoryPct.removeAt(0)
            }
        }
    }

    internal fun applyLiveTelemetryObject(snap: JSONObject) {
        snap.optStringOrNull("gpu_name")?.takeIf { it.isNotEmpty() }?.let { gpuName = stripEmoji(it) }
        snap.optDoubleOrNull("vram_free_gb")?.let { vramFreeGB = it }
        snap.optDoubleOrNull("vram_total_gb")?.let { vramTotalGB = it }
        snap.optDoubleOrNull("vram_used_gb")?.let { vramUsedGB = it }
        snap.optDoubleOrNull("cu_burn_rate_per_hour")?.let { cuBurnRatePerHour = it }
        snap.optDoubleOrNull("ram_total_gb")?.takeIf { it > 0 }?.let { ramTotalGB = it }
        snap.optDoubleOrNull("ram_used_gb")?.let { ramUsedGB = it }
        snap.optDoubleOrNull("ram_free_gb")?.let { ramFreeGB = it }
        snap.optDoubleOrNull("disk_total_gb")?.takeIf { it > 0 }?.let { diskTotalGB = it }
        snap.optDoubleOrNull("disk_used_gb")?.let { diskUsedGB = it }
        snap.optDoubleOrNull("disk_free_gb")?.let { diskFreeGB = it }
        snap.optDoubleOrNull("drive_total_gb")?.takeIf { it > 0 }?.let { driveTotalGB = it }
        snap.optDoubleOrNull("drive_used_gb")?.let { driveUsedGB = it }
        snap.optDoubleOrNull("drive_free_gb")?.let { driveFreeGB = it }
        recordTelemetrySample()
    }

    internal fun resetStaleRemoteRuntimeState(reason: String) {
        stopLiveGenerationTimer()
        isConnected = false
        modelLoaded = false
        loadedModelId = null
        loadedModelIds = emptyList()
        loadedModelsDetail = emptyList()
        isGenerating = false
        isLoadingModel = false
        isDownloadingWeights = false
        isUnloadingModel = false
        localSwitchGeneration += 1
        localStopGeneration += 1
        applyWorkspaceClientState(
            createResetWorkspaceClientState(
                currentProfile = comfyWorkspaceProfile,
                defaultStatusMessage = L("尚未启动云端 ComfyUI 工作台", "Cloud ComfyUI Studio Not Started"),
                currentPrewarmGroups = allInOnePrewarmGroups
            )
        )
        comfySyncingDrive = false
        comfyDownloadingWeight = false
        comfyInstallingPackId = ""
        comfyIsBuildingCache = false
        comfyCacheBuildMessage = ""
        comfyActiveWorkflows = emptyList()
        comfyRecentOutputs = emptyList()
        comfyPullingOutputRelPath = null
        isTriggeringComfyPrewarm = false
        isFreeingComfyVRAM = false
        isTogglingForgeNeo = false
        isSyncingSimpAIState = false
        progressValue = 0f
        modelTaskProgress = 0f
        vramUsedGB = 0.0; vramFreeGB = 0.0; vramTotalGB = 0.0
        ramTotalGB = 0.0; ramUsedGB = 0.0; ramFreeGB = 0.0
        diskTotalGB = 0.0; diskUsedGB = 0.0; diskFreeGB = 0.0
        vramHistoryPct.clear(); ramHistoryPct.clear(); diskHistoryPct.clear()
        lastTelemetrySampleMs = 0L
        cuBurnRatePerHour = 0.0
        remoteContextSynced = false; remoteIdleSynced = false; remoteApiKeySynced = false
        remoteManifestFetchedForUrl = ""
        idleAutoReleaseInFlight = false
        consecutiveIdleZeroTicks = 0
        closeAndClearEmbeddedWebView()
        gpuName = L("未连接 Colab 服务端", "Colab Server Disconnected")
        if (reason.isNotEmpty()) statusMessage = stripEmoji(reason)
    }

    fun switchSelectedModel(spec: OpenModelSpec) {
        if (selectedModelId == spec.id) return
        selectedModelId = spec.id
        prefs.edit().putString("selectedModelIdV2", spec.id).apply()
        taskModeId = spec.modes[0].id
        inferenceSteps = spec.defaultSteps
        modelFiles = spec.defaultFiles
        downloadedCount = 0
        totalFileCount = spec.defaultFiles.size
        allDownloaded = false
        totalDiskSizeGB = 0.0
        modelLoaded = loadedModelIds.contains(spec.id) || (loadedModelId == spec.id)

        allPromptTemplates.firstOrNull { it.category == spec.modality }?.let { sample ->
            visualPrompt = sample.visual
            soundscapePrompt = sample.soundscape
            musicPrompt = sample.music
        }

        if (spec.modality != ModelModality.COMFY_UI && isConnected) {
            viewModelScope.launch { notifyRemoteSelectModel(spec.id) }
        }
    }

    internal suspend fun postJsonForStatusDetailed(
        url: String,
        bodyObj: JSONObject,
        timeoutSec: Long = 30L,
        alsoUpdateComfyOnAuthFail: Boolean = true
    ): ApiJsonResult = withContext(Dispatchers.IO) {
        try {
            val effectiveTimeout = timeoutSec.coerceAtLeast(1L)
            val client = if (effectiveTimeout == 90L) apiClient else apiClient.newBuilder()
                .readTimeout(effectiveTimeout, TimeUnit.SECONDS)
                .build()
            val req = adminRequestBuilder(url)
                .post(bodyObj.toString().toRequestBody("application/json".toMediaType()))
                .build()
            client.newCall(req).execute().use { resp ->
                val txt = resp.body?.string().orEmpty()
                if (resp.code == 401 || resp.code == 403) {
                    withContext(Dispatchers.Main) {
                        handleAdminAuthFailure(resp.code, alsoUpdateComfy = alsoUpdateComfyOnAuthFail)
                    }
                    return@withContext ApiJsonResult(
                        httpCode = resp.code,
                        rawBody = txt,
                        errorMessage = "HTTP ${resp.code}",
                        authFailed = true
                    )
                }
                val parsed = if (txt.isNotBlank()) {
                    try {
                        JSONObject(txt)
                    } catch (_: Exception) {
                        null
                    }
                } else {
                    null
                }
                if (!resp.isSuccessful) {
                    return@withContext ApiJsonResult(
                        httpCode = resp.code,
                        json = parsed,
                        rawBody = txt,
                        errorMessage = extractHttpErrorSummary(resp.code, txt)
                    )
                }
                if (parsed == null) {
                    return@withContext ApiJsonResult(
                        httpCode = resp.code,
                        rawBody = txt,
                        errorMessage = "HTTP ${resp.code}: Empty or invalid JSON response"
                    )
                }
                ApiJsonResult(
                    httpCode = resp.code,
                    json = parsed,
                    rawBody = txt
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: SocketTimeoutException) {
            ApiJsonResult(
                httpCode = 0,
                errorMessage = e.message?.takeIf { it.isNotBlank() } ?: "Request timed out",
                timedOut = true,
                networkError = true
            )
        } catch (e: InterruptedIOException) {
            ApiJsonResult(
                httpCode = 0,
                errorMessage = e.message?.takeIf { it.isNotBlank() } ?: "Request timed out",
                timedOut = true,
                networkError = true
            )
        } catch (e: Exception) {
            ApiJsonResult(
                httpCode = 0,
                errorMessage = e.message?.takeIf { it.isNotBlank() } ?: e.javaClass.simpleName,
                networkError = true
            )
        }
    }

    internal suspend fun postJsonForStatus(url: String, bodyObj: JSONObject, timeoutSec: Long = 30L): JSONObject? =
        withContext(Dispatchers.IO) {
            val effectiveTimeout = timeoutSec.coerceAtLeast(1L)
            val client = if (effectiveTimeout == 90L) apiClient else apiClient.newBuilder()
                .readTimeout(effectiveTimeout, TimeUnit.SECONDS)
                .build()
            val req = adminRequestBuilder(url)
                .post(bodyObj.toString().toRequestBody("application/json".toMediaType()))
                .build()
            client.newCall(req).execute().use { resp ->
                if (resp.code == 401 || resp.code == 403) {
                    withContext(Dispatchers.Main) { handleAdminAuthFailure(resp.code) }
                    return@withContext null
                }
                if (!resp.isSuccessful) return@withContext null
                val txt = resp.body?.string().orEmpty()
                if (txt.isEmpty()) null else JSONObject(txt)
            }
        }

    internal suspend fun notifyRemoteSelectModel(modelId: String) {
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
        try {
            val json = postJsonForStatus("$base/minimax_api/select_model", JSONObject().put("model_id", modelId))
            if (json != null) applyStatusJson(json)
        } catch (_: Exception) {
        }
    }

    internal fun applyStatusJson(json: JSONObject) {
        isConnected = true
        gpuName = stripEmoji(json.optStringOrNull("gpu_name") ?: "Colab GPU")
        vramFreeGB = json.optDoubleOrNull("vram_free_gb") ?: 0.0
        vramTotalGB = json.optDoubleOrNull("vram_total_gb") ?: 0.0
        vramUsedGB = json.optDoubleOrNull("vram_used_gb") ?: 0.0
        json.optDoubleOrNull("ram_total_gb")?.let { ramTotalGB = it }
        json.optDoubleOrNull("ram_used_gb")?.let { ramUsedGB = it }
        json.optDoubleOrNull("ram_free_gb")?.let { ramFreeGB = it }
        json.optDoubleOrNull("disk_total_gb")?.let { diskTotalGB = it }
        json.optDoubleOrNull("disk_used_gb")?.let { diskUsedGB = it }
        json.optDoubleOrNull("disk_free_gb")?.let { diskFreeGB = it }
        json.optDoubleOrNull("drive_total_gb")?.let { driveTotalGB = it }
        json.optDoubleOrNull("drive_used_gb")?.let { driveUsedGB = it }
        json.optDoubleOrNull("drive_free_gb")?.let { driveFreeGB = it }
        recordTelemetrySample()

        json.optJSONArray("custom_models")?.let { cmArr ->
            mergeRemoteCustomModels(cmArr)
        }

        loadedModelId = json.optStringOrNull("loaded_model_id")
        val idsArr = json.optJSONArray("loaded_model_ids")
        if (idsArr != null) {
            loadedModelIds = idsArr.toStringList()
        } else if (loadedModelId != null && json.optBoolean("model_loaded", false)) {
            loadedModelIds = listOf(loadedModelId!!)
        } else if (json.optBooleanOrNull("any_model_loaded") == false) {
            loadedModelIds = emptyList()
        }

        val detailsArr = json.optJSONArray("loaded_models_detail")
        if (detailsArr != null) {
            loadedModelsDetail = (0 until detailsArr.length()).mapNotNull { i ->
                val d = detailsArr.optJSONObject(i) ?: return@mapNotNull null
                LoadedModelSummary(
                    id = d.optString("id", ""),
                    name = stripEmoji(d.optString("name", "")),
                    mode = d.optStringOrNull("mode"),
                    vramGb = d.optDoubleOrNull("vram_gb"),
                    contextLength = d.optIntOrNull("context_length")
                )
            }
        } else if (json.optBooleanOrNull("any_model_loaded") == false) {
            loadedModelsDetail = emptyList()
        }

        modelLoaded = loadedModelIds.contains(selectedModelId) || json.optBoolean("model_loaded", false)
        currentModelName = json.optStringOrNull("current_model") ?: L("未加载", "Not Loaded")
        loadedContextLengthTokens = json.optInt("loaded_context_length", 0)

        if (!remoteContextSynced) {
            remoteContextSynced = true
            val rCtx = json.optIntOrNull("context_length")
            if (rCtx != null && rCtx != contextLengthTokens) {
                viewModelScope.launch { syncContextLengthToColab() }
            }
        }

        json.optJSONArray("files")?.takeIf { it.length() > 0 }?.let { fArr ->
            modelFiles = (0 until fArr.length()).mapNotNull { i ->
                val f = fArr.optJSONObject(i) ?: return@mapNotNull null
                ModelFileItem(
                    name = f.optString("name", ""),
                    desc = f.optStringOrNull("desc"),
                    exists = f.optBoolean("exists", false),
                    sizeGb = f.optDouble("size_gb", 0.0)
                )
            }
        }
        downloadedCount = json.optInt("downloaded_count", downloadedCount)
        totalFileCount = json.optInt("total_count", activeModelSpec.defaultFiles.size)
        allDownloaded = json.optBoolean("all_downloaded", downloadedCount == totalFileCount && totalFileCount > 0)
        json.optDoubleOrNull("total_size_gb")?.let { totalDiskSizeGB = it }
        drivePersisted = json.optBoolean("drive_persisted", false)
        isDownloadingWeights = json.optBoolean("is_downloading", false)
        isLoadingModel = json.optBoolean("is_loading_vram", false)
        json.optDoubleOrNull("task_progress")?.let { modelTaskProgress = it.toFloat() }

        uptimeSeconds = json.optInt("uptime_seconds", uptimeSeconds)
        json.optDoubleOrNull("cu_burn_rate_per_hour")?.let { cuBurnRatePerHour = it }
        json.optDoubleOrNull("session_cu_used")?.let { sessionCUUsed = it }
        idleRemainingSeconds = json.optInt("idle_remaining_seconds", idleRemainingSeconds)

        if (!remoteIdleSynced) {
            remoteIdleSynced = true
            val rIdle = json.optIntOrNull("idle_timeout_minutes")
            if (rIdle != null && rIdle != idleTimeoutMinutes) {
                viewModelScope.launch { updateIdleTimeoutConfig(idleTimeoutMinutes) }
            }
        }

        apiRequestCount = json.optInt("api_request_count", apiRequestCount)
        if (apiKeyEnabled && !json.optBoolean("api_key_enabled", false) && !remoteApiKeySynced) {
            remoteApiKeySynced = true
            viewModelScope.launch { syncApiKeyToColab() }
        }

        json.optJSONArray("console_lines")?.takeIf { it.length() > 0 }?.let { cArr ->
            val parsed = cArr.toStringList().map(::stripEmoji)
            liveConsoleLines.clear()
            liveConsoleLines.addAll(parsed)
        }

        json.optStringOrNull("runtime_version")?.takeIf { it.isNotEmpty() }?.let { runtimeVersion = it }
        json.optStringOrNull("runtime_source")?.takeIf { it.isNotEmpty() }?.let { runtimeSource = it }

        json.optJSONObject("comfyui")?.let { cf ->
            val snap = parseRemoteComfyStatusSnapshot(json)
            if (snap != null) {
                val transition = reconcileWorkspaceStatus(
                    current = snapshotWorkspaceClientState(),
                    snapshot = snap,
                    nowMs = System.currentTimeMillis()
                )
                if (!transition.ignoredStalePacket) {
                    applyWorkspaceClientState(
                        state = transition.state,
                        persistProfile = transition.profileChanged,
                        persistPrewarmGroups = transition.prewarmGroupsUpdated
                    )
                    if (transition.shouldClearEmbeddedWebView) {
                        closeAndClearEmbeddedWebView()
                    }
                    comfySyncingDrive = cf.optBoolean("is_syncing_drive", false)
                    comfyDownloadingWeight = cf.optBoolean("is_downloading_weight", false)
                    comfyInstallingPackId = cf.optString("installing_pack_id", "")
                    comfyIsBuildingCache = cf.optBoolean("is_building_cache", comfyIsBuildingCache)
                    cf.optStringOrNull("cache_build_error")?.takeIf { it.isNotEmpty() }?.let { comfyCacheBuildMessage = it }
                    cf.optStringOrNull("runtime_version")?.takeIf { it.isNotEmpty() }?.let { runtimeVersion = it }
                    cf.optStringOrNull("runtime_source")?.takeIf { it.isNotEmpty() }?.let { runtimeSource = it }

                    cf.optJSONArray("available_profiles")?.takeIf { it.length() > 0 }?.let { profArr ->
                        val parsed = parseClientManifestJson(JSONObject().put("comfy_profiles", profArr).toString()).comfyProfiles
                        if (parsed.isNotEmpty()) comfyAvailableProfiles = parsed
                    }

                    if (!isWorkspaceSwitching) {
                        comfyCustomNodesCount = cf.optInt("custom_nodes_count", 0)
                        comfyModelsCount = cf.optInt("models_count", 0)
                        comfyWorkflowsCount = cf.optInt("workflows_count", 0)
                        cf.optIntOrNull("last_sync_ts")?.let { comfyLastSyncTs = it }
                        cf.optJSONArray("active_workflows")?.let { wfArr ->
                            comfyActiveWorkflows = wfArr.toStringList().filter { it.isNotBlank() }
                        }
                        cf.optJSONArray("recent_outputs")?.let { outArr ->
                            comfyRecentOutputs = (0 until outArr.length()).mapNotNull { i ->
                                val o = outArr.optJSONObject(i) ?: return@mapNotNull null
                                ComfyOutputMediaItem(
                                    relPath = o.optString("rel_path", ""),
                                    filename = o.optString("filename", ""),
                                    mediaType = o.optStringOrNull("media_type"),
                                    sizeMb = o.optDoubleOrNull("size_mb")
                                )
                            }
                        }
                        cf.optJSONArray("preset_packs")?.takeIf { it.length() > 0 }?.let { pArr ->
                            comfyPresetPacks = (0 until pArr.length()).mapNotNull { i ->
                                val p = pArr.optJSONObject(i) ?: return@mapNotNull null
                                ComfyPresetPackItem(
                                    id = p.optString("id", ""),
                                    title = p.optString("title", ""),
                                    badge = p.optString("badge", ""),
                                    scenario = p.optString("scenario", ""),
                                    approxSizeGb = p.optDouble("approx_size_gb", 0.0),
                                    installedModels = p.optInt("installed_models", 0),
                                    totalModels = p.optInt("total_models", 0),
                                    ready = p.optBoolean("ready", false)
                                )
                            }
                        }
                    }
                }
            }
        }

        val remoteIdleReleased = json.optBoolean("idle_auto_released", false)
        val isRemoteBusy = isDownloadingWeights ||
            isLoadingModel ||
            isGenerating ||
            comfyStarting ||
            comfyDownloadingWeight ||
            comfyQueueRunning > 0 ||
            comfyQueuePending > 0
        if (idleTimeoutMinutes > 0 && idleRemainingSeconds == 0 && !isRemoteBusy) {
            consecutiveIdleZeroTicks += 1
        } else {
            consecutiveIdleZeroTicks = 0
        }
        val shouldAutoRelease = remoteIdleReleased ||
            (idleTimeoutMinutes > 0 && idleRemainingSeconds == 0 && !isRemoteBusy && consecutiveIdleZeroTicks >= 2)
        if (shouldAutoRelease && !idleAutoReleaseInFlight && !isDisconnecting && !isWakingColab) {
            triggerIdleAutoReleaseFromClient()
        }
    }

    internal fun triggerIdleAutoReleaseFromClient() {
        if (idleAutoReleaseInFlight) return
        idleAutoReleaseInFlight = true
        val timeoutMins = idleTimeoutMinutes
        viewModelScope.launch {
            try {
                if (cliLoggedIn) {
                    val activeEp = bridge.currentSessionEndpoint()
                        ?: activeCloudAssignments.firstOrNull { it.isCurrent }?.endpoint?.takeIf { it.isNotBlank() }
                        ?: activeCloudAssignments.firstOrNull()?.endpoint?.takeIf { it.isNotBlank() }
                    if (!activeEp.isNullOrBlank()) {
                        val (res, releasedCurrent) = bridge.releaseAssignment(activeEp, adminPassword)
                        res.paidBalance?.let { officialCUBalance = it }
                        officialBurnRate = res.burnRateHourly
                        activeVMCount = res.activeAssignments
                        activeCloudAssignments = res.assignments
                        if (releasedCurrent || res.activeAssignments == 0) {
                            pendingJobId = null
                            resetStaleRemoteRuntimeState("")
                        }
                    } else {
                        val res = bridge.stopAll(adminPassword = adminPassword)
                        res.paidBalance?.let { officialCUBalance = it }
                        officialBurnRate = res.burnRateHourly ?: 0.0
                        activeVMCount = res.activeAssignments
                        activeCloudAssignments = res.assignments
                        pendingJobId = null
                        resetStaleRemoteRuntimeState("")
                    }
                } else {
                    pendingJobId = null
                    resetStaleRemoteRuntimeState("")
                }
                val msg = L(
                    "已达闲置上限（${timeoutMins} 分钟），已自动释放云端实例以节省额度。",
                    "Idle timeout (${timeoutMins}m) reached; cloud instance auto-released to save CU."
                )
                statusMessage = msg
                appendConsoleLine("[Idle-Guard] $msg")
            } catch (_: Exception) {
            } finally {
                idleAutoReleaseInFlight = false
                consecutiveIdleZeroTicks = 0
            }
        }
    }

    suspend fun checkColabStatus(silent: Boolean = false) {
        val base = normalizedBaseURL
        if (silent) {
            val existing = silentStatusCheckJob
            if (existing?.isActive == true && silentStatusCheckBase == base) {
                existing.join()
                return
            }
            val job = viewModelScope.launch {
                performCheckColabStatus(silent = true)
            }
            silentStatusCheckJob = job
            silentStatusCheckBase = base
            try {
                job.join()
            } finally {
                if (silentStatusCheckJob === job) {
                    silentStatusCheckJob = null
                    silentStatusCheckBase = ""
                }
            }
            return
        }
        performCheckColabStatus(silent = false)
    }

    private suspend fun performCheckColabStatus(silent: Boolean) {
        val base = normalizedBaseURL
        if (base.isEmpty()) {
            if (!silent) {
                statusMessage = L("请先绑定账号一键唤醒，或填入 gradio.live 服务地址。", "Bind Google account to wake GPU, or enter a gradio.live URL.")
            }
            isConnected = false
            return
        }
        if (!silent) {
            statusMessage = L("正在连接并同步云端 GPU 状态...", "Connecting & syncing cloud GPU status...")
        }
        val failureLimit = resolveStatusFailureLimit(
            isGenerating || comfyStarting || isSwitchingComfyProfile || remoteIsSwitching || isDownloadingWeights || isLoadingModel
        )
        try {
            val (code, bodyStr) = withContext(Dispatchers.IO) {
                val req = adminRequestBuilder("$base/minimax_api/status?model_id=$selectedModelId")
                    .get()
                    .build()
                apiClient.newCall(req).execute().use { resp ->
                    resp.code to resp.body?.string().orEmpty()
                }
            }
            if (normalizedBaseURL != base) return
            if (code == 401 || code == 403) {
                consecutiveStatusFailures += 1
                if (!silent || consecutiveStatusFailures >= 3) {
                    consecutiveStatusFailures = 0
                    val authMsg = L(
                        "管理密码错误或鉴权未通过 (HTTP $code)，请核对「设置 / 云算力」中的管理密码。",
                        "Invalid management password or unauthorized (HTTP $code). Check your Management Password."
                    )
                    resetStaleRemoteRuntimeState(authMsg)
                }
                return
            }
            if (code != 200) {
                consecutiveStatusFailures += 1
                if (!silent || consecutiveStatusFailures >= failureLimit) {
                    consecutiveStatusFailures = 0
                    resetStaleRemoteRuntimeState(L("云端连接不可用 (HTTP $code)，实例可能已休眠或释放。", "Cloud runtime unreachable (HTTP $code)."))
                }
                return
            }
            consecutiveStatusFailures = 0
            val wasConnected = isConnected
            val json = JSONObject(bodyStr)
            applyStatusJson(json)
            if (remoteManifestFetchedForUrl != base) {
                remoteManifestFetchedForUrl = base
                viewModelScope.launch { fetchRemoteClientManifest() }
            }
            if (!silent) {
                showToast(L("已连接 $gpuName", "Connected to $gpuName"))
            }
            if (shouldRefreshStatusMessageOnRecovery(silent, wasConnected, statusMessage)) {
                statusMessage = if (activeModelSpec.modality == ModelModality.COMFY_UI) {
                    if (comfyRunning && comfyPublicURL.isNotEmpty()) {
                        L("已连接 $gpuName · ComfyUI 画布在线就绪！", "Connected to $gpuName · ComfyUI canvas ready!")
                    } else {
                        L("已连接 $gpuName · ${localizeServerText(comfyStatusMessage)}", "Connected to $gpuName · ${localizeServerText(comfyStatusMessage)}")
                    }
                } else if (isSelectedModelLoadedInVRAM) {
                    L("已连接 $gpuName · ${activeModelSpec.name} 已驻留显存！", "Connected to $gpuName · ${activeModelSpec.name} ready in VRAM!")
                } else {
                    L("已连接 $gpuName · 可下载并加载模型至显存。", "Connected to $gpuName · Ready to download & load models.")
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (normalizedBaseURL != base) return
            consecutiveStatusFailures += 1
            val catchFailureLimit = resolveStatusFailureLimit(
                isGenerating || comfyStarting || isSwitchingComfyProfile || remoteIsSwitching || isDownloadingWeights || isLoadingModel
            )
            if (!silent) {
                consecutiveStatusFailures = 0
                resetStaleRemoteRuntimeState(L("连接失败: ${e.message}", "Connection failed: ${e.message}"))
            } else if (consecutiveStatusFailures >= catchFailureLimit && isConnected) {
                consecutiveStatusFailures = 0
                resetStaleRemoteRuntimeState(L("与云端连接中断，可点「连接」重试。", "Lost connection to cloud server."))
            }
        }
    }

    fun triggerCheckStatus() {
        viewModelScope.launch { checkColabStatus(silent = false) }
    }

    internal fun startBackgroundTelemetryLoop() {
        if (heartbeatJob?.isActive == true) return
        heartbeatJob = viewModelScope.launch {
            if (normalizedBaseURL.isNotEmpty()) {
                checkColabStatus(silent = true)
            }
            var tick = 0
            while (isActive) {
                delay(3000)
                tick += 1
                if (isConnected) {
                    if (!isGenerating || tick % 5 == 0) {
                        checkColabStatus(silent = true)
                    }
                } else if (normalizedBaseURL.isNotEmpty() && tick % 4 == 0) {
                    checkColabStatus(silent = true)
                }

                if (tick % 16 == 0 && cliLoggedIn && !isWakingColab) {
                    val shouldKeepalive = isConnected && !idleAutoReleaseInFlight && (
                        isGenerating || isDownloadingWeights || isLoadingModel || comfyStarting ||
                            comfyQueueRunning > 0 || comfyQueuePending > 0 || idleTimeoutMinutes <= 0 || idleRemainingSeconds > 75
                        )
                    if (shouldKeepalive) {
                        val st = bridge.keepalive()
                        st.paidBalance?.let { officialCUBalance = it }
                        st.burnRateHourly?.let { officialBurnRate = it }
                        activeVMCount = st.activeAssignments
                        activeCloudAssignments = if (st.loggedIn) st.assignments else emptyList()
                    } else {
                        refreshOfficialColabAccountUsage()
                    }
                }
            }
        }
    }

    fun startRemoteDownloadWeights() {
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
        val targetModel = selectedModelId
        viewModelScope.launch {
            isDownloadingWeights = true
            modelTaskProgress = 0.05f
            statusMessage = L("正在启动云端 8 线程高速下载 ${activeModelSpec.name}...", "Starting 8-thread cloud download for ${activeModelSpec.name}...")
            try {
                val curSpec = activeModelSpec
                val payload = JSONObject()
                    .put("model_id", targetModel)
                    .put("hf_token", hfToken)
                    .put("repo_id", if (curSpec.isCustom) curSpec.repoId else "")
                    .put("include_pattern", if (curSpec.isCustom) curSpec.includePattern else "")
                    .put("custom_name", if (curSpec.isCustom) curSpec.nameZh else "")
                postJsonForStatus("$base/minimax_api/download_model", payload)?.let(::applyStatusJson)
                while (isDownloadingWeights && isActive) {
                    delay(1500)
                    val (sCode, sJson) = withContext(Dispatchers.IO) {
                        val req = adminRequestBuilder("$base/minimax_api/status?model_id=$targetModel").build()
                        apiClient.newCall(req).execute().use { r ->
                            r.code to (if (r.isSuccessful) JSONObject(r.body?.string().orEmpty()) else null)
                        }
                    }
                    if (sCode == 401 || sCode == 403) {
                        isDownloadingWeights = false
                        handleAdminAuthFailure(sCode)
                        break
                    }
                    if (sJson != null) {
                        applyStatusJson(sJson)
                        sJson.optStringOrNull("task_message")?.takeIf { it.isNotEmpty() }?.let {
                            statusMessage = localizeServerText(stripEmoji(it))
                        }
                        if (!sJson.optBoolean("is_downloading", false)) {
                            isDownloadingWeights = false
                            break
                        }
                    }
                }
                if (allDownloaded) {
                    showToast(L("权重下载完成！请点「加载到显存」", "Weights Ready! Tap 'Load to VRAM'"))
                }
            } catch (e: Exception) {
                isDownloadingWeights = false
                statusMessage = L("下载权重请求失败: ${e.message}", "Weight download failed: ${e.message}")
            }
        }
    }

    fun loadRemoteModelToVRAM() {
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
        if (!allDownloaded) {
            statusMessage = L("请先点击「下载权重」完成模型拉取。", "Please tap 'Download Weights' first.")
            return
        }
        val targetModel = selectedModelId
        viewModelScope.launch {
            isLoadingModel = true
            modelTaskProgress = 0.15f
            statusMessage = L("正在装载 ${activeModelSpec.name} 至云端 GPU 显存...", "Loading ${activeModelSpec.name} into cloud GPU VRAM...")
            try {
                val curSpec = activeModelSpec
                val payload = JSONObject()
                    .put("model_id", targetModel)
                    .put("precision_mode", "bf16")
                    .put("offload_mode", selectedOffload)
                    .put("context_length", contextLengthTokens)
                    .put("hf_token", hfToken)
                    .put("repo_id", if (curSpec.isCustom) curSpec.repoId else "")
                    .put("include_pattern", if (curSpec.isCustom) curSpec.includePattern else "")
                    .put("custom_name", if (curSpec.isCustom) curSpec.nameZh else "")
                postJsonForStatus("$base/minimax_api/load_model", payload)?.let(::applyStatusJson)
                while (isLoadingModel && isActive) {
                    delay(1500)
                    val (sCode, sJson) = withContext(Dispatchers.IO) {
                        val req = adminRequestBuilder("$base/minimax_api/status?model_id=$targetModel").build()
                        apiClient.newCall(req).execute().use { r ->
                            r.code to (if (r.isSuccessful) JSONObject(r.body?.string().orEmpty()) else null)
                        }
                    }
                    if (sCode == 401 || sCode == 403) {
                        isLoadingModel = false
                        handleAdminAuthFailure(sCode)
                        break
                    }
                    if (sJson != null) {
                        applyStatusJson(sJson)
                        sJson.optStringOrNull("task_message")?.takeIf { it.isNotEmpty() }?.let {
                            statusMessage = localizeServerText(stripEmoji(it))
                        }
                        if (!sJson.optBoolean("is_loading_vram", false)) {
                            isLoadingModel = false
                            break
                        }
                    }
                }
                if (isSelectedModelLoadedInVRAM) {
                    showToast(L("${activeModelSpec.shortTitle} 已加载至显存！", "${activeModelSpec.shortTitle} Loaded in VRAM!"))
                }
            } catch (e: Exception) {
                isLoadingModel = false
                statusMessage = L("加载模型失败: ${e.message}", "Load model failed: ${e.message}")
            }
        }
    }

    fun unloadRemoteModelFromVRAM(modelId: String) {
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
        viewModelScope.launch {
            isUnloadingModel = true
            try {
                val json = postJsonForStatus("$base/minimax_api/unload_model", JSONObject().put("model_id", modelId))
                if (json != null) {
                    applyStatusJson(json)
                    showToast(
                        L(
                            "已释放显存 · 可用 ${String.format(Locale.US, "%.1f", vramFreeGB)} GB",
                            "VRAM Freed · ${String.format(Locale.US, "%.1f", vramFreeGB)} GB Free"
                        )
                    )
                }
            } catch (_: Exception) {
            } finally {
                isUnloadingModel = false
            }
        }
    }

    fun setIdleTimeout(minutes: Int) {
        viewModelScope.launch { updateIdleTimeoutConfig(minutes) }
    }

    internal suspend fun updateIdleTimeoutConfig(minutes: Int) {
        idleTimeoutMinutes = minutes
        consecutiveIdleZeroTicks = 0
        idleAutoReleaseInFlight = false
        prefs.edit().putInt("idleTimeoutMinutes", minutes).apply()
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
        try {
            postJsonForStatus("$base/minimax_api/config_idle", JSONObject().put("idle_timeout_minutes", minutes))
                ?.let(::applyStatusJson)
        } catch (_: Exception) {
        }
    }

    fun syncContextLengthNow() {
        viewModelScope.launch { syncContextLengthToColab() }
    }

    internal suspend fun syncContextLengthToColab() {
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
        try {
            postJsonForStatus("$base/minimax_api/config_context", JSONObject().put("context_length", contextLengthTokens))
                ?.let(::applyStatusJson)
        } catch (_: Exception) {
        }
    }

    fun regenerateApiKey() {
        val gen = "sk-colab-" + UUID.randomUUID().toString().replace("-", "").take(20).lowercase(Locale.US)
        updateApiAccessKey(gen)
        viewModelScope.launch { syncApiKeyToColab() }
    }

    suspend fun syncApiKeyToColab() {
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
        val key = if (apiKeyEnabled) apiAccessKey.trim() else ""
        try {
            postJsonForStatus("$base/minimax_api/config_api_key", JSONObject().put("api_key", key))?.let {
                remoteApiKeySynced = true
                applyStatusJson(it)
            }
        } catch (_: Exception) {
        }
    }


    // MARK: - Multimodal Inference & Job Polling

    internal fun startLiveGenerationTimer() {
        generationTimerJob?.cancel()
        generationStartedAtMs = System.currentTimeMillis()
        currentJobElapsed = 0.0
        generationTimerJob = viewModelScope.launch {
            while (isActive && isGenerating) {
                delay(250)
                val el = (System.currentTimeMillis() - generationStartedAtMs) / 1000.0
                if (el > currentJobElapsed) currentJobElapsed = el
            }
        }
    }

    internal fun stopLiveGenerationTimer() {
        generationTimerJob?.cancel()
        generationTimerJob = null
    }

    fun cancelCurrentGeneration() {
        activeGenerationToken = UUID.randomUUID().toString()
        pendingJobId = null
        stopLiveGenerationTimer()
        isGenerating = false
        progressValue = 0f
        statusMessage = L("正在中断云端 GPU 推理任务...", "Aborting cloud GPU inference...")
        val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
        viewModelScope.launch {
            try {
                postJsonForStatus("$base/minimax_api/cancel", JSONObject(), timeoutSec = 12L)?.let(::applyStatusJson)
            } catch (_: Exception) {
            }
            statusMessage = L("已停止当前生成任务。", "Stopped current generation job.")
        }
    }

    internal fun bitmapToBase64Jpeg(bmp: Bitmap): String {
        val baos = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, 90, baos)
        return Base64.encodeToString(baos.toByteArray(), Base64.NO_WRAP)
    }

    fun startGeneration() {
        val promptTrimmed = visualPrompt.trim()
        if (promptTrimmed.isEmpty()) {
            statusMessage = L("请先输入提示词或对话内容！", "Please enter a prompt first!")
            return
        }
        if ((taskModeId == "fl2va" || taskModeId == "i2i_edit") && firstFrameBitmap == null && lastFrameBitmap == null) {
            statusMessage = L("请先从手机相册选择至少 1 张参考图片。", "Please select at least 1 reference photo first.")
            return
        }

        viewModelScope.launch {
            checkColabStatus(silent = true)
            if (!isConnected) {
                statusMessage = L("尚未连接云端 Colab，请先前往「云算力」页唤醒或连接。", "Not connected to Colab. Wake or connect in Cloud tab first.")
                return@launch
            }
            if (!isSelectedModelLoadedInVRAM) {
                statusMessage = if (allDownloaded) {
                    L("请先点击上方「加载到显存」装载模型。", "Tap 'Load to VRAM' above first.")
                } else {
                    L("请先点击「下载权重」并「加载到显存」。", "Tap 'Download Weights' and 'Load to VRAM' first.")
                }
                return@launch
            }

            val base = normalizedBaseURL
            val myToken = UUID.randomUUID().toString()
            activeGenerationToken = myToken
            isGenerating = true
            progressValue = 0f
            currentJobElapsed = 0.0
            startLiveGenerationTimer()

            val resOpt = if (activeModelSpec.modality == ModelModality.IMAGE) selectedImageResolution else selectedVideoResolution
            val chatPayload = JSONArray()
            var assistantIdx: Int? = null

            if (activeModelSpec.modality == ModelModality.LLM_VLM) {
                val hasImg = (taskModeId == "vlm" && (firstFrameBitmap != null || lastFrameBitmap != null))
                chatHistory.add(ChatTurnItem(role = "user", content = promptTrimmed, hasImage = hasImg))
                for (turn in chatHistory) {
                    chatPayload.put(JSONObject().put("role", turn.role).put("content", turn.content))
                }
                chatHistory.add(ChatTurnItem(role = "assistant", content = "", thinking = ""))
                assistantIdx = chatHistory.size - 1
                pendingAssistantIndex = assistantIdx
                visualPrompt = ""
            } else {
                pendingAssistantIndex = null
            }

            try {
                val payload = withContext(Dispatchers.Default) {
                    val obj = JSONObject()
                        .put("model_id", selectedModelId)
                        .put("task_mode", taskModeId)
                        .put("visual_prompt", promptTrimmed)
                        .put("negative_prompt", negativePrompt)
                        .put("soundscape_prompt", soundscapePrompt)
                        .put("music_prompt", musicPrompt)
                        .put("width", resOpt.width)
                        .put("height", resOpt.height)
                        .put("num_frames", numFrames.toInt())
                        .put("num_inference_steps", inferenceSteps.toInt())
                        .put("fps", fps.toInt())
                        .put("seed", seed)
                        .put("randomize_seed", randomizeSeed)
                        .put("batch_count", if (activeModelSpec.modality == ModelModality.LLM_VLM) 1 else batchCount)
                        .put("denoising_strength", denoisingStrength.toDouble())
                        .put("enable_thinking", enableThinking)
                        .put("max_new_tokens", maxNewTokens.toInt())
                        .put("context_length", contextLengthTokens)
                        .put("temperature", temperature.toDouble())
                        .put("top_p", topP.toDouble())
                        .put("top_k", 20)
                        .put("min_p", 0.0)
                        .put("presence_penalty", presencePenalty.toDouble())
                        .put("repeat_penalty", 1.0)
                        .put("reasoning_effort", reasoningEffort)

                    if (chatPayload.length() > 0) obj.put("chat_messages", chatPayload)
                    if (taskModeId in listOf("fl2va", "i2v", "i2i_edit", "vlm")) {
                        firstFrameBitmap?.let { obj.put("first_frame_base64", bitmapToBase64Jpeg(it)) }
                        lastFrameBitmap?.let { obj.put("last_frame_base64", bitmapToBase64Jpeg(it)) }
                    }
                    obj
                }

                val (submitCode, jobJson) = withContext(Dispatchers.IO) {
                    val req = adminRequestBuilder("$base/minimax_api/generate")
                        .post(payload.toString().toRequestBody("application/json".toMediaType()))
                        .build()
                    apiClient.newCall(req).execute().use { resp ->
                        val body = resp.body?.string().orEmpty()
                        resp.code to (try { JSONObject(body) } catch (_: Exception) { JSONObject() })
                    }
                }
                if (activeGenerationToken != myToken) return@launch
                if (submitCode == 401 || submitCode == 403) {
                    stopLiveGenerationTimer()
                    isGenerating = false
                    handleAdminAuthFailure(submitCode)
                    return@launch
                }

                val st = jobJson.optString("status", "")
                val msg = jobJson.optString("message", "")
                val jobId = jobJson.optString("job_id", "")

                if (st == "failed" || jobId.isEmpty()) {
                    stopLiveGenerationTimer()
                    isGenerating = false
                    statusMessage = localizeServerText(stripEmoji(msg))
                    if (assistantIdx != null && assistantIdx < chatHistory.size) {
                        chatHistory[assistantIdx] = chatHistory[assistantIdx].copy(content = localizeServerText(stripEmoji(msg)))
                    }
                    return@launch
                }

                pendingJobId = jobId
                pollColabJob(base, jobId, assistantIdx, myToken)
            } catch (e: Exception) {
                if (activeGenerationToken != myToken) return@launch
                stopLiveGenerationTimer()
                isGenerating = false
                statusMessage = L("提交生成任务失败: ${e.message}", "Failed to submit job: ${e.message}")
            }
        }
    }

    internal suspend fun pollColabJob(baseURL: String, jobId: String, assistantRowIndex: Int?, token: String) {
        val pollUrl = "$baseURL/minimax_api/job/$jobId"
        val downloadedFilenames = mutableSetOf<String>()
        var consecutiveErrors = 0
        val intervalMs = if (assistantRowIndex != null) 650L else 1000L

        while (isGenerating && activeGenerationToken == token) {
            delay(intervalMs)
            if (!isGenerating || activeGenerationToken != token) break
            try {
                val (code, bodyStr) = withContext(Dispatchers.IO) {
                    val req = adminRequestBuilder(pollUrl).get().build()
                    apiClient.newCall(req).execute().use { resp ->
                        resp.code to resp.body?.string().orEmpty()
                    }
                }
                if (!isGenerating || activeGenerationToken != token) break
                if (code == 401 || code == 403) {
                    isGenerating = false
                    stopLiveGenerationTimer()
                    handleAdminAuthFailure(code)
                    break
                }

                if (code == 404) {
                    consecutiveErrors += 2
                    if (consecutiveErrors >= 8) {
                        pendingJobId = null
                        isGenerating = false
                        stopLiveGenerationTimer()
                        break
                    }
                    continue
                }
                if (code != 200) {
                    consecutiveErrors += 1
                    if (consecutiveErrors >= 14) {
                        isGenerating = false
                        stopLiveGenerationTimer()
                        break
                    }
                    continue
                }
                consecutiveErrors = 0
                val job = JSONObject(bodyStr)
                job.optJSONObject("telemetry")?.let(::applyLiveTelemetryObject)

                val st = job.optString("status", "")
                if (st != "completed") {
                    progressValue = job.optDouble("progress", 0.0).toFloat().coerceIn(0f, 0.98f)
                }
                statusMessage = localizeServerText(stripEmoji(job.optString("message", "")))
                job.optDoubleOrNull("elapsed")?.takeIf { it >= 0 }?.let {
                    if (it > currentJobElapsed) currentJobElapsed = it
                }
                job.optIntOrNull("seed")?.let { seed = it }
                job.optJSONArray("console_lines")?.takeIf { it.length() > 0 }?.let { cArr ->
                    val parsed = cArr.toStringList().map(::stripEmoji)
                    liveConsoleLines.clear()
                    liveConsoleLines.addAll(parsed)
                }

                if (assistantRowIndex != null && assistantRowIndex < chatHistory.size) {
                    val prev = chatHistory[assistantRowIndex]
                    val newThink = job.optStringOrNull("thinking_output") ?: prev.thinking
                    val newAns = job.optStringOrNull("text_output") ?: prev.content
                    if (newThink != prev.thinking || newAns != prev.content) {
                        chatHistory[assistantRowIndex] = prev.copy(thinking = newThink, content = newAns)
                    }
                }

                job.optJSONArray("completed_videos")?.let { items ->
                    for (i in 0 until items.length()) {
                        val item = items.optJSONObject(i) ?: continue
                        val fn = item.optString("filename", "")
                        val vUrl = item.optString("video_url", "")
                        if (fn.isNotEmpty() && vUrl.isNotEmpty() && !downloadedFilenames.contains(fn)) {
                            downloadedFilenames.add(fn)
                            val itemEl = item.optDoubleOrNull("elapsed") ?: job.optDoubleOrNull("elapsed")
                            downloadMediaToLocal("$baseURL$vUrl", fn, itemEl)
                        }
                    }
                }

                if (st == "completed") {
                    val finalEl = job.optDoubleOrNull("elapsed") ?: currentJobElapsed
                    lastCompletedElapsed = finalEl
                    val fname = job.optStringOrNull("filename")
                    val vPath = job.optStringOrNull("video_url")
                    if (!fname.isNullOrEmpty() && !vPath.isNullOrEmpty() && !downloadedFilenames.contains(fname)) {
                        downloadedFilenames.add(fname)
                        progressValue = 0.99f
                        downloadMediaToLocal("$baseURL$vPath", fname, finalEl)
                    }
                    pendingJobId = null
                    stopLiveGenerationTimer()
                    isGenerating = false
                    progressValue = 1.0f
                    checkColabStatus(silent = true)
                    break
                } else if (st == "failed") {
                    if (assistantRowIndex != null && assistantRowIndex < chatHistory.size && chatHistory[assistantRowIndex].content.isEmpty()) {
                        chatHistory[assistantRowIndex] = chatHistory[assistantRowIndex].copy(
                            content = localizeServerText(stripEmoji(job.optString("message", "")))
                        )
                    }
                    pendingJobId = null
                    stopLiveGenerationTimer()
                    isGenerating = false
                    progressValue = 0f
                    break
                }
            } catch (_: Exception) {
                consecutiveErrors += 1
                if (consecutiveErrors >= 20) {
                    stopLiveGenerationTimer()
                    isGenerating = false
                    break
                }
            }
        }
    }

}
