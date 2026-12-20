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
import java.net.URI
import java.net.URLEncoder
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit

// MARK: - StudioViewModel Extension: Custom HF Repos, ComfyUI & MediaStore Gallery

// MARK: - Custom HuggingFace Repository Registration & Persistence

internal fun StudioViewModel.loadPersistedCustomModels() {
    val raw = prefs.getString("customModelsJsonV1", null) ?: return
    try {
        val arr = JSONArray(raw)
        val list = mutableListOf<OpenModelSpec>()
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            list.add(OpenModelSpec.fromCustomJson(obj))
        }
        customModels = list
    } catch (_: Exception) {
    }
}

internal fun StudioViewModel.savePersistedCustomModels() {
    try {
        val arr = JSONArray()
        customModels.forEach { s ->
            val modStr = when (s.modality) {
                ModelModality.VIDEO_AUDIO -> "video_audio"
                ModelModality.IMAGE -> "image"
                else -> "llm_vlm"
            }
            val obj = JSONObject()
                .put("id", s.id)
                .put("name", s.nameZh)
                .put("repo_id", s.repoId)
                .put("include_pattern", s.includePattern)
                .put("modality", modStr)
                .put("category", s.summaryZh)
                .put("approx_size_gb", s.approxSizeGb)
                .put("is_custom", true)
            arr.put(obj)
        }
        prefs.edit().putString("customModelsJsonV1", arr.toString()).apply()
    } catch (_: Exception) {
    }
}

internal fun StudioViewModel.mergeRemoteCustomModels(remoteArr: JSONArray) {
    val byId = customModels.associateBy { it.id }.toMutableMap()
    val remoteIds = mutableListOf<String>()
    for (i in 0 until remoteArr.length()) {
        val obj = remoteArr.optJSONObject(i) ?: continue
        val spec = OpenModelSpec.fromCustomJson(obj)
        byId[spec.id] = spec
        remoteIds.add(spec.id)
    }
    val ordered = remoteIds + customModels.map { it.id }.filter { it !in remoteIds }
    customModels = ordered.mapNotNull { byId[it] }
    savePersistedCustomModels()
}

internal fun StudioViewModel.normalizeHFRepoId(raw: String): String {
    var s = raw.trim()
    for (prefix in listOf(
        "https://huggingface.co/",
        "http://huggingface.co/",
        "https://hf.co/",
        "http://hf.co/",
        "huggingface.co/",
        "hf.co/"
    )) {
        if (s.lowercase(Locale.US).startsWith(prefix)) {
            s = s.substring(prefix.length)
            break
        }
    }
    val parts = s.trim('/').split('/').filter { it.isNotEmpty() }
    return if (parts.size >= 2) "${parts[0]}/${parts[1]}" else s
}

fun StudioViewModel.fetchTrendingHFModels(
    category: String = trendingHFCategory,
    forceRefresh: Boolean = false,
    searchQuery: String = ""
) {
    val cat = category.trim().lowercase(Locale.US).ifEmpty { "all" }
    val sq = searchQuery.trim()
    trendingHFCategory = cat
    viewModelScope.launch {
        isLoadingTrendingHF = true
        val base = normalizedBaseURL
        val tok = hfToken.trim()
        val results = withContext(Dispatchers.IO) {
            val parsed = mutableListOf<HFTrendingModelItem>()
            if (isConnected && base.isNotEmpty()) {
                try {
                    val encTok = URLEncoder.encode(tok, "UTF-8")
                    val encSq = URLEncoder.encode(sq, "UTF-8")
                    val url = "$base/minimax_api/hf_trending?category=$cat&limit=12&hf_token=$encTok&force_refresh=$forceRefresh&search_query=$encSq"
                    val req = adminRequestBuilder(url).get().build()
                    apiClient.newCall(req).execute().use { resp ->
                        if (resp.code == 401 || resp.code == 403) {
                            withContext(Dispatchers.Main) { handleAdminAuthFailure(resp.code) }
                        } else if (resp.isSuccessful) {
                            val root = JSONObject(resp.body?.string() ?: "{}")
                            val arr = root.optJSONArray("models")
                            if (arr != null && arr.length() > 0) {
                                for (i in 0 until arr.length()) {
                                    val m = arr.optJSONObject(i) ?: continue
                                    val rid = m.optString("repo_id", "").trim()
                                    if (!rid.contains('/')) continue
                                    val isGguf = m.optBoolean("is_gguf", rid.lowercase(Locale.US).contains("gguf"))
                                    val fallbackSizing = analyzeHFModelSizingJson(m, rid, isGguf)
                                    parsed.add(
                                        HFTrendingModelItem(
                                            repoId = rid,
                                            name = m.optString("name", rid.substringAfterLast('/')),
                                            pipelineTag = m.optString("pipeline_tag", "text-generation"),
                                            modality = m.optString("modality", "llm_vlm"),
                                            isGguf = isGguf,
                                            isGated = m.optBoolean("is_gated", false),
                                            suggestedPattern = m.optString("suggested_pattern", ""),
                                            likes = m.optInt("likes", 0),
                                            downloads = m.optInt("downloads", 0),
                                            paramLabel = m.optString("param_label", fallbackSizing.paramLabel),
                                            estVramGb = m.optDouble("est_vram_gb", fallbackSizing.estVramGb),
                                            deployStatus = m.optString("deploy_status", fallbackSizing.deployStatus),
                                            deployLabelZh = m.optString("deploy_label_zh", fallbackSizing.deployZh),
                                            deployLabelEn = m.optString("deploy_label_en", fallbackSizing.deployEn)
                                        )
                                    )
                                }
                            }
                        }
                    }
                } catch (_: Exception) {
                }
            }
            if (parsed.isNotEmpty()) return@withContext parsed

            val expandQs = "&expand[]=safetensors&expand[]=gguf&expand[]=likes&expand[]=downloads&expand[]=pipeline_tag&expand[]=tags&expand[]=gated"
            val searchQs = if (sq.isNotEmpty()) "&search=${URLEncoder.encode(sq, "UTF-8")}" else ""
            val qpaths = when (cat) {
                "gguf" -> listOf("/api/models?sort=trendingScore&direction=-1&filter=gguf&limit=20$searchQs$expandQs")
                "llm" -> if (sq.isEmpty()) listOf(
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit=18$expandQs",
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-text-to-text&limit=10$expandQs"
                ) else listOf("/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit=20$searchQs$expandQs")
                "image_video" -> listOf(
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-to-image&limit=12$searchQs$expandQs",
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-to-video&limit=10$searchQs$expandQs"
                )
                else -> listOf("/api/models?sort=trendingScore&direction=-1&limit=22$searchQs$expandQs")
            }

            val seen = mutableSetOf<String>()
            for (qpath in qpaths) {
                var rawArr: JSONArray? = null
                for (host in listOf("https://huggingface.co", "https://hf-mirror.com")) {
                    try {
                        val rb = Request.Builder()
                            .url("$host$qpath")
                            .header("User-Agent", "EasyColab-Android/2.0")
                            .get()
                        if (tok.isNotEmpty()) {
                            rb.header("Authorization", "Bearer $tok")
                        }
                        apiClient.newCall(rb.build()).execute().use { resp ->
                            if (resp.isSuccessful) {
                                val bodyStr = resp.body?.string() ?: ""
                                if (bodyStr.trim().startsWith("[")) {
                                    rawArr = JSONArray(bodyStr)
                                }
                            }
                        }
                        if (rawArr != null) break
                    } catch (_: Exception) {
                    }
                }
                val arr = rawArr ?: continue
                for (i in 0 until arr.length()) {
                    val item = arr.optJSONObject(i) ?: continue
                    val rid = (item.optStringOrNull("id") ?: item.optStringOrNull("modelId") ?: "").trim()
                    if (!rid.contains('/') || !seen.add(rid)) continue
                    val ridLow = rid.lowercase(Locale.US)
                    val ptag = item.optString("pipeline_tag", "").trim().lowercase(Locale.US)
                    val tags = item.optJSONArray("tags")?.toStringList()?.map { it.lowercase(Locale.US) } ?: emptyList()
                    val isGguf = ridLow.contains("gguf") || tags.contains("gguf")
                    val gatedRaw = item.opt("gated")?.toString()?.lowercase(Locale.US) ?: "false"
                    val isGated = gatedRaw.isNotEmpty() && gatedRaw !in listOf("false", "0", "none", "null")
                    if (sq.isEmpty() && cat == "all" && !isGguf) {
                        if (ptag in UNSUPPORTED_HF_PIPELINE_TAGS) continue
                        if (ptag.isNotEmpty() && ptag !in SUPPORTED_TRENDING_PIPELINE_TAGS) continue
                        if (ptag.isEmpty() && tags.none { it in setOf("transformers", "diffusers", "text-generation") }) continue
                    }
                    val modStr = when {
                        ptag.contains("video") || tags.contains("text-to-video") || tags.contains("image-to-video") -> "video_audio"
                        ptag.contains("text-to-image") || ptag.contains("image-to-image") || (tags.contains("diffusers") && !isGguf) -> "image"
                        else -> "llm_vlm"
                    }
                    val sizing = analyzeHFModelSizingJson(item, rid, isGguf)
                    parsed.add(
                        HFTrendingModelItem(
                            repoId = rid,
                            name = rid.substringAfterLast('/'),
                            pipelineTag = ptag.ifEmpty { if (isGguf) "gguf" else "text-generation" },
                            modality = modStr,
                            isGguf = isGguf,
                            isGated = isGated,
                            suggestedPattern = if (isGguf) "*Q4_K_M*.gguf" else "",
                            likes = item.optInt("likes", 0),
                            downloads = item.optInt("downloads", 0),
                            paramLabel = sizing.paramLabel,
                            estVramGb = sizing.estVramGb,
                            deployStatus = sizing.deployStatus,
                            deployLabelZh = sizing.deployZh,
                            deployLabelEn = sizing.deployEn
                        )
                    )
                    if (parsed.size >= 12) break
                }
                if (parsed.size >= 12) break
            }
            parsed
        }
        if (results.isNotEmpty() || sq.isNotEmpty()) {
            trendingHFModels = results
        }
        isLoadingTrendingHF = false
    }
}

