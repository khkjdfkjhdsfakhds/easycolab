package app.easycolab.studio

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

data class GpuPreferenceItem(
    val id: String,
    val enabled: Boolean = true
)

data class GpuPriorityRow(
    val pref: GpuPreferenceItem,
    val option: ManifestGpuOption,
    val rank: Int?,
    val estimatedCuHourly: Double?
)

data class ColabGpuRequestSpec(
    val choice: String,
    val accelerator: String,
    val shapes: List<String?>,
    val displayLabel: String
)

fun resolveColabGpuRequestSpec(gpuChoice: String): ColabGpuRequestSpec {
    val norm = gpuChoice.trim().uppercase(Locale.US).replace('-', '_')
    return when (norm) {
        "G4", "RTX_PRO_6000", "RTX6000" -> ColabGpuRequestSpec(
            choice = "G4",
            accelerator = "G4",
            shapes = listOf(null, "hm"),
            displayLabel = "G4 (RTX PRO 6000 · 96GB)"
        )
        "H100" -> ColabGpuRequestSpec(
            choice = "H100",
            accelerator = "H100",
            shapes = listOf(null, "hm"),
            displayLabel = "H100"
        )
        "A100", "A100_80G", "A100_80GB", "A100_HM" -> ColabGpuRequestSpec(
            choice = norm,
            accelerator = "A100",
            shapes = listOf("hm"),
            displayLabel = "A100 (80GB)"
        )
        "A100_40G", "A100_40GB", "A100_STD", "A100_STANDARD" -> ColabGpuRequestSpec(
            choice = "A100_40G",
            accelerator = "A100",
            shapes = listOf(null),
            displayLabel = "A100 (40GB)"
        )
        "T4" -> ColabGpuRequestSpec(
            choice = "T4",
            accelerator = "T4",
            shapes = listOf("hm", null),
            displayLabel = "T4"
        )
        else -> ColabGpuRequestSpec(
            choice = "L4",
            accelerator = "L4",
            shapes = listOf(null),
            displayLabel = "L4"
        )
    }
}

fun normalizeGpuChoiceId(
    raw: String,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): String {
    val cleaned = raw.trim().uppercase(Locale.US).replace('-', '_')
    if (cleaned.isEmpty()) return ""
    catalog.firstOrNull { it.id.equals(cleaned, ignoreCase = true) }?.let { return it.id }
    if (cleaned.startsWith("A100")) {
        catalog.firstOrNull { it.id.equals("A100", ignoreCase = true) }?.let { return it.id }
    }
    if (cleaned == "RTX_PRO_6000" || cleaned == "RTX6000") {
        catalog.firstOrNull { it.id.equals("G4", ignoreCase = true) }?.let { return it.id }
    }
    return ""
}

fun estimatedGpuCuHourly(gpuId: String): Double? {
    return when (gpuId.trim().uppercase(Locale.US)) {
        "G4" -> 8.90
        "H100" -> 11.80
        "A100", "A100_80G" -> 6.77
        "A100_40G" -> 5.30
        "L4" -> 1.54
        "T4" -> 1.17
        else -> null
    }
}

fun gpuCompactShortName(gpuId: String): String {
    val norm = gpuId.trim().uppercase(Locale.US)
    return when (norm) {
        "A100_80G" -> "A100 80G"
        "A100_40G" -> "A100 40G"
        else -> norm
    }
}

fun defaultGpuPreferences(catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS): List<GpuPreferenceItem> {
    val safeCatalog = catalog.ifEmpty { DEFAULT_GPU_OPTIONS }
    return safeCatalog.map { GpuPreferenceItem(id = it.id, enabled = true) }
}

