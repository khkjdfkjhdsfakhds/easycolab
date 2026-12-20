package app.easycolab.studio

import org.json.JSONArray
import org.json.JSONObject
import java.net.URI
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import java.util.Locale

const val ADC_PUBLIC_CLIENT_PREFIX = "764086051850-"
private const val ADMIN_PASSWORD_ALPHABET =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
private val ADMIN_PASSWORD_REGEX = Regex("^[A-Za-z0-9_-]{24,256}$")
private val GRADIO_URL_LINE_REGEX = Regex("""^EasyColab URL: (https://[a-zA-Z0-9-]+\.gradio\.live)$""", RegexOption.MULTILINE)
private val GRADIO_URL_EXACT_REGEX = Regex("""^https://[a-zA-Z0-9-]+\.gradio\.live$""")
private val SAFE_PERSIST_DIR_REGEX = Regex("^[A-Za-z0-9._-]{1,64}$")
private val SAFE_CUSTOM_PROFILE_REGEX = Regex("^[a-z0-9][a-z0-9_-]{0,39}$")

fun generateUrlSafeAdminPassword(length: Int = 24): String {
    val safeLen = length.coerceIn(24, 256)
    val rng = SecureRandom()
    val sb = StringBuilder(safeLen)
    repeat(safeLen) {
        sb.append(ADMIN_PASSWORD_ALPHABET[rng.nextInt(ADMIN_PASSWORD_ALPHABET.length)])
    }
    return sb.toString()
}

fun isValidAdminPassword(password: String): Boolean = ADMIN_PASSWORD_REGEX.matches(password)

fun encodeBasicAuthHeader(username: String = "easycolab", password: String): String {
    val raw = "$username:$password".toByteArray(Charsets.UTF_8)
    return "Basic " + Base64.getEncoder().encodeToString(raw)
}

fun isTrustedTunnelAuthHost(
    requestHost: String?,
    requestPort: Int = -1,
    requestScheme: String? = "https",
    trustedUrls: List<String>
): Boolean {
    val rawHost = requestHost?.trim().orEmpty()
    if (rawHost.isEmpty()) return false
    if (requestScheme != null && !requestScheme.equals("https", ignoreCase = true)) return false

    var cleanHost = rawHost
    var parsedPort = requestPort
    if (!rawHost.startsWith("[") && rawHost.count { it == ':' } == 1) {
        val parts = rawHost.split(':')
        cleanHost = parts[0].trim()
        if (parsedPort <= 0) {
            parsedPort = parts[1].toIntOrNull() ?: -1
        }
    }
    if (cleanHost.isEmpty()) return false
    val normalizedReqHost = cleanHost.lowercase(Locale.US)
    val effectiveReqPort = if (parsedPort > 0) parsedPort else 443

    for (rawUrl in trustedUrls) {
        val trimmed = rawUrl.trim()
        if (trimmed.isEmpty()) continue
        val uri = try {
            URI(trimmed)
        } catch (_: Exception) {
            continue
        }
        val scheme = uri.scheme?.lowercase(Locale.US) ?: continue
        if (scheme != "https") continue
        if (uri.userInfo != null) continue
        val trustedHost = uri.host?.trim()?.lowercase(Locale.US).orEmpty()
        if (trustedHost.isEmpty()) continue
        val trustedPort = if (uri.port > 0) uri.port else 443
        if (normalizedReqHost == trustedHost && effectiveReqPort == trustedPort) {
            return true
        }
    }
    return false
}

fun isTrustedTunnelUrl(candidateUrl: String?, trustedUrls: List<String>): Boolean {
    val trimmed = candidateUrl?.trim().orEmpty()
    if (trimmed.isEmpty()) return false
    val uri = try {
        URI(trimmed)
    } catch (_: Exception) {
        return false
    }
    if (uri.userInfo != null) return false
    return isTrustedTunnelAuthHost(
        requestHost = uri.host,
        requestPort = uri.port,
        requestScheme = uri.scheme,
        trustedUrls = trustedUrls
    )
}

fun extractGradioTunnelUrl(text: String): String? {
    val trimmed = text.trim()
    if (GRADIO_URL_EXACT_REGEX.matches(trimmed)) return trimmed
    return GRADIO_URL_LINE_REGEX.find(text)?.groupValues?.getOrNull(1)?.trim()
}