fun StudioViewModel.fetchHFModelDetail(repoIdRaw: String) {
    val cleanId = normalizeHFRepoId(repoIdRaw)
    if (!cleanId.contains('/')) return
    showHFModelDetailDialog = true
    viewModelScope.launch {
        isLoadingHFModelDetail = true
        val tok = hfToken.trim()
        val detail = withContext(Dispatchers.IO) {
            var meta: JSONObject? = null
            for (host in listOf("https://huggingface.co", "https://hf-mirror.com")) {
                try {
                    val rb = Request.Builder()
                        .url("$host/api/models/$cleanId?blobs=true")
                        .header("User-Agent", "EasyColab-Android/2.0")
                        .get()
                    if (tok.isNotEmpty()) rb.header("Authorization", "Bearer $tok")
                    apiClient.newCall(rb.build()).execute().use { resp ->
                        if (resp.isSuccessful) {
                            meta = JSONObject(resp.body?.string() ?: "{}")
                        }
                    }
                    if (meta != null) break
                } catch (_: Exception) {
                }
            }
            val m = meta ?: return@withContext null
            val rid = (m.optStringOrNull("id") ?: m.optStringOrNull("modelId") ?: cleanId).trim()
            val ridLow = rid.lowercase(Locale.US)
            val ptag = m.optString("pipeline_tag", "").trim().lowercase(Locale.US)
            val tags = m.optJSONArray("tags")?.toStringList()?.map { it.lowercase(Locale.US) } ?: emptyList()
            val ggufObj = m.optJSONObject("gguf")
            val isGguf = ridLow.contains("gguf") || tags.contains("gguf") || (ggufObj != null && ggufObj.length() > 0)
            val gatedRaw = m.opt("gated")?.toString()?.lowercase(Locale.US) ?: "false"
            val isGated = gatedRaw.isNotEmpty() && gatedRaw !in listOf("false", "0", "none", "null")
            val modStr = when {
                ptag.contains("video") || tags.contains("text-to-video") || tags.contains("image-to-video") -> "video_audio"
                ptag.contains("text-to-image") || ptag.contains("image-to-image") || (tags.contains("diffusers") && !isGguf) -> "image"
                else -> "llm_vlm"
            }
            val sizing = analyzeHFModelSizingJson(m, rid, isGguf)
            val cardData = m.optJSONObject("cardData")
            val configData = m.optJSONObject("config")
            val lic = cardData?.optString("license", "")?.ifEmpty { "Unspecified" } ?: "Unspecified"
            val baseModel = cardData?.optString("base_model", "") ?: ""
            val archStr = configData?.optJSONArray("architectures")?.optString(0, "")
                ?: ggufObj?.optString("architecture", "")
                ?: configData?.optString("model_type", "")
                ?: ""
            val ctxLen = ggufObj?.optInt("context_length", 0) ?: 0
            val usedStorageGb = kotlin.math.round((m.optDouble("usedStorage", 0.0) / 1_073_741_824.0) * 100.0) / 100.0

            val wfiles = mutableListOf<HFModelWeightFileItem>()
            val sibs = m.optJSONArray("siblings")
            if (sibs != null) {
                for (i in 0 until sibs.length()) {
                    val sib = sibs.optJSONObject(i) ?: continue
                    val fn = sib.optString("rfilename", "").trim()
                    val fl = fn.lowercase(Locale.US)
                    if (!fl.endsWith(".gguf") && !fl.endsWith(".safetensors") && !fl.endsWith(".bin") && !fl.endsWith(".pth")) continue
                    val fBytes = sib.optDouble("size", sib.optJSONObject("lfs")?.optDouble("size", 0.0) ?: 0.0)
                    val sGb = if (fBytes > 0.0) kotlin.math.round((fBytes / 1_073_741_824.0) * 100.0) / 100.0 else 0.0
                    val vNeed = if (sGb > 0.0) kotlin.math.round((sGb * 1.12 + 1.0) * 10.0) / 10.0 else 0.0
                    val (st, zh, en) = when {
                        vNeed <= 0.0 -> Triple("unknown", "体积待测", "Size TBD")
                        vNeed <= 14.5 -> Triple("great", "T4(15G)可跑", "T4 15G Ready")
                        vNeed <= 22.5 -> Triple("good", "L4(24G)可跑", "L4 24G Ready")
                        vNeed <= 39.0 -> Triple("a100", "需A100(40G)", "A100 40G")
                        vNeed <= 78.0 -> Triple("heavy", "需A100(80G)", "A100 80G")
                        else -> Triple("too_large", "超单卡显存", ">80G VRAM")
                    }
                    wfiles.add(HFModelWeightFileItem(fn, sGb, st, zh, en))
                    if (wfiles.size >= 36) break
                }
            }
            var readme = ""
            for (host in listOf("https://huggingface.co", "https://hf-mirror.com")) {
                try {
                    val rb = Request.Builder().url("$host/$rid/raw/main/README.md").get()
                    if (tok.isNotEmpty()) rb.header("Authorization", "Bearer $tok")
                    apiClient.newCall(rb.build()).execute().use { resp ->
                        if (resp.isSuccessful) {
                            var raw = (resp.body?.string() ?: "").take(24000)
                            if (raw.startsWith("---")) {
                                val end = raw.indexOf("\n---", 3)
                                if (end != -1) raw = raw.substring(end + 4)
                            }
                            raw = raw.replace(Regex("<!--[\\s\\S]*?-->"), "")
                                .replace(Regex("<a[^>]*>\\s*<img[^>]*>\\s*</a>", RegexOption.IGNORE_CASE), "")
                                .replace(Regex("<img[^>]*>", RegexOption.IGNORE_CASE), "")
                                .replace(Regex("<h[1-4][^>]*>(.*?)</h[1-4]>", setOf(RegexOption.IGNORE_CASE, RegexOption.DOT_MATCHES_ALL)), "\n### $1\n")
                                .replace(Regex("<[^>]+>"), "")
                                .replace(Regex("\\[!\\[[^\\]]*\\]\\([^\\)]*\\)\\]\\([^\\)]*\\)"), "")
                                .replace(Regex("!\\[[^\\]]*\\]\\([^\\)]*\\)"), "")
                            readme = raw.lines()
                                .map { it.trim() }
                                .filter { it.isNotEmpty() && !it.startsWith("```") && !it.startsWith("|---") && !it.startsWith("| ---") }
                                .joinToString("\n")
                                .take(1200)
                                .replace(Regex("\\[([^\\]]+)\\]\\([^\\)\\n]*$"), "$1")
                        }
                    }
                    if (readme.isNotEmpty()) break
                } catch (_: Exception) {
                }
            }
            HFModelDetailInfo(
                repoId = rid,
                name = rid.substringAfterLast('/'),
                pipelineTag = ptag.ifEmpty { if (isGguf) "gguf" else "text-generation" },
                modality = modStr,
                isGguf = isGguf,
                isGated = isGated,
                license = lic,
                baseModel = baseModel,
                architecture = archStr,
                contextLength = ctxLen,
                likes = m.optInt("likes", 0),
                downloads = m.optInt("downloads", 0),
                usedStorageGb = usedStorageGb,
                paramLabel = sizing.paramLabel,
                deployLabelZh = sizing.deployZh,
                deployLabelEn = sizing.deployEn,
                weightFiles = wfiles,
                readmeExcerpt = readme
            )
        }
        activeHFModelDetail = detail
        isLoadingHFModelDetail = false
    }
}

fun StudioViewModel.registerCustomHFModel(autoDownload: Boolean = false) {
    val repo = normalizeHFRepoId(customRepoInput)
    if (!repo.contains('/') || repo.split('/').size != 2) {
        customModelErrorMessage = L(
            "请输入合法的 HuggingFace 仓库地址（如 unsloth/Qwen3.8-27B-GGUF）",
            "Please enter a valid HuggingFace Repo ID (e.g. unsloth/Qwen3.8-27B-GGUF)"
        )
        return
    }
    customModelErrorMessage = ""
    val inc = customIncludePatternInput.trim()
    val disp = customDisplayNameInput.trim()
    val modPref = customModalityInput

    viewModelScope.launch {
        isRegisteringCustomModel = true
        val base = normalizedBaseURL
        if (isConnected && base.isNotEmpty()) {
            try {
                val body = JSONObject()
                    .put("repo_id", repo)
                    .put("include_pattern", inc)
                    .put("custom_name", disp)
                    .put("display_name", disp)
                    .put("modality", modPref)
                    .put("modality_hint", modPref)
                    .put("hf_token", hfToken.trim())
                val json = postJsonForStatus("$base/minimax_api/custom_model/register", body, timeoutSec = 35L)
                if (json != null) {
                    if (json.optBoolean("action_ok", true) == false) {
                        val srvMsg = json.optString("action_message", "")
                        if (!srvMsg.contains("all_rfilenames")) {
                            isRegisteringCustomModel = false
                            customModelErrorMessage = srvMsg.ifEmpty { L("解析 HuggingFace 仓库失败", "Failed to resolve HuggingFace repo") }
                            return@launch
                        }
                    } else {
                        applyStatusJson(json)
                        json.optJSONObject("registered_model")?.let { reg ->
                            val spec = OpenModelSpec.fromCustomJson(reg)
                            val updated = customModels.toMutableList()
                            val idx = updated.indexOfFirst { it.id == spec.id }
                            if (idx >= 0) updated[idx] = spec else updated.add(spec)
                            customModels = updated
                            savePersistedCustomModels()
                            switchSelectedModel(spec)
                        }
                        json.optStringOrNull("action_message")?.takeIf { it.isNotEmpty() }?.let { statusMessage = stripEmoji(it) }
                        isRegisteringCustomModel = false
                        showAddCustomModelDialog = false
                        customRepoInput = ""
                        customIncludePatternInput = ""
                        customDisplayNameInput = ""
                        if (autoDownload) startRemoteDownloadWeights()
                        return@launch
                    }
                }
            } catch (_: Exception) {
            }
        }

        // Offline / local registration fallback
        val slug = (repo + if (inc.isEmpty()) "" else "_$inc")
            .lowercase(Locale.US)
            .replace(Regex("[^a-z0-9]+"), "_")
            .trim('_')
        val modelId = "custom_" + slug.take(40)
        val resolvedMod = if (modPref == "auto") {
            val lower = "$repo $inc".lowercase(Locale.US)
            when {
                listOf("video", "wan", "ltx", "minimax", "hunyuan").any { lower.contains(it) } -> "video_audio"
                listOf("flux", "image", "sdxl", "z-image").any { lower.contains(it) } -> "image"
                else -> "llm_vlm"
            }
        } else modPref
        val shortName = repo.substringAfterLast('/')
        val finalName = disp.ifEmpty { if (inc.isEmpty()) shortName else "$shortName ($inc)" }
        val archGuess = if (repo.lowercase(Locale.US).contains("gguf") || inc.lowercase(Locale.US).contains(".gguf")) "gguf"
        else if (resolvedMod == "image") "diffusers_image" else "transformers"
        val obj = JSONObject()
            .put("id", modelId)
            .put("name", finalName)
            .put("repo_id", repo)
            .put("include_pattern", inc)
            .put("modality", resolvedMod)
            .put("pipeline_arch", archGuess)
            .put("category", "自定义 HuggingFace 仓库 ($repo)")
            .put("approx_size_gb", 0.0)
            .put("is_custom", true)
        val spec = OpenModelSpec.fromCustomJson(obj)
        val updated = customModels.toMutableList()
        val idx = updated.indexOfFirst { it.id == spec.id }
        if (idx >= 0) updated[idx] = spec else updated.add(spec)
        customModels = updated
        savePersistedCustomModels()
        switchSelectedModel(spec)
        isRegisteringCustomModel = false
        showAddCustomModelDialog = false
        customRepoInput = ""
        customIncludePatternInput = ""
        customDisplayNameInput = ""
        statusMessage = L(
            "已添加自定义模型「$finalName」($repo)，连接 Colab 后即可并发拉取至 Google Drive。",
            "Added custom model '$finalName' ($repo). Connect to Colab to download weights to Google Drive."
        )
    }
}