fun normalizeGpuPreferences(
    raw: List<GpuPreferenceItem>,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<GpuPreferenceItem> {
    val safeCatalog = catalog.ifEmpty { DEFAULT_GPU_OPTIONS }
    val result = mutableListOf<GpuPreferenceItem>()
    val seen = mutableSetOf<String>()

    for (item in raw) {
        val normId = normalizeGpuChoiceId(item.id, safeCatalog)
        if (normId.isEmpty() || !seen.add(normId)) continue
        result.add(GpuPreferenceItem(id = normId, enabled = item.enabled))
    }

    for (opt in safeCatalog) {
        if (seen.add(opt.id)) {
            result.add(GpuPreferenceItem(id = opt.id, enabled = true))
        }
    }

    if (result.isEmpty()) {
        return defaultGpuPreferences(safeCatalog)
    }

    if (result.none { it.enabled }) {
        result[0] = result[0].copy(enabled = true)
    }
    return result
}

fun parseGpuPreferencesJson(
    rawJson: String?,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<GpuPreferenceItem> {
    val trimmed = rawJson?.trim().orEmpty()
    if (trimmed.isEmpty()) return defaultGpuPreferences(catalog)
    val parsed = try {
        val arr = JSONArray(trimmed)
        buildList {
            for (i in 0 until arr.length()) {
                when (val el = arr.opt(i)) {
                    is JSONObject -> {
                        val id = el.optString("id", "").trim()
                        if (id.isNotEmpty()) {
                            add(GpuPreferenceItem(id = id, enabled = el.optBoolean("enabled", true)))
                        }
                    }
                    is String -> {
                        val id = el.trim()
                        if (id.isNotEmpty()) {
                            add(GpuPreferenceItem(id = id, enabled = true))
                        }
                    }
                }
            }
        }
    } catch (_: Exception) {
        emptyList()
    }
    return normalizeGpuPreferences(parsed, catalog)
}

fun serializeGpuPreferencesJson(prefs: List<GpuPreferenceItem>): String {
    val arr = JSONArray()
    prefs.forEach { item ->
        arr.put(
            JSONObject()
                .put("id", item.id)
                .put("enabled", item.enabled)
        )
    }
    return arr.toString()
}

fun buildGpuPriorityRows(
    prefs: List<GpuPreferenceItem>,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<GpuPriorityRow> {
    val safeCatalog = catalog.ifEmpty { DEFAULT_GPU_OPTIONS }
    val optionMap = safeCatalog.associateBy { it.id }
    val normalized = normalizeGpuPreferences(prefs, safeCatalog)
    var rank = 1
    return normalized.mapNotNull { pref ->
        val opt = optionMap[pref.id] ?: return@mapNotNull null
        val rowRank = if (pref.enabled) rank++ else null
        GpuPriorityRow(
            pref = pref,
            option = opt,
            rank = rowRank,
            estimatedCuHourly = estimatedGpuCuHourly(opt.id)
        )
    }
}

fun resolveEnabledGpuOptions(
    prefs: List<GpuPreferenceItem>,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<ManifestGpuOption> {
    return buildGpuPriorityRows(prefs, catalog)
        .filter { it.pref.enabled }
        .map { it.option }
}

fun buildAutoWakeCandidateQueue(
    prefs: List<GpuPreferenceItem>,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<String> {
    return resolveEnabledGpuOptions(prefs, catalog).map { it.id }
}

fun formatAutoGpuQueueSummary(
    prefs: List<GpuPreferenceItem>,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): String {
    return buildAutoWakeCandidateQueue(prefs, catalog)
        .joinToString(" → ") { gpuCompactShortName(it) }
}

fun ensureSelectedGpuEnabled(
    selectedId: String,
    prefs: List<GpuPreferenceItem>,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): String {
    val safeCatalog = catalog.ifEmpty { DEFAULT_GPU_OPTIONS }
    val enabledIds = buildAutoWakeCandidateQueue(prefs, safeCatalog)
    val normSelected = normalizeGpuChoiceId(selectedId, safeCatalog)
    if (normSelected.isNotEmpty() && enabledIds.contains(normSelected)) {
        return normSelected
    }
    return enabledIds.firstOrNull() ?: safeCatalog.firstOrNull()?.id ?: "L4"
}

fun toggleGpuPreference(
    prefs: List<GpuPreferenceItem>,
    id: String,
    enabled: Boolean,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<GpuPreferenceItem> {
    val safeCatalog = catalog.ifEmpty { DEFAULT_GPU_OPTIONS }
    val list = normalizeGpuPreferences(prefs, safeCatalog).toMutableList()
    val normId = normalizeGpuChoiceId(id, safeCatalog)
    val idx = list.indexOfFirst { it.id == normId }
    if (idx < 0) return list
    if (!enabled) {
        val enabledCount = list.count { it.enabled }
        if (enabledCount <= 1 && list[idx].enabled) {
            return list
        }
    }
    list[idx] = list[idx].copy(enabled = enabled)
    return normalizeGpuPreferences(list, safeCatalog)
}

fun moveGpuPreference(
    prefs: List<GpuPreferenceItem>,
    id: String,
    direction: Int,
    catalog: List<ManifestGpuOption> = DEFAULT_GPU_OPTIONS
): List<GpuPreferenceItem> {
    if (direction != -1 && direction != 1) {
        return normalizeGpuPreferences(prefs, catalog)
    }
    val safeCatalog = catalog.ifEmpty { DEFAULT_GPU_OPTIONS }
    val list = normalizeGpuPreferences(prefs, safeCatalog).toMutableList()
    val normId = normalizeGpuChoiceId(id, safeCatalog)
    val idx = list.indexOfFirst { it.id == normId }
    if (idx < 0) return list
    val target = idx + direction
    if (target !in list.indices) return list
    val moved = list[idx]
    list[idx] = list[target]
    list[target] = moved
    return list
}