private val WEBVIEW_EXT_MIME_MAP: Map<String, String> = mapOf(
    ".png" to "image/png",
    ".jpg" to "image/jpeg",
    ".jpeg" to "image/jpeg",
    ".webp" to "image/webp",
    ".gif" to "image/gif",
    ".bmp" to "image/bmp",
    ".svg" to "image/svg+xml",
    ".mp4" to "video/mp4",
    ".mov" to "video/quicktime",
    ".webm" to "video/webm",
    ".mp3" to "audio/mpeg",
    ".wav" to "audio/wav",
    ".ogg" to "audio/ogg",
    ".json" to "application/json",
    ".txt" to "text/plain"
)

fun normalizeWebViewAcceptMimeTypes(rawAcceptTypes: Array<String>?): Array<String> {
    if (rawAcceptTypes == null || rawAcceptTypes.isEmpty()) return arrayOf("*/*")
    val mimes = linkedSetOf<String>()
    for (entry in rawAcceptTypes) {
        for (rawTok in entry.split(',')) {
            val tok = rawTok.trim().lowercase(Locale.US)
            if (tok.isEmpty()) continue
            if (tok == "*/*" || tok == "*") return arrayOf("*/*")
            if (tok.contains('/')) {
                mimes.add(tok)
            } else if (tok.startsWith(".")) {
                val mapped = WEBVIEW_EXT_MIME_MAP[tok] ?: return arrayOf("*/*")
                mimes.add(mapped)
            }
        }
    }
    return if (mimes.isEmpty()) arrayOf("*/*") else mimes.toTypedArray()
}

data class SavedGoogleAccountItem(
    val email: String,
    val lastUsedTs: Long = 0L,
    val lastKnownBalance: Double? = null,
    val active: Boolean = false
)

fun savedAccountVaultFileKey(email: String): String {
    val clean = email.trim().lowercase(Locale.US)
    if (clean.isEmpty()) return ""
    val digest = MessageDigest.getInstance("SHA-256").digest(clean.toByteArray(Charsets.UTF_8))
    return digest.joinToString("") { b -> "%02x".format(Locale.US, b) }.take(16)
}

fun sortSavedGoogleAccounts(
    accounts: List<SavedGoogleAccountItem>,
    activeEmail: String?
): List<SavedGoogleAccountItem> {
    val activeClean = activeEmail.orEmpty().trim()
    val deduped = linkedMapOf<String, SavedGoogleAccountItem>()
    for (item in accounts) {
        val cleanEmail = item.email.trim()
        if (cleanEmail.isEmpty()) continue
        val normKey = cleanEmail.lowercase(Locale.US)
        val isActive = activeClean.isNotEmpty() && cleanEmail.equals(activeClean, ignoreCase = true)
        val normalized = item.copy(email = cleanEmail, active = isActive)
        val existing = deduped[normKey]
        if (existing == null || normalized.lastUsedTs > existing.lastUsedTs) {
            deduped[normKey] = normalized
        }
    }
    return deduped.values.sortedWith(
        compareByDescending<SavedGoogleAccountItem> { it.active }
            .thenByDescending { it.lastUsedTs }
            .thenBy { it.email.lowercase(Locale.US) }
    )
}

fun formatSavedAccountLabel(email: String, balance: Double?, maskEmail: Boolean): String {
    val raw = email.trim()
    val displayEmail = if (maskEmail && '@' in raw) {
        val prefix = raw.substringBefore('@').take(2)
        val domain = raw.substringAfter('@')
        "$prefix•••@$domain"
    } else {
        raw
    }
    return if (balance != null) {
        "$displayEmail · ${String.format(Locale.US, "%.1f", balance)} CU"
    } else {
        displayEmail
    }
}

data class CloudAssignmentItem(
    val endpoint: String,
    val accelerator: String,
    val isCurrent: Boolean = false
) {
    val shortTag: String
        get() {
            val clean = endpoint.trim()
            return if (clean.length <= 6) clean else clean.takeLast(6)
        }

    val displayName: String
        get() = resolveCloudAssignmentDisplayName(accelerator)
}