fun StudioViewModel.removeCustomHFModel(spec: OpenModelSpec) {
    if (!spec.isCustom) return
    customModels = customModels.filter { it.id != spec.id }
    savePersistedCustomModels()
    if (selectedModelId == spec.id) {
        switchSelectedModel(OPEN_MODEL_CATALOG[0])
    }
    val base = normalizedBaseURL
    if (isConnected && base.isNotEmpty()) {
        viewModelScope.launch {
            try {
                val json = postJsonForStatus(
                    "$base/minimax_api/custom_model/remove",
                    JSONObject().put("model_id", spec.id).put("delete_weights", false)
                )
                if (json != null) applyStatusJson(json)
            } catch (_: Exception) {
            }
        }
    }
}


// MARK: - Cloud Hot-Update Manifest & Portable Config Import

internal fun StudioViewModel.applyClientManifestJson(jsonObj: JSONObject, isLiveServer: Boolean = false) {
    val parsed = parseClientManifestJson(jsonObj.toString())
    clientManifest = if (isLiveServer) {
        parsed
    } else {
        parsed.copy(
            activeWorkflows = if (isConnected && comfyActiveWorkflows.isNotEmpty()) comfyActiveWorkflows else parsed.activeWorkflows,
            runtimeVersion = runtimeVersion.ifEmpty { parsed.runtimeVersion },
            runtimeSource = runtimeSource.ifEmpty { parsed.runtimeSource }
        )
    }
    if (parsed.runtimeVersion.isNotEmpty() && (isLiveServer || runtimeVersion.isEmpty())) {
        runtimeVersion = parsed.runtimeVersion
    }
    if (parsed.runtimeSource.isNotEmpty() && (isLiveServer || runtimeSource.isEmpty())) {
        runtimeSource = parsed.runtimeSource
    }
    if (parsed.activeWorkflows.isNotEmpty() && (isLiveServer || comfyActiveWorkflows.isEmpty())) {
        comfyActiveWorkflows = parsed.activeWorkflows
    }
    if (parsed.comfyProfiles.isNotEmpty()) {
        comfyAvailableProfiles = parsed.comfyProfiles
    }
    if (!isLiveServer && parsed.gpuOptions.isNotEmpty()) {
        val recGpu = parsed.gpuOptions.firstOrNull { it.recommended }?.id
        if (!prefs.contains("wakeGPUChoiceV3") && !recGpu.isNullOrEmpty()) {
            updateWakeGPUChoice(recGpu)
        }
    }
    syncGpuPreferencesWithCatalog(reloadFromPrefs = !hasEditedGpuPrefsInSession)
}

fun StudioViewModel.refreshDriveClientManifest(silent: Boolean = false) {
    viewModelScope.launch {
        isRefreshingManifest = true
        try {
            val manifestObj = bridge.fetchDriveClientManifest()
            if (manifestObj != null) {
                applyClientManifestJson(manifestObj, isLiveServer = false)
                if (!silent) {
                    val ver = clientManifest.manifestVersion.ifEmpty { clientManifest.runtimeVersion.ifEmpty { "latest" } }
                    showToast(L("已同步云端热更新清单 ($ver)", "Synced cloud manifest ($ver)"))
                }
            } else if (!silent) {
                showToast(L("未在 Google Drive 找到热更新清单（请先配置独立通道）", "Manifest not found on Google Drive"))
            }
        } catch (e: Exception) {
            if (!silent) {
                showToast(L("同步云端清单失败: ${e.message}", "Manifest sync failed: ${e.message}"))
            }
        } finally {
            isRefreshingManifest = false
        }
    }
}

suspend fun StudioViewModel.fetchRemoteClientManifest() {
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
    try {
        val (code, body) = withContext(Dispatchers.IO) {
            val req = adminRequestBuilder("$base/minimax_api/client_manifest").get().build()
            apiClient.newCall(req).execute().use { resp ->
                resp.code to resp.body?.string().orEmpty()
            }
        }
        if (code == 401 || code == 403) {
            handleAdminAuthFailure(code)
            return
        }
        if (code == 200 && body.isNotBlank()) {
            applyClientManifestJson(JSONObject(body), isLiveServer = true)
        }
    } catch (_: Exception) {
    }
}

fun StudioViewModel.importPortableConfigFromUri(context: Context, uri: Uri?) {
    if (uri == null) return
    viewModelScope.launch {
        try {
            val rawJson = withContext(Dispatchers.IO) {
                context.contentResolver.openInputStream(uri)?.use { stream ->
                    stream.bufferedReader(Charsets.UTF_8).readText()
                }.orEmpty()
            }
            if (rawJson.isBlank()) {
                showToast(L("所选配置文件为空", "Selected config file is empty"))
                return@launch
            }
            applyPortableConfigText(rawJson)
        } catch (e: Exception) {
            val msg = L("导入配置失败: ${e.message}", "Config import failed: ${e.message}")
            statusMessage = msg
            showToast(msg)
        }
    }
}

fun StudioViewModel.importPortableConfigText(rawJson: String) {
    viewModelScope.launch {
        try {
            applyPortableConfigText(rawJson)
        } catch (e: Exception) {
            val msg = L("导入配置失败: ${e.message}", "Config import failed: ${e.message}")
            statusMessage = msg
            showToast(msg)
        }
    }
}

internal suspend fun StudioViewModel.applyPortableConfigText(rawJson: String) {
    val payload = withContext(Dispatchers.IO) {
        bridge.importPortableConfigJson(rawJson)
    }
    if (payload.hfRepo.isNotEmpty()) {
        updateComfyHFModelRepo(payload.hfRepo)
    }
    if (payload.hfToken.isNotEmpty()) {
        updateHfToken(payload.hfToken)
    }
    if (payload.adminPassword.isNotEmpty() && isValidAdminPassword(payload.adminPassword)) {
        updateAdminPassword(payload.adminPassword)
    }
    if (payload.wakeGpu.isNotEmpty()) {
        updateWakeGPUChoice(payload.wakeGpu)
    }
    if (payload.comfyProfile.isNotEmpty()) {
        switchComfyWorkspaceProfile(payload.comfyProfile, silent = true)
    }
    payload.autostartComfy?.let { auto ->
        updateAutoStartComfyOnWake(auto)
        if (auto) {
            allAvailableModels.firstOrNull { it.id == "comfyui_studio" }?.let { comfySpec ->
                switchSelectedModel(comfySpec)
            }
        }
    }
    payload.prewarmModel?.let { updatePrewarmComfyModelsOnStart(it) }
    refreshPortableChannelStatus()
    refreshDriveClientManifest(silent = true)
    val okMsg = L(
        "已导入便携配置：Drive 独立通道=${if (hasDriveDirectChannel) "已就绪" else "未配置"} · HF 镜像=${if (hasHfMirrorChannel) "已就绪" else "未配置"}",
        "Imported portable config: Drive=${if (hasDriveDirectChannel) "Ready" else "None"} · HF=${if (hasHfMirrorChannel) "Ready" else "None"}"
    )
    statusMessage = okMsg
    showToast(L("便携配置导入成功！", "Portable config imported!"))
}

fun StudioViewModel.clearPortableDriveAndHfConfig() {
    bridge.clearImportedDriveAndHfConfig()
    updateHfToken("")
    updateComfyHFModelRepo("")
    refreshPortableChannelStatus()
    showToast(L("已清除导入的云盘与 HF 镜像配置", "Cleared imported Drive & HF config"))
}

// MARK: - Embedded WebView & ComfyUI Cloud Actions

fun StudioViewModel.openEmbeddedComfyCanvas() {
    if (isWorkspaceSwitching) return
    if (isSimpAIProfileSelected) {
        openEmbeddedSimpAIMain()
        return
    }
    val url = comfyPublicURL.trim()
    if (url.isEmpty()) return
    embeddedWebTitle = L("ComfyUI 全屏节点画布", "ComfyUI Fullscreen Canvas")
    embeddedWebUrl = url
}

private fun buildCanvasWorkbenchUrl(baseUrl: String): String {
    val clean = baseUrl.trim().trimEnd('/')
    return if (clean.isEmpty()) "" else "$clean/canvas-workbench/app"
}

fun StudioViewModel.openEmbeddedSimpAIMain() {
    if (isWorkspaceSwitching) return
    val url = comfyPublicURL.trim()
    if (url.isEmpty()) return
    embeddedWebTitle = L("SimpAI 主界面", "SimpAI Studio")
    embeddedWebUrl = url
}

fun StudioViewModel.openEmbeddedSimpAICanvas() {
    if (isWorkspaceSwitching) return
    val url = buildCanvasWorkbenchUrl(comfyPublicURL)
    if (url.isEmpty()) return
    embeddedWebTitle = L("SimpAI 无限画布", "Infinite Canvas")
    embeddedWebUrl = url
}

fun StudioViewModel.openEmbeddedSimpAIComfy() {
    if (isWorkspaceSwitching) return
    val url = simpaiComfyURL.trim()
    if (url.isEmpty()) return
    embeddedWebTitle = L("SimpAI 内置 ComfyUI", "Embedded ComfyUI")
    embeddedWebUrl = url
}

fun StudioViewModel.openEmbeddedForgeNeo() {
    if (isWorkspaceSwitching) return
    val url = forgeNeoURL.trim()
    if (url.isEmpty()) return
    embeddedWebTitle = "Forge Neo"
    embeddedWebUrl = url
}

fun StudioViewModel.openEmbeddedFullWebPanel() {
    val url = normalizedBaseURL
    if (url.isEmpty()) return
    embeddedWebTitle = L("EasyColab 云端完整面板", "EasyColab Full Cloud Panel")
    embeddedWebUrl = url
}