fun resolveCloudAssignmentDisplayName(accelerator: String): String {
    return when (accelerator.trim().uppercase(Locale.US)) {
        "G4" -> "G4 · RTX PRO 6000 (96GB)"
        "L4" -> "L4 (24GB)"
        "A100" -> "A100 (80GB)"
        "H100" -> "H100 (80GB)"
        "T4" -> "T4 (16GB)"
        else -> accelerator.trim().ifEmpty { "GPU" }
    }
}

const val TABLET_STUDIO_MIN_WIDTH_DP = 760
const val TABLET_LOG_PANEL_WIDTH_DP = 304

fun isDesktopTabletWidth(screenWidthDp: Int): Boolean = screenWidthDp >= TABLET_STUDIO_MIN_WIDTH_DP

fun resolveTabletSidebarWidthDp(screenWidthDp: Int): Int = if (screenWidthDp >= 1050) 336 else 308

fun shouldDefaultExpandLogPanel(screenWidthDp: Int): Boolean = screenWidthDp >= 1060

fun sanitizePersistDirName(raw: String?): String {
    val clean = raw?.trim().orEmpty()
    if (clean.isEmpty() || clean == "." || clean == ".." || clean.contains('/') || clean.contains('\\')) {
        return ""
    }
    return if (SAFE_PERSIST_DIR_REGEX.matches(clean)) clean else ""
}

fun normalizeComfyProfileId(raw: String?): String {
    val low = (raw ?: "").trim().lowercase(Locale.US)
    if (low.isEmpty()) return "sdxl"
    if (low in setOf("simpai", "simpai_studio", "simpai-studio", "simpleai")) {
        return "simpai"
    }
    if (low in setOf("allinone", "all_in_one", "all-in-one", "merged", "unified", "all")) {
        return "allinone"
    }
    if (low in setOf(
            "qwen21", "qwen2.1", "qwen2_1", "qwen_21", "qwen-21", "qwen_2.1", "qwen-2.1",
            "qwen-image-2.1", "qwen_image_21", "qwen_image_2.1", "qwen-image-21", "qwenimage21"
        )
    ) {
        return "qwen21"
    }
    if (low in setOf("h3", "h3_image", "minimax_h3", "minimax-h3")) {
        return "h3"
    }
    if (low == "sdxl") return "sdxl"
    return if (SAFE_CUSTOM_PROFILE_REGEX.matches(low)) low else "sdxl"
}

fun defaultComfyPersistDir(profileId: String?): String {
    return when (normalizeComfyProfileId(profileId)) {
        "simpai" -> "EasyColab_SimpAI"
        "allinone" -> "EasyColab_AllInOne"
        "qwen21" -> "EasyColab_Qwen21"
        "h3" -> "EasyColab_H3"
        else -> "EasyColab_ComfyUI"
    }
}

val ALLINONE_PREWARM_GROUP_ORDER: List<String> = listOf("qwen21", "sdxl", "h3_image", "h3_video")

private val PREWARM_GROUP_ALIASES: Map<String, String> = mapOf(
    "qwen" to "qwen21",
    "qwen2.1" to "qwen21",
    "qwen2_1" to "qwen21",
    "qwen-2.1" to "qwen21",
    "qwen21" to "qwen21",
    "sdxl" to "sdxl",
    "wai" to "sdxl",
    "h3" to "h3_image",
    "h3_image" to "h3_image",
    "h3-image" to "h3_image",
    "h3image" to "h3_image",
    "h3_video" to "h3_video",
    "h3-video" to "h3_video",
    "h3video" to "h3_video"
)

fun normalizeAllInOnePrewarmGroups(raw: Collection<String>?): List<String> {
    if (raw == null) return emptyList()
    val matched = linkedSetOf<String>()
    for (item in raw) {
        val tok = item.trim().lowercase(Locale.US)
        if (tok.isEmpty() || tok == "none") continue
        PREWARM_GROUP_ALIASES[tok]?.let { matched.add(it) }
    }
    return ALLINONE_PREWARM_GROUP_ORDER.filter { it in matched }
}

fun parseAllInOnePrewarmGroupsCsv(rawCsv: String?): List<String> {
    if (rawCsv == null) return listOf("qwen21")
    val trimmed = rawCsv.trim()
    if (trimmed.isEmpty() || trimmed.equals("none", ignoreCase = true)) return emptyList()
    return normalizeAllInOnePrewarmGroups(trimmed.split(','))
}

fun resolveAllInOneDefaultCanvasHint(groups: Collection<String>, isEn: Boolean): String {
    val selected = normalizeAllInOnePrewarmGroups(groups)
    return when {
        selected.isEmpty() || "qwen21" in selected ->
            if (isEn) "Qwen 2.1 Dual Workflow (Default)" else "Qwen 2.1 双线工作流（默认）"
        "h3_image" in selected ->
            if (isEn) "MiniMax H3 Image Workflow (Auto GPU Tier)" else "MiniMax H3 图像工作流（按显存自动匹配）"
        "h3_video" in selected ->
            if (isEn) "MiniMax H3 I2V+Audio Workflow (Auto GPU Tier)" else "MiniMax H3 单图生有声视频工作流（按显存自动匹配）"
        else ->
            if (isEn) "SDXL Base Workflow" else "SDXL 基础工作流"
    }
}

fun parseAndSanitizeRcloneDriveSection(rawConf: String): String {
    if (rawConf.isBlank()) return ""
    var inTargetSection = false
    val pairs = mutableListOf<Pair<String, String>>()
    for (rawLine in rawConf.lineSequence()) {
        val line = rawLine.trim()
        if (line.isEmpty() || line.startsWith("#") || line.startsWith(";")) continue
        if (line.startsWith("[") && line.endsWith("]")) {
            val sectionName = line.substring(1, line.length - 1).trim()
            inTargetSection = (sectionName == "easycolab_gdrive")
            continue
        }
        if (!inTargetSection) continue
        val eqIdx = line.indexOf('=')
        if (eqIdx <= 0) continue
        val key = line.substring(0, eqIdx).trim()
        val valStr = line.substring(eqIdx + 1).trim()
        if (key.contains(ADC_PUBLIC_CLIENT_PREFIX) || valStr.contains(ADC_PUBLIC_CLIENT_PREFIX)) {
            return ""
        }
        pairs.add(key to valStr)
    }
    if (pairs.isEmpty()) return ""
    val sectionType = pairs.firstOrNull { it.first.equals("type", ignoreCase = true) }?.second?.lowercase(Locale.US).orEmpty()
    if (sectionType.isNotEmpty() && sectionType != "drive") return ""
    val sb = StringBuilder("[easycolab_gdrive]\n")
    for ((k, v) in pairs) {
        sb.append(k).append(" = ").append(v).append('\n')
    }
    return sb.toString()
}

data class RcloneDriveCredentials(
    val clientId: String,
    val clientSecret: String,
    val refreshToken: String,
    val accessToken: String,
    val expiry: String,
    val scope: String
)

fun extractRcloneDriveCredentials(rawConf: String): RcloneDriveCredentials? {
    val sanitized = parseAndSanitizeRcloneDriveSection(rawConf)
    if (sanitized.isEmpty()) return null
    val map = linkedMapOf<String, String>()
    for (line in sanitized.lineSequence()) {
        val trimmed = line.trim()
        if (trimmed.isEmpty() || trimmed.startsWith("[")) continue
        val eqIdx = trimmed.indexOf('=')
        if (eqIdx > 0) {
            map[trimmed.substring(0, eqIdx).trim()] = trimmed.substring(eqIdx + 1).trim()
        }
    }
    val clientId = map["client_id"].orEmpty().trim()
    val clientSecret = map["client_secret"].orEmpty().trim()
    val scope = map["scope"].orEmpty().trim()
    val tokenRaw = map["token"].orEmpty().trim()
    if (clientId.isEmpty() || clientId.startsWith(ADC_PUBLIC_CLIENT_PREFIX) || tokenRaw.isEmpty()) {
        return null
    }
    val tokObj = try {
        JSONObject(tokenRaw)
    } catch (_: Exception) {
        return null
    }
    val refreshToken = tokObj.optString("refresh_token", "").trim()
    val accessToken = tokObj.optString("access_token", "").trim()
    val expiry = tokObj.optString("expiry", "").trim()
    if (refreshToken.isEmpty() && accessToken.isEmpty()) return null
    return RcloneDriveCredentials(
        clientId = clientId,
        clientSecret = clientSecret,
        refreshToken = refreshToken,
        accessToken = accessToken,
        expiry = expiry,
        scope = scope
    )
}