fun StudioViewModel.openEmbeddedQuickFolder(rootKey: String, titleZh: String, titleEn: String) {
    val cleanComfyPub = comfyPublicURL.trim().trimEnd('/')
    val base = if (comfyRunning && cleanComfyPub.startsWith("https://", ignoreCase = true)) {
        cleanComfyPub
    } else {
        normalizedBaseURL.ifBlank { if (comfyRunning) cleanComfyPub else "" }.trim().trimEnd('/')
    }
    if (!isConnected || !base.startsWith("https://", ignoreCase = true)) {
        val msg = if (isConnected) {
            L("公网隧道尚未就绪，请稍候再打开快速文件夹", "Tunnel URL is not ready yet; wait before opening Quick Folders.")
        } else {
            L("请先唤醒或连接云端实例后再打开快速文件夹", "Please connect to a cloud GPU runtime before opening Quick Folders.")
        }
        comfyStatusMessage = msg
        statusMessage = msg
        return
    }
    val encodedRoot = URLEncoder.encode(rootKey, "UTF-8")
    embeddedWebTitle = L("快速文件夹 · $titleZh", "Quick Folder · $titleEn")
    embeddedWebUrl = "$base/easycolab_files/?root=$encodedRoot"
}

fun StudioViewModel.closeEmbeddedWebCanvas() {
    embeddedWebUrl = null
}

fun StudioViewModel.openComfyCanvas(context: Context) {
    if (comfyPublicURL.isNotBlank()) {
        openExternalOrCustomTab(context, comfyPublicURL)
    }
}

fun StudioViewModel.openExternalSimpAICanvas(context: Context) {
    val url = buildCanvasWorkbenchUrl(comfyPublicURL)
    if (url.isNotBlank()) {
        openExternalOrCustomTab(context, url)
    }
}

fun StudioViewModel.openExternalSimpAIComfy(context: Context) {
    if (simpaiComfyURL.isNotBlank()) {
        openExternalOrCustomTab(context, simpaiComfyURL)
    }
}

fun StudioViewModel.openExternalForgeNeo(context: Context) {
    if (forgeNeoURL.isNotBlank()) {
        openExternalOrCustomTab(context, forgeNeoURL)
    }
}

internal fun StudioViewModel.clearComfyWorkspaceRuntimeStateForTransition() {
    val cleared = clearRuntimeForWorkspaceTransition(snapshotWorkspaceClientState())
    applyWorkspaceClientState(cleared)
}