data class PortableConfigPayload(
    val schemaVersion: Int = 1,
    val sanitizedRcloneConf: String = "",
    val rcloneRejectedReason: String = "",
    val hfRepo: String = "",
    val hfToken: String = "",
    val adminPassword: String = "",
    val wakeGpu: String = "",
    val comfyProfile: String = "",
    val autostartComfy: Boolean? = null,
    val prewarmModel: Boolean? = null
)

fun parsePortableConfigJson(rawJson: String): PortableConfigPayload {
    val trimmed = rawJson.trim()
    if (trimmed.isEmpty()) throw IllegalArgumentException("Config JSON is empty")
    val obj = JSONObject(trimmed)
    val schemaVersion = obj.optInt("schema_version", 1)
    val rawRclone = obj.optString("rclone_conf", "").trim()
    val sanitizedRclone = if (rawRclone.isNotEmpty()) parseAndSanitizeRcloneDriveSection(rawRclone) else ""
    val rcloneRejectedReason = when {
        rawRclone.isEmpty() -> ""
        rawRclone.contains(ADC_PUBLIC_CLIENT_PREFIX) -> "Rejected public ADC client (764086051850-*) in rclone_conf"
        sanitizedRclone.isEmpty() -> "Missing valid [easycolab_gdrive] section in rclone_conf"
        else -> ""
    }
    val hfRepo = obj.optString("hf_repo", "").trim()
    val hfToken = obj.optString("hf_token", "").trim()
    val adminPassword = obj.optString("admin_password", "").trim()
    val rawGpu = obj.optString("wake_gpu", "").trim().uppercase(Locale.US)
    val wakeGpu = if (rawGpu in setOf("G4", "H100", "A100", "L4", "T4")) rawGpu else ""
    val rawProfile = obj.optString("comfy_profile", "").trim()
    val comfyProfile = if (rawProfile.isNotEmpty()) normalizeComfyProfileId(rawProfile) else ""
    val autostartComfy = if (obj.has("autostart_comfy") && !obj.isNull("autostart_comfy")) {
        obj.optBoolean("autostart_comfy")
    } else null
    val prewarmModel = if (obj.has("prewarm_model") && !obj.isNull("prewarm_model")) {
        obj.optBoolean("prewarm_model")
    } else null

    return PortableConfigPayload(
        schemaVersion = schemaVersion,
        sanitizedRcloneConf = sanitizedRclone,
        rcloneRejectedReason = rcloneRejectedReason,
        hfRepo = hfRepo,
        hfToken = hfToken,
        adminPassword = adminPassword,
        wakeGpu = wakeGpu,
        comfyProfile = comfyProfile,
        autostartComfy = autostartComfy,
        prewarmModel = prewarmModel
    )
}

data class ManifestAnnouncement(
    val id: String,
    val titleZh: String,
    val titleEn: String,
    val bodyZh: String,
    val bodyEn: String,
    val level: String = "info"
)

data class ManifestGpuOption(
    val id: String,
    val labelZh: String,
    val labelEn: String,
    val vramGb: Int = 0,
    val recommended: Boolean = false
)

data class ComfyProfileItem(
    val id: String,
    val persistDir: String,
    val titleZh: String,
    val titleEn: String,
    val descZh: String,
    val descEn: String,
    val badgeZh: String,
    val badgeEn: String,
    val showPresetPacks: Boolean = false,
    val supportsPrewarm: Boolean = true
)

data class ManifestModelExtra(
    val id: String,
    val nameZh: String,
    val nameEn: String,
    val shortTitleZh: String,
    val shortTitleEn: String,
    val repoId: String,
    val badgeZh: String,
    val badgeEn: String,
    val summaryZh: String,
    val summaryEn: String,
    val approxSizeGb: Double,
    val modality: String,
    val defaultSteps: Float,
    val includePattern: String
)

data class ManifestPromptTemplate(
    val id: String,
    val category: String,
    val nameZh: String,
    val nameEn: String,
    val visualZh: String,
    val visualEn: String,
    val soundscape: String,
    val music: String
)

data class ClientManifestData(
    val schemaVersion: Int = 1,
    val manifestVersion: String = "",
    val runtimeVersion: String = "",
    val runtimeSource: String = "",
    val updatedAt: String = "",
    val announcements: List<ManifestAnnouncement> = emptyList(),
    val gpuOptions: List<ManifestGpuOption> = emptyList(),
    val comfyProfiles: List<ComfyProfileItem> = emptyList(),
    val activeWorkflows: List<String> = emptyList(),
    val modelCatalogExtras: List<ManifestModelExtra> = emptyList(),
    val promptTemplates: List<ManifestPromptTemplate> = emptyList()
)

private fun JSONObject.optCleanString(vararg keys: String): String {
    for (k in keys) {
        if (has(k) && !isNull(k)) {
            val s = optString(k, "").trim()
            if (s.isNotEmpty() && !s.equals("null", ignoreCase = true)) {
                return s
            }
        }
    }
    return ""
}

fun parseClientManifestJson(rawJson: String): ClientManifestData {
    val trimmed = rawJson.trim()
    if (trimmed.isEmpty()) return ClientManifestData()
    val root = try {
        JSONObject(trimmed)
    } catch (_: Exception) {
        return ClientManifestData()
    }

    val announcements = mutableListOf<ManifestAnnouncement>()
    val annArr = root.optJSONArray("announcements")
    if (annArr != null) {
        for (i in 0 until annArr.length()) {
            when (val el = annArr.opt(i)) {
                is String -> {
                    val s = el.trim()
                    if (s.isNotEmpty()) {
                        announcements.add(ManifestAnnouncement("ann_$i", s, s, "", "", "info"))
                    }
                }
                is JSONObject -> {
                    val title = el.optCleanString("title")
                    val tZh = el.optCleanString("title_zh").ifEmpty { title }
                    val tEn = el.optCleanString("title_en").ifEmpty { title }.ifEmpty { tZh }
                    val body = el.optCleanString("body", "message")
                    val bZh = el.optCleanString("body_zh", "message_zh").ifEmpty { body }
                    val bEn = el.optCleanString("body_en", "message_en").ifEmpty { body }.ifEmpty { bZh }
                    if (tZh.isNotEmpty() || bZh.isNotEmpty()) {
                        announcements.add(
                            ManifestAnnouncement(
                                id = el.optCleanString("id").ifEmpty { "ann_$i" },
                                titleZh = tZh.ifEmpty { bZh },
                                titleEn = tEn.ifEmpty { tZh },
                                bodyZh = bZh,
                                bodyEn = bEn,
                                level = el.optCleanString("level").ifEmpty { "info" }.lowercase(Locale.US)
                            )
                        )
                    }
                }
            }
        }
    }

    val gpuOptions = mutableListOf<ManifestGpuOption>()
    val gpuArr = root.optJSONArray("gpu_options")
    if (gpuArr != null) {
        for (i in 0 until gpuArr.length()) {
            when (val el = gpuArr.opt(i)) {
                is String -> {
                    val id = el.trim().uppercase(Locale.US)
                    if (id.isNotEmpty()) {
                        gpuOptions.add(ManifestGpuOption(id, id, id))
                    }
                }
                is JSONObject -> {
                    val id = el.optCleanString("id", "value").uppercase(Locale.US)
                    if (id.isEmpty()) continue
                    val lbl = el.optCleanString("label", "name").ifEmpty { id }
                    val lZh = el.optCleanString("label_zh", "name_zh").ifEmpty { lbl }
                    val lEn = el.optCleanString("label_en", "name_en").ifEmpty { lbl }.ifEmpty { lZh }
                    gpuOptions.add(
                        ManifestGpuOption(
                            id = id,
                            labelZh = lZh.ifEmpty { id },
                            labelEn = lEn.ifEmpty { lZh.ifEmpty { id } },
                            vramGb = el.optInt("vram_gb", 0),
                            recommended = el.optBoolean("recommended", false)
                        )
                    )
                }
            }
        }
    }

    val comfyProfiles = mutableListOf<ComfyProfileItem>()
    val profArr = root.optJSONArray("comfy_profiles")
    if (profArr != null) {
        for (i in 0 until profArr.length()) {
            val el = profArr.optJSONObject(i) ?: continue
            val rawId = el.optCleanString("id")
            if (rawId.isEmpty()) continue
            val id = normalizeComfyProfileId(rawId)
            val rawPersist = el.optCleanString("persist_dir")
            val safePersist = sanitizePersistDirName(rawPersist).ifEmpty {
                defaultComfyPersistDir(id)
            }
            val title = el.optCleanString("title", "name", "label").ifEmpty { id }
            val tZh = el.optCleanString("title_zh", "label_zh").ifEmpty { title }
            val tEn = el.optCleanString("title_en", "label_en").ifEmpty { title }.ifEmpty { tZh }
            val desc = el.optCleanString("description", "subtitle")
            val dZh = el.optCleanString("description_zh", "desc_zh", "subtitle_zh").ifEmpty { desc }
            val dEn = el.optCleanString("description_en", "desc_en", "subtitle_en").ifEmpty { desc }.ifEmpty { dZh }
            val badge = el.optCleanString("badge")
            val bZh = el.optCleanString("badge_zh").ifEmpty { badge }
            val bEn = el.optCleanString("badge_en").ifEmpty { badge }.ifEmpty { bZh }
            comfyProfiles.add(
                ComfyProfileItem(
                    id = id,
                    persistDir = safePersist,
                    titleZh = tZh.ifEmpty { id },
                    titleEn = tEn.ifEmpty { tZh.ifEmpty { id } },
                    descZh = dZh,
                    descEn = dEn,
                    badgeZh = bZh,
                    badgeEn = bEn,
                    showPresetPacks = el.optBoolean("show_preset_packs", id == "sdxl"),
                    supportsPrewarm = el.optBoolean("supports_prewarm", true)
                )
            )
        }
    }

    val activeWorkflows = mutableListOf<String>()
    val wfArr = root.optJSONArray("active_workflows")
    if (wfArr != null) {
        for (i in 0 until wfArr.length()) {
            when (val el = wfArr.opt(i)) {
                is String -> el.trim().takeIf { it.isNotEmpty() }?.let { activeWorkflows.add(it) }
                is JSONObject -> {
                    val fn = el.optCleanString("filename", "name")
                    if (fn.isNotEmpty()) activeWorkflows.add(fn)
                }
            }
        }
    }

    val extras = mutableListOf<ManifestModelExtra>()
    val extraArr = root.optJSONArray("model_catalog_extras")
    if (extraArr != null) {
        for (i in 0 until extraArr.length()) {
            val el = extraArr.optJSONObject(i) ?: continue
            val repoId = el.optCleanString("repo_id")
            val id = el.optCleanString("id").ifEmpty {
                if (repoId.isNotEmpty()) "extra_" + repoId.lowercase(Locale.US).replace(Regex("[^a-z0-9]+"), "_").trim('_')
                else ""
            }
            if (id.isEmpty()) continue
            val name = el.optCleanString("name").ifEmpty { repoId.substringAfterLast('/').ifEmpty { id } }
            val nZh = el.optCleanString("name_zh").ifEmpty { name }
            val nEn = el.optCleanString("name_en").ifEmpty { name }
            val shortT = el.optCleanString("short_title").ifEmpty { nZh }
            val mod = el.optCleanString("modality").ifEmpty { "llm_vlm" }.lowercase(Locale.US)
            val sizeGb = el.optDouble("approx_size_gb", 0.0).let { if (it.isNaN()) 0.0 else it }
            val defaultBadge = if (sizeGb > 0) String.format(Locale.US, "%.1f GB", sizeGb) else "Cloud"
            extras.add(
                ManifestModelExtra(
                    id = id,
                    nameZh = nZh,
                    nameEn = nEn,
                    shortTitleZh = el.optCleanString("short_title_zh").ifEmpty { shortT },
                    shortTitleEn = el.optCleanString("short_title_en").ifEmpty { shortT },
                    repoId = repoId,
                    badgeZh = el.optCleanString("badge_zh", "badge").ifEmpty { defaultBadge },
                    badgeEn = el.optCleanString("badge_en", "badge").ifEmpty { defaultBadge },
                    summaryZh = el.optCleanString("summary_zh", "summary", "category").ifEmpty { repoId },
                    summaryEn = el.optCleanString("summary_en", "summary").ifEmpty { repoId },
                    approxSizeGb = sizeGb,
                    modality = mod,
                    defaultSteps = el.optDouble("default_steps", 20.0).let { if (it.isNaN()) 20f else it.toFloat() },
                    includePattern = el.optCleanString("include_pattern")
                )
            )
        }
    }

    val templates = mutableListOf<ManifestPromptTemplate>()
    val tplArr = root.optJSONArray("prompt_templates")
    if (tplArr != null) {
        for (i in 0 until tplArr.length()) {
            val el = tplArr.optJSONObject(i) ?: continue
            val name = el.optCleanString("name", "title")
            val nZh = el.optCleanString("name_zh", "title_zh").ifEmpty { name }
            val nEn = el.optCleanString("name_en", "title_en").ifEmpty { name }.ifEmpty { nZh }
            val visual = el.optCleanString("visual", "prompt")
            val vZh = el.optCleanString("visual_zh", "prompt_zh").ifEmpty { visual }
            val vEn = el.optCleanString("visual_en", "prompt_en").ifEmpty { visual }.ifEmpty { vZh }
            if (nZh.isEmpty() || vZh.isEmpty()) continue
            templates.add(
                ManifestPromptTemplate(
                    id = el.optCleanString("id").ifEmpty { "tpl_cloud_$i" },
                    category = el.optCleanString("category").ifEmpty { "image" }.lowercase(Locale.US),
                    nameZh = nZh,
                    nameEn = nEn.ifEmpty { nZh },
                    visualZh = vZh,
                    visualEn = vEn.ifEmpty { vZh },
                    soundscape = el.optCleanString("soundscape"),
                    music = el.optCleanString("music")
                )
            )
        }
    }

    return ClientManifestData(
        schemaVersion = root.optInt("schema_version", 1),
        manifestVersion = root.optCleanString("manifest_version"),
        runtimeVersion = root.optCleanString("runtime_version"),
        runtimeSource = root.optCleanString("runtime_source"),
        updatedAt = root.optCleanString("updated_at"),
        announcements = announcements,
        gpuOptions = gpuOptions,
        comfyProfiles = comfyProfiles,
        activeWorkflows = activeWorkflows,
        modelCatalogExtras = extras,
        promptTemplates = templates
    )
}