internal suspend fun StudioViewModel.fetchStatusJsonOnce(base: String, timeoutSec: Long = 20L): JSONObject? {
    return withContext(Dispatchers.IO) {
        try {
            val client = apiClient.newBuilder()
                .readTimeout(timeoutSec.coerceAtLeast(5L), TimeUnit.SECONDS)
                .build()
            val req = adminRequestBuilder("$base/minimax_api/status?model_id=$selectedModelId")
                .get()
                .build()
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@withContext null
                val body = resp.body?.string().orEmpty()
                if (body.isBlank()) null else JSONObject(body)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }
}

internal suspend fun StudioViewModel.reconcileRemoteProfileAfterSwitchError(
    base: String,
    requestedProfile: String,
    previousProfile: String,
    requestedLabel: String,
    previousLabel: String,
    errorSummary: String,
    switchGen: Int,
    silent: Boolean
) {
    if (!silent) {
        val checkMsg = L(
            "切换请求超时或网络波动，正在向云端核对实际工作区状态...",
            "Switch request timed out or dropped; reconciling remote workspace state..."
        )
        statusMessage = checkMsg
        comfyStatusMessage = checkMsg
    }

    var reconciledJson: JSONObject? = null
    var reconciledSnap: RemoteComfyStatusSnapshot? = null
    for (attempt in 0 until 8) {
        if (normalizedBaseURL != base || localSwitchGeneration != switchGen) return
        val statusJson = fetchStatusJsonOnce(base, timeoutSec = 20L)
        if (normalizedBaseURL != base || localSwitchGeneration != switchGen) return
        if (statusJson != null) {
            val snap = parseRemoteComfyStatusSnapshot(statusJson)
            if (snap != null) {
                reconciledJson = statusJson
                reconciledSnap = snap
                if (!snap.isSwitching) {
                    break
                }
            }
        }
        if (attempt < 7) {
            delay(2000)
        }
    }

    if (normalizedBaseURL != base || localSwitchGeneration != switchGen) return

    if (reconciledJson != null && reconciledSnap != null) {
        val actualProfile = reconciledSnap.activeProfile ?: previousProfile
        isSwitchingComfyProfile = false
        switchingTargetProfile = null
        if (actualProfile == requestedProfile) {
            comfyWorkspaceProfile = requestedProfile
            prefs.edit().putString("comfyWorkspaceProfileV1", requestedProfile).apply()
            remotePrewarmGroupsSynced = false
            applyStatusJson(reconciledJson)
            fetchRemoteClientManifest()
            if (!silent) {
                val okMsg = L("云端已切换至 $requestedLabel 工作区", "Switched remote workspace to $requestedLabel")
                statusMessage = okMsg
                comfyStatusMessage = okMsg
                showToast(okMsg)
            }
        } else {
            comfyWorkspaceProfile = actualProfile
            prefs.edit().putString("comfyWorkspaceProfileV1", actualProfile).apply()
            applyStatusJson(reconciledJson)
            val actualLabel = availableComfyProfiles.firstOrNull { it.id == actualProfile }?.localizedTitle ?: previousLabel
            if (!silent) {
                val errMsg = L(
                    "切换至 $requestedLabel 未完成 ($errorSummary)，当前仍为 $actualLabel",
                    "Switch to $requestedLabel did not complete ($errorSummary); staying on $actualLabel"
                )
                statusMessage = errMsg
                comfyStatusMessage = errMsg
                showToast(errMsg)
            }
        }
    } else {
        comfyWorkspaceProfile = previousProfile
        remoteComfyProfileSynced = true
        if (!silent) {
            val errMsg = L(
                "切换至 $requestedLabel 失败 ($errorSummary)，请检查云端连接后重试",
                "Failed to switch to $requestedLabel ($errorSummary); check connection and retry"
            )
            statusMessage = errMsg
            comfyStatusMessage = errMsg
            showToast(errMsg)
        }
    }
}

fun StudioViewModel.switchComfyWorkspaceProfile(profile: String, silent: Boolean = false) {
    if (isWorkspaceSwitching || isStoppingComfyUI) return
    val normalized = normalizeComfyProfileId(profile)
    val prevProfile = normalizeComfyProfileId(comfyWorkspaceProfile)
    val prevPersistRoot = comfyPersistRoot

    fun defaultPersistRootFor(id: String): String {
        val dir = availableComfyProfiles.firstOrNull { it.id == id }?.persistDir
            ?: defaultComfyPersistDir(id)
        return "/content/drive/MyDrive/$dir"
    }

    if (!isConnected) {
        comfyWorkspaceProfile = normalized
        prefs.edit().putString("comfyWorkspaceProfileV1", normalized).apply()
        comfyPersistRoot = defaultPersistRootFor(normalized)
        localStartGeneration += 1
        pendingStartTargetProfile = null
        pendingStartRequestedAtMs = 0L
        pendingStartBaseSwitchSeq = 0
        pendingStartAwaitingServerAck = false
        remoteComfyProfileSynced = false
        remotePrewarmGroupsSynced = false
        if (prevProfile != normalized) {
            closeAndClearEmbeddedWebView()
        }
        return
    }

    val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
    val label = availableComfyProfiles.firstOrNull { it.id == normalized }?.localizedTitle ?: normalized
    val prevLabel = availableComfyProfiles.firstOrNull { it.id == prevProfile }?.localizedTitle ?: prevProfile

    // Acquire lock synchronously on Main BEFORE launching coroutine, clear dying workspace state & WebView,
    // and DO NOT prematurely flip comfyWorkspaceProfile until backend confirms.
    localSwitchGeneration += 1
    localStartGeneration += 1
    val mySwitchGen = localSwitchGeneration
    isSwitchingComfyProfile = true
    switchingTargetProfile = normalized
    pendingStartTargetProfile = null
    pendingStartRequestedAtMs = 0L
    pendingStartBaseSwitchSeq = 0
    pendingStartAwaitingServerAck = false
    lastComfyProfileSyncAttemptMs = System.currentTimeMillis()
    clearComfyWorkspaceRuntimeStateForTransition()
    closeAndClearEmbeddedWebView()

    if (!silent) {
        val tip = when (normalized) {
            "simpai" -> L("正在切换至 SimpAI 全能工作台...", "Switching to SimpAI Studio workspace...")
            "allinone" -> L("正在切换至全能整合工作区...", "Switching to All-in-One workspace...")
            else -> L("正在切换至 $label 独立工作区...", "Switching to $label workspace...")
        }
        statusMessage = tip
        comfyStatusMessage = tip
    }

    viewModelScope.launch {
        try {
            val res = postJsonForStatusDetailed(
                url = "$base/minimax_api/comfyui/profile",
                bodyObj = JSONObject().put("profile", normalized),
                timeoutSec = resolveProfileSwitchTimeoutSec(),
                alsoUpdateComfyOnAuthFail = true
            )
            if (normalizedBaseURL != base || localSwitchGeneration != mySwitchGen) return@launch

            if (res.authFailed) {
                comfyWorkspaceProfile = prevProfile
                comfyPersistRoot = prevPersistRoot
                remoteComfyProfileSynced = true
                if (!silent) {
                    showToast(L("鉴权失败 (HTTP ${res.httpCode})，请核对管理密码", "Auth failed (HTTP ${res.httpCode})"))
                }
                return@launch
            }

            if (res.isHttpSuccess) {
                val json = res.json!!
                if (json.optBoolean("action_ok", true) == false) {
                    comfyWorkspaceProfile = prevProfile
                    comfyPersistRoot = prevPersistRoot
                    isSwitchingComfyProfile = false
                    switchingTargetProfile = null
                    applyStatusJson(json)
                    val rawErr = json.optString("action_message", "").trim()
                    val err = if (rawErr.isNotEmpty()) localizeServerText(stripEmoji(rawErr))
                    else L("切换工作区失败", "Failed to switch workspace")
                    if (!silent) {
                        statusMessage = err
                        comfyStatusMessage = err
                        showToast(err)
                    }
                    return@launch
                }

                // Handle optional asynchronous backend switching flag gracefully
                val snap = parseRemoteComfyStatusSnapshot(json)
                if (snap?.isSwitching == true) {
                    var latestJson = json
                    var latestSnap: RemoteComfyStatusSnapshot? = snap
                    for (attempt in 0 until 45) {
                        delay(2000)
                        if (normalizedBaseURL != base || localSwitchGeneration != mySwitchGen) return@launch
                        val polled = fetchStatusJsonOnce(base, timeoutSec = 20L) ?: continue
                        if (normalizedBaseURL != base || localSwitchGeneration != mySwitchGen) return@launch
                        latestJson = polled
                        val polledSnap = parseRemoteComfyStatusSnapshot(polled)
                        if (polledSnap != null) {
                            latestSnap = polledSnap
                            if (!polledSnap.isSwitching) {
                                break
                            }
                        }
                    }
                    if (normalizedBaseURL != base || localSwitchGeneration != mySwitchGen) return@launch
                    val outcome = evaluateAsyncProfileSwitchPollOutcome(
                        finalSnapshot = latestSnap,
                        requestedProfile = normalized,
                        previousProfile = prevProfile
                    )
                    when (outcome.status) {
                        AsyncSwitchPollStatus.STILL_SWITCHING_TIMEOUT -> {
                            isSwitchingComfyProfile = false
                            switchingTargetProfile = null
                            applyStatusJson(latestJson)
                            if (!silent) {
                                val timeoutMsg = L(
                                    "云端工作区仍在切换至 $label（等待超时），请稍候查看状态或日志",
                                    "Remote workspace is still switching to $label (poll timed out); check status or logs"
                                )
                                statusMessage = timeoutMsg
                                comfyStatusMessage = timeoutMsg
                                showToast(timeoutMsg)
                            }
                        }
                        AsyncSwitchPollStatus.CONFIRMED_TARGET -> {
                            val confirmed = outcome.resolvedProfile
                            comfyWorkspaceProfile = confirmed
                            prefs.edit().putString("comfyWorkspaceProfileV1", confirmed).apply()
                            comfyPersistRoot = latestSnap?.persistRoot ?: defaultPersistRootFor(confirmed)
                            remoteComfyProfileSynced = true
                            remotePrewarmGroupsSynced = false
                            isSwitchingComfyProfile = false
                            switchingTargetProfile = null
                            applyStatusJson(latestJson)
                            fetchRemoteClientManifest()
                            if (!silent) {
                                val doneMsg = L("已切换至 $label 工作区", "Switched to $label workspace")
                                statusMessage = doneMsg
                                comfyStatusMessage = doneMsg
                                showToast(doneMsg)
                            }
                        }
                        AsyncSwitchPollStatus.MISMATCHED_PROFILE -> {
                            val actual = outcome.resolvedProfile
                            comfyWorkspaceProfile = actual
                            prefs.edit().putString("comfyWorkspaceProfileV1", actual).apply()
                            comfyPersistRoot = latestSnap?.persistRoot ?: defaultPersistRootFor(actual)
                            remoteComfyProfileSynced = true
                            isSwitchingComfyProfile = false
                            switchingTargetProfile = null
                            applyStatusJson(latestJson)
                            val actualLabel = availableComfyProfiles.firstOrNull { it.id == actual }?.localizedTitle ?: prevLabel
                            if (!silent) {
                                val errMsg = L(
                                    "切换至 $label 未生效，云端当前仍为 $actualLabel",
                                    "Switch to $label did not take effect; remote workspace remains on $actualLabel"
                                )
                                statusMessage = errMsg
                                comfyStatusMessage = errMsg
                                showToast(errMsg)
                            }
                        }
                    }
                    return@launch
                }

                val confirmed = snap?.activeProfile
                    ?: json.optString("active_profile", "").takeIf { it.isNotBlank() }?.let(::normalizeComfyProfileId)
                    ?: normalized
                comfyWorkspaceProfile = confirmed
                prefs.edit().putString("comfyWorkspaceProfileV1", confirmed).apply()
                comfyPersistRoot = snap?.persistRoot ?: defaultPersistRootFor(confirmed)
                remoteComfyProfileSynced = true
                remotePrewarmGroupsSynced = false
                isSwitchingComfyProfile = false
                switchingTargetProfile = null
                applyStatusJson(json)
                fetchRemoteClientManifest()
                val rawMsg = json.optString("action_message", "").trim()
                if (!silent) {
                    val doneMsg = if (rawMsg.isNotEmpty()) {
                        localizeServerText(stripEmoji(rawMsg))
                    } else if (confirmed == normalized) {
                        L("已切换至 $label 工作区", "Switched to $label workspace")
                    } else {
                        val actualLabel = availableComfyProfiles.firstOrNull { it.id == confirmed }?.localizedTitle ?: prevLabel
                        L(
                            "切换至 $label 未生效，云端当前仍为 $actualLabel",
                            "Switch to $label did not take effect; remote workspace remains on $actualLabel"
                        )
                    }
                    statusMessage = doneMsg
                    comfyStatusMessage = doneMsg
                    showToast(doneMsg)
                }
            } else if (isTransientSwitchFailure(res)) {
                reconcileRemoteProfileAfterSwitchError(
                    base = base,
                    requestedProfile = normalized,
                    previousProfile = prevProfile,
                    requestedLabel = label,
                    previousLabel = prevLabel,
                    errorSummary = res.errorMessage,
                    switchGen = mySwitchGen,
                    silent = silent
                )
            } else {
                comfyWorkspaceProfile = prevProfile
                comfyPersistRoot = prevPersistRoot
                remoteComfyProfileSynced = true
                isSwitchingComfyProfile = false
                switchingTargetProfile = null
                if (!silent) {
                    val err = L(
                        "切换工作区失败 (${res.errorMessage})",
                        "Failed to switch workspace (${res.errorMessage})"
                    )
                    statusMessage = err
                    comfyStatusMessage = err
                    showToast(err)
                }
                checkColabStatus(silent = true)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (normalizedBaseURL != base || localSwitchGeneration != mySwitchGen) return@launch
            reconcileRemoteProfileAfterSwitchError(
                base = base,
                requestedProfile = normalized,
                previousProfile = prevProfile,
                requestedLabel = label,
                previousLabel = prevLabel,
                errorSummary = e.message ?: e.javaClass.simpleName,
                switchGen = mySwitchGen,
                silent = silent
            )
        } finally {
            if (localSwitchGeneration == mySwitchGen) {
                isSwitchingComfyProfile = false
                switchingTargetProfile = null
            }
        }
    }
}

fun StudioViewModel.startRemoteComfyUI(forceRestart: Boolean = false) {
    if (comfyStarting || isWorkspaceSwitching || isStoppingComfyUI) return
    val base = normalizedBaseURL
    if (!isConnected || base.isEmpty()) {
        statusMessage = L("请先唤醒或连接云端实例后再启动 ComfyUI。", "Please connect to a cloud GPU runtime first.")
        return
    }
    val targetProfile = normalizeComfyProfileId(comfyWorkspaceProfile)

    // Acquire re-entry lock & track targetProfile synchronously on Main before launching coroutine
    localStartGeneration += 1
    val myStartGen = localStartGeneration
    val startBaseSeq = remoteSwitchSeq
    val clearPendingStartState = {
        pendingStartTargetProfile = null
        pendingStartRequestedAtMs = 0L
        pendingStartBaseSwitchSeq = 0
        pendingStartAwaitingServerAck = false
    }
    comfyStarting = true
    comfyProgress = 0.05f
    if (forceRestart) {
        clearComfyWorkspaceRuntimeStateForTransition()
        comfyStarting = true
        comfyProgress = 0.05f
        closeAndClearEmbeddedWebView()
    }
    pendingStartTargetProfile = targetProfile
    pendingStartRequestedAtMs = System.currentTimeMillis()
    pendingStartBaseSwitchSeq = startBaseSeq
    pendingStartAwaitingServerAck = true
    val bootTip = if (targetProfile == "simpai") {
        L("正在部署云端 SimpAI 全能工作台并恢复云盘状态...", "Deploying cloud SimpAI Studio & restoring Drive state...")
    } else {
        L("正在部署云端 ComfyUI 并挂载 Google Drive 持久化...", "Deploying cloud ComfyUI & mounting Google Drive...")
    }
    statusMessage = bootTip
    comfyStatusMessage = bootTip

    viewModelScope.launch {
        try {
            val payload = JSONObject()
                .put("unload_existing", comfyUnloadOthersOnStart)
                .put("force_restart", forceRestart)
                .put("profile", targetProfile)
                .put("prewarm_model", prewarmComfyModelsOnStart)
                .put("hf_token", hfToken.trim())
                .put("hf_repo", comfyHFModelRepo.trim())
            if (targetProfile == "allinone") {
                payload.put("prewarm_groups", JSONArray(normalizeAllInOnePrewarmGroups(allInOnePrewarmGroups)))
            }
            val res = postJsonForStatusDetailed(
                url = "$base/minimax_api/comfyui/start",
                bodyObj = payload,
                timeoutSec = COMFY_START_TIMEOUT_SEC,
                alsoUpdateComfyOnAuthFail = true
            )
            if (normalizedBaseURL != base || localStartGeneration != myStartGen) return@launch
            if (!res.isHttpSuccess) {
                comfyStarting = false
                clearPendingStartState()
                if (!res.authFailed) {
                    val err = L(
                        "启动工作台失败 (${res.errorMessage})",
                        "Failed to start workspace (${res.errorMessage})"
                    )
                    comfyStatusMessage = err
                    statusMessage = err
                    showToast(err)
                }
                return@launch
            }
            val json = res.json!!
            if (json.optBoolean("action_ok", true) == false) {
                comfyStarting = false
                clearPendingStartState()
                val rawErr = json.optString("action_message", "").trim()
                val err = if (rawErr.isNotEmpty()) localizeServerText(stripEmoji(rawErr))
                else L("启动工作台请求被拒绝", "Workspace start request rejected")
                comfyStatusMessage = err
                statusMessage = err
                showToast(err)
                return@launch
            }
            pendingStartAwaitingServerAck = false
            val initialSnap = parseRemoteComfyStatusSnapshot(json)
            val sawInitialStarting = initialSnap != null &&
                (initialSnap.isStarting || initialSnap.isRunning || initialSnap.isSwitching)
            applyStatusJson(json)
            if (!sawInitialStarting && !comfyRunning && !remoteIsSwitching) {
                comfyStarting = true
                if (pendingStartTargetProfile == null) {
                    pendingStartTargetProfile = targetProfile
                    pendingStartRequestedAtMs = System.currentTimeMillis()
                }
            }
            val maxPolls = resolveWorkspacePollMaxAttempts(targetProfile)
            for (i in 0 until maxPolls) {
                delay(1500)
                if (localStartGeneration != myStartGen) return@launch
                if (!isConnected || normalizedBaseURL != base) {
                    if (normalizedBaseURL == base) {
                        comfyStarting = false
                        clearPendingStartState()
                    }
                    return@launch
                }
                if (shouldAbortStartPollForSwitch(
                        isLocalSwitching = isSwitchingComfyProfile,
                        remoteIsSwitching = remoteIsSwitching,
                        remoteTargetProfile = remoteTargetProfile,
                        currentProfile = comfyWorkspaceProfile,
                        targetProfile = targetProfile
                    )
                ) {
                    if (pendingStartTargetProfile == targetProfile) {
                        clearPendingStartState()
                    }
                    return@launch
                }
                checkColabStatus(silent = true)
                if (normalizedBaseURL != base || localStartGeneration != myStartGen) return@launch
                if (shouldAbortStartPollForSwitch(
                        isLocalSwitching = isSwitchingComfyProfile,
                        remoteIsSwitching = remoteIsSwitching,
                        remoteTargetProfile = remoteTargetProfile,
                        currentProfile = comfyWorkspaceProfile,
                        targetProfile = targetProfile
                    )
                ) {
                    if (pendingStartTargetProfile == targetProfile) {
                        clearPendingStartState()
                    }
                    return@launch
                }
                statusMessage = localizeServerText(comfyStatusMessage)
                if (comfyRunning && comfyPublicURL.isNotEmpty() && !comfyStarting && !remoteIsSwitching) {
                    clearPendingStartState()
                    val readyMsg = if (targetProfile == "simpai") {
                        L("SimpAI 全能工作台已就绪！", "SimpAI Studio Ready!")
                    } else {
                        L("ComfyUI 画布已就绪！", "ComfyUI Canvas Ready!")
                    }
                    showToast(readyMsg)
                    return@launch
                }
                if (!comfyStarting && !comfyRunning && !remoteIsSwitching && (sawInitialStarting || i >= 2)) {
                    clearPendingStartState()
                    return@launch
                }
            }
            if (normalizedBaseURL == base && localStartGeneration == myStartGen && (comfyStarting || remoteIsSwitching) &&
                !shouldAbortStartPollForSwitch(
                    isLocalSwitching = isSwitchingComfyProfile,
                    remoteIsSwitching = remoteIsSwitching,
                    remoteTargetProfile = remoteTargetProfile,
                    currentProfile = comfyWorkspaceProfile,
                    targetProfile = targetProfile
                )
            ) {
                comfyStarting = false
                clearPendingStartState()
                val timeoutMsg = L(
                    "等待工作台启动超时，请查看云端状态或运行日志。",
                    "Timed out waiting for workspace to start. Check runtime status or logs."
                )
                comfyStatusMessage = timeoutMsg
                statusMessage = timeoutMsg
                showToast(timeoutMsg)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (normalizedBaseURL != base || localStartGeneration != myStartGen) return@launch
            comfyStarting = false
            clearPendingStartState()
            val err = L("启动工作台失败: ${e.message}", "Failed to start workspace: ${e.message}")
            comfyStatusMessage = err
            statusMessage = err
            showToast(err)
        } finally {
            if (localStartGeneration == myStartGen && pendingStartTargetProfile == targetProfile && !comfyStarting && !remoteIsSwitching) {
                clearPendingStartState()
            }
        }
    }
}

internal suspend fun StudioViewModel.awaitAutostartReadinessAfterWake(
    base: String,
    requestedProfile: String,
    allowFallbackStart: Boolean
) {
    val normTarget = normalizeComfyProfileId(requestedProfile)
    if (!isConnected || normalizedBaseURL != base) return
    if (shouldAbortStartPollForSwitch(
            isLocalSwitching = isSwitchingComfyProfile,
            remoteIsSwitching = remoteIsSwitching,
            remoteTargetProfile = remoteTargetProfile,
            currentProfile = comfyWorkspaceProfile,
            targetProfile = normTarget
        )
    ) {
        return
    }

    if (comfyRunning && comfyPublicURL.isNotEmpty() && !comfyStarting && !remoteIsSwitching) {
        val readyMsg = if (normTarget == "simpai") {
            L("SimpAI 全能工作台已开机自启就绪！", "SimpAI Studio auto-started & ready!")
        } else {
            L("ComfyUI 画布已开机自启就绪！", "ComfyUI canvas auto-started & ready!")
        }
        statusMessage = readyMsg
        showToast(readyMsg)
        return
    }

    if (!comfyRunning && !comfyStarting && !remoteIsSwitching) {
        if (allowFallbackStart && shouldTriggerFallbackAutostartAfterWake(
                isRunning = comfyRunning,
                isStarting = comfyStarting,
                isSwitching = isWorkspaceSwitching,
                progress = comfyProgress,
                statusMessage = comfyStatusMessage
            )
        ) {
            startRemoteComfyUI(forceRestart = false)
        }
        return
    }

    val maxPolls = resolveWorkspacePollMaxAttempts(normTarget)
    for (i in 0 until maxPolls) {
        delay(1500)
        if (!isConnected || normalizedBaseURL != base) return
        if (shouldAbortStartPollForSwitch(
                isLocalSwitching = isSwitchingComfyProfile,
                remoteIsSwitching = remoteIsSwitching,
                remoteTargetProfile = remoteTargetProfile,
                currentProfile = comfyWorkspaceProfile,
                targetProfile = normTarget
            )
        ) {
            return
        }
        checkColabStatus(silent = true)
        if (normalizedBaseURL != base) return
        if (shouldAbortStartPollForSwitch(
                isLocalSwitching = isSwitchingComfyProfile,
                remoteIsSwitching = remoteIsSwitching,
                remoteTargetProfile = remoteTargetProfile,
                currentProfile = comfyWorkspaceProfile,
                targetProfile = normTarget
            )
        ) {
            return
        }
        statusMessage = localizeServerText(comfyStatusMessage)
        if (comfyRunning && comfyPublicURL.isNotEmpty() && !comfyStarting && !remoteIsSwitching) {
            val readyMsg = if (normTarget == "simpai") {
                L("SimpAI 全能工作台已开机自启就绪！", "SimpAI Studio auto-started & ready!")
            } else {
                L("ComfyUI 画布已开机自启就绪！", "ComfyUI canvas auto-started & ready!")
            }
            statusMessage = readyMsg
            showToast(readyMsg)
            return
        }
        if (!comfyStarting && !comfyRunning && !remoteIsSwitching) {
            return
        }
    }
}

fun StudioViewModel.triggerComfyPrewarmNow() {
    if (isTriggeringComfyPrewarm) return
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: run {
        val msg = L("请先连接云端实例后再预热模型。", "Please connect to a cloud instance before prewarming models.")
        statusMessage = msg
        comfyPrewarmMessage = msg
        return
    }
    val targetProfile = normalizeComfyProfileId(comfyWorkspaceProfile)
    val selectedGroups = normalizeAllInOnePrewarmGroups(allInOnePrewarmGroups)
    if (targetProfile == "allinone" && selectedGroups.isEmpty()) {
        val err = L("请至少勾选一个要预热的模型", "Please select at least one model group to prewarm")
        statusMessage = err
        comfyPrewarmMessage = err
        comfyPrewarmState = "error"
        showToast(err)
        return
    }

    viewModelScope.launch {
        isTriggeringComfyPrewarm = true
        val tip = L("正在触发所选模型预热并同步默认工作流...", "Triggering model prewarm & updating default workflow...")
        statusMessage = tip
        comfyPrewarmMessage = tip
        comfyPrewarmState = "warming"
        try {
            val payload = JSONObject()
                .put("profile", targetProfile)
                .put("force", true)
                .put("update_default_workflow", true)
                .put("hf_token", hfToken.trim())
                .put("hf_repo", comfyHFModelRepo.trim())
            if (targetProfile == "allinone") {
                payload.put("prewarm_groups", JSONArray(selectedGroups))
            }
            val json = postJsonForStatus("$base/minimax_api/comfyui/prewarm", payload, timeoutSec = 30L)
            if (json != null) {
                applyStatusJson(json)
                val am = json.optString("action_message", "").trim()
                if (json.optBoolean("action_ok", true) == false) {
                    val err = if (am.isNotEmpty()) localizeServerText(stripEmoji(am))
                    else L("触发模型预热失败", "Failed to trigger model prewarm")
                    comfyPrewarmState = "error"
                    comfyPrewarmMessage = err
                    statusMessage = err
                    showToast(err)
                } else if (am.isNotEmpty()) {
                    val msg = localizeServerText(stripEmoji(am))
                    statusMessage = msg
                    if (comfyPrewarmMessage.isEmpty()) comfyPrewarmMessage = msg
                    showToast(msg)
                }
            } else {
                comfyPrewarmState = "error"
                val err = L("触发模型预热请求失败", "Failed to trigger model prewarm")
                comfyPrewarmMessage = err
                statusMessage = err
            }
        } catch (e: Exception) {
            comfyPrewarmState = "error"
            val err = L("触发模型预热失败: ${e.message}", "Failed to trigger model prewarm: ${e.message}")
            comfyPrewarmMessage = err
            statusMessage = err
        } finally {
            isTriggeringComfyPrewarm = false
        }
    }
}

fun StudioViewModel.freeRemoteComfyUIVRAM() {
    if (isFreeingComfyVRAM) return
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
    viewModelScope.launch {
        isFreeingComfyVRAM = true
        statusMessage = L("正在释放 ComfyUI 驻留模型与显存缓存...", "Freeing ComfyUI resident models & VRAM cache...")
        try {
            val json = postJsonForStatus("$base/minimax_api/comfyui/free_vram", JSONObject(), timeoutSec = 25L)
            if (json != null) {
                applyStatusJson(json)
                val am = json.optString("action_message", "")
                val msg = if (am.isNotEmpty()) localizeServerText(stripEmoji(am))
                else L("已释放 ComfyUI 显存缓存", "Freed ComfyUI VRAM cache")
                statusMessage = msg
                comfyStatusMessage = msg
                showToast(msg)
            }
        } catch (e: Exception) {
            statusMessage = L("释放 ComfyUI 显存失败: ${e.message}", "Failed to free ComfyUI VRAM: ${e.message}")
        } finally {
            isFreeingComfyVRAM = false
        }
    }
}

fun StudioViewModel.buildComfyRuntimeCache(force: Boolean = false) {
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
    if (comfyIsBuildingCache) return
    viewModelScope.launch {
        comfyIsBuildingCache = true
        val targetProf = normalizeComfyProfileId(comfyWorkspaceProfile)
        val initMsg = L("正在后台构建极速缓存快照...", "Building runtime snapshot cache in background...")
        comfyCacheBuildMessage = initMsg
        statusMessage = initMsg
        try {
            val payload = JSONObject()
                .put("profile", targetProf)
                .put("force", force)
            val startRes = postJsonForStatus("$base/minimax_api/comfyui/build_runtime_cache", payload, timeoutSec = 30L)
            if (startRes == null) {
                comfyIsBuildingCache = false
                return@launch
            }
            if (startRes.optBoolean("ok", true) == false) {
                comfyIsBuildingCache = false
                val err = startRes.optString("error", L("构建极速缓存请求失败", "Cache build request failed"))
                comfyCacheBuildMessage = err
                statusMessage = err
                return@launch
            }

            for (i in 0 until 240) {
                delay(1500)
                if (!isConnected) {
                    comfyIsBuildingCache = false
                    break
                }
                val (code, body) = withContext(Dispatchers.IO) {
                    val req = adminRequestBuilder("$base/minimax_api/comfyui/build_runtime_cache/status").get().build()
                    apiClient.newCall(req).execute().use { resp ->
                        resp.code to resp.body?.string().orEmpty()
                    }
                }
                if (code == 401 || code == 403) {
                    comfyIsBuildingCache = false
                    handleAdminAuthFailure(code, alsoUpdateComfy = true)
                    break
                }
                if (code == 200 && body.isNotBlank()) {
                    val st = JSONObject(body)
                    val building = st.optBoolean("is_building_cache", false)
                    val errStr = st.optString("cache_build_error", "").trim()
                    val msgStr = localizeServerText(stripEmoji(st.optString("status_message", "")))
                    if (msgStr.isNotEmpty()) {
                        comfyCacheBuildMessage = msgStr
                        statusMessage = msgStr
                    }
                    if (!building) {
                        comfyIsBuildingCache = false
                        if (errStr.isNotEmpty()) {
                            comfyCacheBuildMessage = errStr
                            statusMessage = errStr
                            showToast(L("极速缓存构建失败: $errStr", "Cache build failed: $errStr"))
                        } else {
                            val okTip = msgStr.ifEmpty { L("极速缓存快照已构建完成！", "Runtime cache snapshot built!") }
                            comfyCacheBuildMessage = okTip
                            showToast(okTip)
                        }
                        checkColabStatus(silent = true)
                        break
                    }
                }
            }
        } catch (e: Exception) {
            comfyIsBuildingCache = false
            val err = L("构建极速缓存失败: ${e.message}", "Cache build error: ${e.message}")
            comfyCacheBuildMessage = err
            statusMessage = err
        }
    }
}

fun StudioViewModel.stopRemoteComfyUI() {
    if (isStoppingComfyUI || isWorkspaceSwitching) return
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
    localStopGeneration += 1
    localStartGeneration += 1
    val myStopGen = localStopGeneration
    isStoppingComfyUI = true
    pendingStartTargetProfile = null
    pendingStartRequestedAtMs = 0L
    pendingStartBaseSwitchSeq = 0
    pendingStartAwaitingServerAck = false
    closeAndClearEmbeddedWebView()
    val stopTip = if (isSimpAIProfileSelected) {
        L("正在同步 SimpAI 状态至云盘并停止工作台...", "Syncing SimpAI state to Drive & stopping workspace...")
    } else {
        L("正在同步节点与工作流至云盘并停止 ComfyUI...", "Syncing nodes & workflows to Drive & stopping ComfyUI...")
    }
    statusMessage = stopTip
    comfyStatusMessage = stopTip

    viewModelScope.launch {
        try {
            val res = postJsonForStatusDetailed(
                url = "$base/minimax_api/comfyui/stop",
                bodyObj = JSONObject(),
                timeoutSec = resolveStopComfyTimeoutSec(),
                alsoUpdateComfyOnAuthFail = true
            )
            if (normalizedBaseURL != base || localStopGeneration != myStopGen) return@launch
            if (res.isHttpSuccess) {
                applyStatusJson(res.json!!)
                val doneMsg = comfyStatusMessage.ifBlank {
                    if (isSimpAIProfileSelected) L("SimpAI 工作台已停止", "SimpAI Studio stopped")
                    else L("ComfyUI 已停止", "ComfyUI stopped")
                }
                statusMessage = localizeServerText(doneMsg)
                showToast(L("已停止当前工作台", "Workspace stopped"))
            } else if (!res.authFailed) {
                val err = L(
                    "停止工作台失败 (${res.errorMessage})",
                    "Failed to stop workspace (${res.errorMessage})"
                )
                comfyStatusMessage = err
                statusMessage = err
                showToast(err)
                checkColabStatus(silent = true)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (normalizedBaseURL != base || localStopGeneration != myStopGen) return@launch
            val err = L("停止工作台失败: ${e.message}", "Failed to stop workspace: ${e.message}")
            comfyStatusMessage = err
            statusMessage = err
            showToast(err)
            checkColabStatus(silent = true)
        } finally {
            if (localStopGeneration == myStopGen) {
                isStoppingComfyUI = false
            }
        }
    }
}

fun StudioViewModel.syncRemoteComfyUIToDrive() {
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
    viewModelScope.launch {
        comfySyncingDrive = true
        try {
            val res = postJsonForStatus("$base/minimax_api/comfyui/sync_drive", JSONObject(), timeoutSec = 90L)
            if (res != null) {
                applyStatusJson(res)
                showToast(L("已同步至 Google Drive", "Synced to Google Drive"))
            } else {
                comfySyncingDrive = false
            }
        } catch (_: Exception) {
            comfySyncingDrive = false
        }
    }
}

fun StudioViewModel.toggleForgeNeo() {
    if (isTogglingForgeNeo) return
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: run {
        showToast(L("请先连接云端实例后再启停 Forge Neo", "Please connect to a cloud instance first"))
        return
    }
    val stopping = forgeNeoRunning || forgeNeoStarting
    val path = if (stopping) "/minimax_api/simpai/forge_neo/stop" else "/minimax_api/simpai/forge_neo/start"
    viewModelScope.launch {
        isTogglingForgeNeo = true
        val tip = if (stopping) {
            L("正在停止 Forge Neo 并释放显存...", "Stopping Forge Neo & releasing VRAM...")
        } else {
            L("正在按需拉起 Forge Neo（共享 SDXL 与 LoRA 模型）...", "Starting Forge Neo on demand...")
        }
        statusMessage = tip
        forgeNeoStatus = tip
        try {
            val res = postJsonForStatus("$base$path", JSONObject(), timeoutSec = 45L)
            if (res != null) {
                applyStatusJson(res)
                val am = res.optString("action_message", "").trim()
                if (am.isNotEmpty()) {
                    val localized = localizeServerText(stripEmoji(am))
                    statusMessage = localized
                    forgeNeoStatus = localized
                    showToast(localized)
                }
                if (!stopping && forgeNeoStarting && !forgeNeoRunning) {
                    for (i in 0 until 80) {
                        delay(1500)
                        if (!isConnected) break
                        checkColabStatus(silent = true)
                        if (forgeNeoRunning && forgeNeoURL.isNotBlank() && !forgeNeoStarting) {
                            showToast(L("Forge Neo 已就绪！", "Forge Neo Ready!"))
                            break
                        }
                        if (!forgeNeoStarting && !forgeNeoRunning) break
                    }
                }
            }
        } catch (e: Exception) {
            val err = L("Forge Neo 请求失败: ${e.message}", "Forge Neo request failed: ${e.message}")
            statusMessage = err
            forgeNeoStatus = err
            showToast(err)
        } finally {
            isTogglingForgeNeo = false
        }
    }
}

fun StudioViewModel.syncSimpAIStateNow() {
    if (isSyncingSimpAIState) return
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: run {
        showToast(L("请先连接云端实例后再同步云盘状态", "Please connect to a cloud instance first"))
        return
    }
    viewModelScope.launch {
        isSyncingSimpAIState = true
        val tip = L(
            "正在将 SimpAI 设置、图库索引与工作流安全快照至 Google Drive...",
            "Snapshotting SimpAI settings, gallery DB & workflows to Google Drive..."
        )
        statusMessage = tip
        comfyStatusMessage = tip
        try {
            val res = postJsonForStatus("$base/minimax_api/simpai/sync_state", JSONObject(), timeoutSec = 90L)
            if (res != null) {
                applyStatusJson(res)
                val am = res.optString("action_message", "").trim()
                val msg = if (am.isNotEmpty()) localizeServerText(stripEmoji(am))
                else L("SimpAI 云盘状态已完成同步", "SimpAI Drive state synced")
                statusMessage = msg
                comfyStatusMessage = msg
                showToast(msg)
            }
        } catch (e: Exception) {
            val err = L("同步 SimpAI 状态失败: ${e.message}", "Failed to sync SimpAI state: ${e.message}")
            statusMessage = err
            comfyStatusMessage = err
            showToast(err)
        } finally {
            isSyncingSimpAIState = false
        }
    }
}

fun StudioViewModel.installComfyPresetPack(pack: ComfyPresetPackItem) {
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() && isConnected } ?: return
    viewModelScope.launch {
        comfyDownloadingWeight = true
        comfyInstallingPackId = pack.id
        comfyProgress = 0.04f
        statusMessage = L("正在一键配齐「${pack.localizedTitle}」...", "Installing preset pack \"${pack.localizedTitle}\"...")
        try {
            val payload = JSONObject()
                .put("pack_id", pack.id)
                .put("auto_start", true)
                .put("hf_token", hfToken)
            postJsonForStatus("$base/minimax_api/comfyui/install_pack", payload)?.let(::applyStatusJson)
            for (i in 0 until 600) {
                delay(1500)
                checkColabStatus(silent = true)
                statusMessage = localizeServerText(comfyStatusMessage)
                if (!comfyDownloadingWeight && comfyInstallingPackId.isEmpty() && !comfyStarting) break
            }
        } catch (e: Exception) {
            comfyDownloadingWeight = false
            comfyInstallingPackId = ""
            statusMessage = e.message ?: "Pack install error"
        }
    }
}

fun StudioViewModel.startComfyWeightDownload() {
    val src = comfyWeightSourceInput.trim()
    val base = normalizedBaseURL
    if (src.isEmpty() || !isConnected || base.isEmpty()) return
    viewModelScope.launch {
        comfyDownloadingWeight = true
        try {
            val payload = JSONObject()
                .put("url_or_repo", src)
                .put("filename", comfyWeightFilenameInput.trim())
                .put("subfolder", comfyWeightSubfolder)
                .put("hf_token", hfToken)
            postJsonForStatus("$base/minimax_api/comfyui/download_weight", payload)?.let(::applyStatusJson)
            while (comfyDownloadingWeight && isActive) {
                delay(1500)
                checkColabStatus(silent = true)
            }
        } catch (_: Exception) {
            comfyDownloadingWeight = false
        }
    }
}

fun StudioViewModel.pullComfyOutputToPhone(item: ComfyOutputMediaItem) {
    val base = normalizedBaseURL.takeIf { it.isNotEmpty() } ?: return
    val encodedRel = item.relPath.split("/").joinToString("/") { seg ->
        URLEncoder.encode(seg, "UTF-8").replace("+", "%20")
    }
    val cleanName = item.filename.substringAfterLast('/')
    viewModelScope.launch {
        comfyPullingOutputRelPath = item.relPath
        try {
            downloadMediaToLocal("$base/minimax_api/comfyui/output_media/$encodedRel", "comfy_$cleanName", null)
        } finally {
            comfyPullingOutputRelPath = null
        }
    }
}


// MARK: - Local Gallery, System MediaStore Save & FileProvider Share

fun StudioViewModel.refreshLocalMedia() {
    val validExts = setOf("mp4", "png", "jpg", "jpeg", "webp")
    val elapsedMap = loadElapsedMap()
    val files = localGalleryDir.listFiles().orEmpty()
        .filter { it.isFile && it.extension.lowercase(Locale.US) in validExts }
        .sortedByDescending { it.lastModified() }
        .map { f ->
            LocalMediaItem(
                file = f,
                filename = f.name,
                isImage = !f.extension.equals("mp4", ignoreCase = true),
                createdAtMillis = f.lastModified(),
                elapsedSeconds = elapsedMap[f.name],
                fileSizeMb = f.length().toDouble() / 1_048_576.0
            )
        }
    localMediaItems = files
    if (currentMediaFile != null && currentMediaFile?.exists() != true) {
        currentPreviewBitmap = null
        currentMediaFile = null
    }
    if (currentMediaFile == null && files.isNotEmpty()) {
        selectMedia(files.first().file)
    }
}

fun StudioViewModel.selectMedia(file: File) {
    currentMediaFile = file
    if (file.extension.equals("mp4", ignoreCase = true)) {
        currentPreviewBitmap = null
    } else {
        currentPreviewBitmap = BitmapFactory.decodeFile(file.absolutePath)
    }
}

fun StudioViewModel.deleteLocalMedia(item: LocalMediaItem) {
    deleteLocalMediaFile(item.file)
}

fun StudioViewModel.deleteLocalMediaFile(file: File) {
    val fname = file.name
    if (currentMediaFile?.absolutePath == file.absolutePath) {
        currentPreviewBitmap = null
        currentMediaFile = null
    }
    val map = loadElapsedMap()
    if (map.remove(fname) != null) {
        val obj = JSONObject()
        for ((k, v) in map) obj.put(k, v)
        prefs.edit().putString("mediaElapsedJson", obj.toString()).apply()
    }
    val deleted = !file.exists() || file.delete()
    refreshLocalMedia()
    val msg = if (deleted) {
        L("已从作品库删除: $fname", "Deleted: $fname")
    } else {
        L("删除文件失败: $fname", "Failed to delete: $fname")
    }
    showToast(msg)
    Toast.makeText(appContext, msg, Toast.LENGTH_SHORT).show()
}

internal suspend fun StudioViewModel.downloadMediaToLocal(remoteUrl: String, filename: String, elapsedSeconds: Double?) {
    val cleanFilename = filename.substringAfterLast('/')
    val destFile = File(localGalleryDir, cleanFilename)
    val alreadyExists = destFile.exists()
    try {
        val ok = withContext(Dispatchers.IO) {
            val trusted = listOfNotNull(
                normalizedBaseURL.takeIf { it.isNotEmpty() },
                comfyPublicURL.trim().trimEnd('/').takeIf { it.isNotEmpty() },
                simpaiComfyURL.trim().trimEnd('/').takeIf { it.isNotEmpty() },
                forgeNeoURL.trim().trimEnd('/').takeIf { it.isNotEmpty() }
            )
            val req = if (isTrustedTunnelUrl(remoteUrl, trusted)) {
                adminRequestBuilder(remoteUrl).get().build()
            } else {
                Request.Builder().url(remoteUrl).get().build()
            }
            apiClient.newCall(req).execute().use { resp ->
                if (resp.code == 401 || resp.code == 403) {
                    withContext(Dispatchers.Main) { handleAdminAuthFailure(resp.code) }
                    return@withContext false
                }
                if (!resp.isSuccessful) return@withContext false
                val body = resp.body ?: return@withContext false
                val tmpFile = File(localGalleryDir, "$cleanFilename.part")
                FileOutputStream(tmpFile).use { out ->
                    body.byteStream().copyTo(out)
                }
                if (destFile.exists()) destFile.delete()
                tmpFile.renameTo(destFile)
            }
        }
        if (!ok) return
        if (elapsedSeconds != null && elapsedSeconds > 0.0) {
            recordMediaElapsed(cleanFilename, elapsedSeconds)
        }
        refreshLocalMedia()
        selectMedia(destFile)

        if (autoSaveToGallery && !alreadyExists) {
            saveMediaToSystemGallery(destFile, silent = true)
        } else {
            showToast(L("已下载成片: $cleanFilename", "Saved: $cleanFilename"))
        }
    } catch (e: Exception) {
        statusMessage = L("下载成片失败: ${e.message}", "Failed to download media: ${e.message}")
    }
}

fun StudioViewModel.saveMediaToSystemGallery(file: File, silent: Boolean = false) {
    if (!file.exists()) {
        if (!silent) {
            val msg = L("文件不存在或已被删除", "File no longer exists")
            showToast(msg)
            Toast.makeText(appContext, msg, Toast.LENGTH_SHORT).show()
            refreshLocalMedia()
        }
        return
    }
    viewModelScope.launch {
        val isVideo = file.extension.equals("mp4", ignoreCase = true)
        val mimeType = when (file.extension.lowercase(Locale.US)) {
            "mp4" -> "video/mp4"
            "jpg", "jpeg" -> "image/jpeg"
            "webp" -> "image/webp"
            else -> "image/png"
        }
        var errorDetail: String? = null
        val success = withContext(Dispatchers.IO) {
            try {
                val resolver = appContext.contentResolver
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    val collection = if (isVideo) {
                        MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                    } else {
                        MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                    }
                    val relDir = if (isVideo) {
                        Environment.DIRECTORY_MOVIES + "/EasyColab"
                    } else {
                        Environment.DIRECTORY_PICTURES + "/EasyColab"
                    }

                    fun buildInsertValues(displayName: String) = ContentValues().apply {
                        put(MediaStore.MediaColumns.DISPLAY_NAME, displayName)
                        put(MediaStore.MediaColumns.MIME_TYPE, mimeType)
                        put(MediaStore.MediaColumns.RELATIVE_PATH, relDir)
                        put(MediaStore.MediaColumns.IS_PENDING, 1)
                    }

                    var itemUri: Uri? = try {
                        resolver.insert(collection, buildInsertValues(file.name))
                    } catch (_: Exception) {
                        null
                    }
                    // Fallback with unique timestamp suffix when MediaStore rejects duplicate DISPLAY_NAME
                    if (itemUri == null) {
                        val ext = file.extension.ifEmpty { if (isVideo) "mp4" else "png" }
                        val uniqueName = "${file.nameWithoutExtension}_${System.currentTimeMillis() % 100000}.$ext"
                        itemUri = resolver.insert(collection, buildInsertValues(uniqueName))
                    }
                    val targetUri = itemUri ?: return@withContext false

                    val outStream = resolver.openOutputStream(targetUri)
                    if (outStream == null) {
                        try { resolver.delete(targetUri, null, null) } catch (_: Exception) {}
                        return@withContext false
                    }
                    outStream.use { out ->
                        file.inputStream().use { it.copyTo(out) }
                    }
                    val finalizeValues = ContentValues().apply {
                        put(MediaStore.MediaColumns.IS_PENDING, 0)
                    }
                    resolver.update(targetUri, finalizeValues, null, null)
                    true
                } else {
                    val pubRoot = Environment.getExternalStoragePublicDirectory(
                        if (isVideo) Environment.DIRECTORY_MOVIES else Environment.DIRECTORY_PICTURES
                    )
                    val dstDir = File(pubRoot, "EasyColab").apply { mkdirs() }
                    val dst = File(dstDir, file.name)
                    file.copyTo(dst, overwrite = true)
                    MediaScannerConnection.scanFile(appContext, arrayOf(dst.absolutePath), arrayOf(mimeType), null)
                    true
                }
            } catch (e: Exception) {
                errorDetail = e.message
                false
            }
        }
        if (success) {
            val msg = if (isVideo) {
                L("视频已存入系统相册！", "Video saved to Android Gallery!")
            } else {
                L("高清图已存入系统相册！", "Image saved to Android Gallery!")
            }
            showToast(msg)
            if (!silent) {
                Toast.makeText(appContext, msg, Toast.LENGTH_SHORT).show()
            }
        } else if (!silent) {
            val msg = if (!errorDetail.isNullOrBlank()) {
                L("保存到系统相册失败: $errorDetail", "Failed to save to Gallery: $errorDetail")
            } else {
                L("保存到系统相册失败", "Failed to save to Android Gallery")
            }
            showToast(msg)
            Toast.makeText(appContext, msg, Toast.LENGTH_SHORT).show()
        }
    }
}

fun StudioViewModel.shareMediaFile(context: Context, file: File) {
    if (!file.exists()) {
        val msg = L("文件不存在或已被删除", "File no longer exists")
        showToast(msg)
        Toast.makeText(appContext, msg, Toast.LENGTH_SHORT).show()
        refreshLocalMedia()
        return
    }
    try {
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
        val mimeType = when (file.extension.lowercase(Locale.US)) {
            "mp4" -> "video/mp4"
            "jpg", "jpeg" -> "image/jpeg"
            "webp" -> "image/webp"
            "png" -> "image/png"
            else -> "image/*"
        }
        val clip = ClipData.newRawUri(file.name, uri)
        val shareIntent = Intent(Intent.ACTION_SEND).apply {
            type = mimeType
            putExtra(Intent.EXTRA_STREAM, uri)
            clipData = clip
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        val chooser = Intent.createChooser(shareIntent, file.name).apply {
            clipData = clip
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            if (context !is Activity) {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
        }
        context.startActivity(chooser)
    } catch (e: Exception) {
        val msg = L("拉起系统分享失败: ${e.message}", "Share failed: ${e.message}")
        showToast(msg)
        Toast.makeText(appContext, msg, Toast.LENGTH_SHORT).show()
    }
}

fun StudioViewModel.shareBundledNotebook(context: Context) {
    viewModelScope.launch {
        try {
            val outFile = withContext(Dispatchers.IO) {
                val sharedDir = File(appContext.cacheDir, "shared_exports").apply { mkdirs() }
                val dst = File(sharedDir, "EasyColab_Server.ipynb")
                appContext.assets.open("EasyColab_Server.ipynb").use { input ->
                    FileOutputStream(dst).use { out -> input.copyTo(out) }
                }
                dst
            }
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", outFile)
            val clip = ClipData.newRawUri("EasyColab_Server.ipynb", uri)
            val intent = Intent(Intent.ACTION_SEND).apply {
                type = "application/x-ipynb+json"
                putExtra(Intent.EXTRA_STREAM, uri)
                clipData = clip
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            val chooser = Intent.createChooser(intent, "EasyColab_Server.ipynb").apply {
                clipData = clip
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                if (context !is Activity) {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
            }
            context.startActivity(chooser)
        } catch (e: Exception) {
            showToast(L("导出 Notebook 失败: ${e.message}", "Export failed: ${e.message}"))
        }
    }
}