data class BootLogParseStep(
    val newLogLines: List<String>,
    val terminalLine: String,
    val nextSeenCount: Int
)

fun parseIncrementalBootLogChunk(logTxt: String, alreadySeenCount: Int): BootLogParseStep {
    if (logTxt.isEmpty()) {
        return BootLogParseStep(emptyList(), "", alreadySeenCount.coerceAtLeast(0))
    }
    val normalized = logTxt.replace("\r\n", "\n")
    val rawLines = normalized.split('\n')
    val completedLines = if (normalized.endsWith('\n')) rawLines.dropLast(1) else rawLines
    val safeSeen = alreadySeenCount.coerceIn(0, completedLines.size)
    val addedLogs = mutableListOf<String>()
    for (ln in completedLines.subList(safeSeen, completedLines.size)) {
        val trimmed = ln.trim()
        if (trimmed.isEmpty()) continue
        if (!trimmed.startsWith("WAKE_URL:") && !trimmed.startsWith("WAKE_ERROR:")) {
            addedLogs.add(trimmed.removePrefix("WAKE_LOG: "))
        }
    }
    val terminal = completedLines
        .asReversed()
        .firstOrNull {
            val t = it.trim()
            t.startsWith("WAKE_URL:") || t.startsWith("WAKE_ERROR:")
        }
        ?.trim()
        .orEmpty()
    return BootLogParseStep(
        newLogLines = addedLogs,
        terminalLine = terminal,
        nextSeenCount = completedLines.size
    )
}
