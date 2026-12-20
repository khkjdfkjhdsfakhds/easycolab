package app.easycolab.studio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GpuPriorityHelpersTest {

    @Test
    fun normalizeAndSerialize_preservesOrderAddsNewCatalogGpusAndDropsUnknown() {
        val raw = listOf(
            GpuPreferenceItem("g4", enabled = true),
            GpuPreferenceItem("UNKNOWN_GPU", enabled = false),
            GpuPreferenceItem("a100_80g", enabled = true),
            GpuPreferenceItem("L4", enabled = false),
            GpuPreferenceItem("G4", enabled = false)
        )
        val normalized = normalizeGpuPreferences(raw, DEFAULT_GPU_OPTIONS)
        assertEquals(
            listOf(
                GpuPreferenceItem("G4", true),
                GpuPreferenceItem("A100", true),
                GpuPreferenceItem("L4", false),
                GpuPreferenceItem("H100", true),
                GpuPreferenceItem("T4", true)
            ),
            normalized
        )

        val json = serializeGpuPreferencesJson(normalized)
        val reparsed = parseGpuPreferencesJson(json, DEFAULT_GPU_OPTIONS)
        assertEquals(normalized, reparsed)
    }

    @Test
    fun parseMalformedOrAllDisabledJson_recoversWithAtLeastOneEnabledGpu() {
        val malformed = parseGpuPreferencesJson("not-json", DEFAULT_GPU_OPTIONS)
        assertEquals(defaultGpuPreferences(DEFAULT_GPU_OPTIONS), malformed)

        val allDisabledJson = """
            [
              {"id":"G4","enabled":false},
              {"id":"L4","enabled":false},
              {"id":"H100","enabled":false},
              {"id":"A100","enabled":false},
              {"id":"T4","enabled":false}
            ]
        """.trimIndent()
        val recovered = parseGpuPreferencesJson(allDisabledJson, DEFAULT_GPU_OPTIONS)
        assertTrue(recovered.first().enabled)
        assertEquals(listOf("G4"), buildAutoWakeCandidateQueue(recovered, DEFAULT_GPU_OPTIONS))
    }

    @Test
    fun toggleGpuPreference_neverDisablesLastRemainingGpu() {
        var prefs = defaultGpuPreferences(DEFAULT_GPU_OPTIONS)
        for (id in listOf("G4", "H100", "A100", "T4")) {
            prefs = toggleGpuPreference(prefs, id, enabled = false, catalog = DEFAULT_GPU_OPTIONS)
        }
        assertEquals(listOf("L4"), buildAutoWakeCandidateQueue(prefs, DEFAULT_GPU_OPTIONS))

        // Attempting to turn off the last remaining enabled GPU ("L4") must be ignored
        val unchanged = toggleGpuPreference(prefs, "L4", enabled = false, catalog = DEFAULT_GPU_OPTIONS)
        assertEquals(listOf("L4"), buildAutoWakeCandidateQueue(unchanged, DEFAULT_GPU_OPTIONS))
        assertTrue(unchanged.first { it.id == "L4" }.enabled)
    }

    @Test
    fun moveGpuPreference_reordersWithinBoundsAndUpdatesAutoQueueAndRanks() {
        var prefs = defaultGpuPreferences(DEFAULT_GPU_OPTIONS)
        prefs = toggleGpuPreference(prefs, "T4", enabled = false, catalog = DEFAULT_GPU_OPTIONS)
        prefs = toggleGpuPreference(prefs, "H100", enabled = false, catalog = DEFAULT_GPU_OPTIONS)

        // Move G4 (index 1) up to index 0
        prefs = moveGpuPreference(prefs, "G4", direction = -1, catalog = DEFAULT_GPU_OPTIONS)
        // Out-of-bounds move up on index 0 should be a no-op
        prefs = moveGpuPreference(prefs, "G4", direction = -1, catalog = DEFAULT_GPU_OPTIONS)
        // Move A100 (index 3) up once to index 2
        prefs = moveGpuPreference(prefs, "A100", direction = -1, catalog = DEFAULT_GPU_OPTIONS)

        assertEquals(listOf("G4", "L4", "A100"), buildAutoWakeCandidateQueue(prefs, DEFAULT_GPU_OPTIONS))
        assertEquals("G4 → L4 → A100", formatAutoGpuQueueSummary(prefs, DEFAULT_GPU_OPTIONS))

        val rows = buildGpuPriorityRows(prefs, DEFAULT_GPU_OPTIONS)
        assertEquals(1, rows[0].rank)
        assertEquals("G4", rows[0].option.id)
        assertEquals(2, rows[1].rank)
        assertEquals("L4", rows[1].option.id)
        assertEquals(3, rows[2].rank)
        assertEquals("A100", rows[2].option.id)
        assertNull(rows[3].rank)
        assertFalse(rows[3].pref.enabled)
        assertNull(rows[4].rank)
        assertFalse(rows[4].pref.enabled)
    }

    @Test
    fun ensureSelectedGpuEnabled_switchesToFirstEnabledWhenCurrentDisabled() {
        var prefs = defaultGpuPreferences(DEFAULT_GPU_OPTIONS)
        prefs = moveGpuPreference(prefs, "G4", direction = -1, catalog = DEFAULT_GPU_OPTIONS)
        prefs = toggleGpuPreference(prefs, "L4", enabled = false, catalog = DEFAULT_GPU_OPTIONS)

        assertEquals("G4", ensureSelectedGpuEnabled("L4", prefs, DEFAULT_GPU_OPTIONS))
        assertEquals("A100", ensureSelectedGpuEnabled("a100", prefs, DEFAULT_GPU_OPTIONS))
    }

    @Test
    fun resolveColabGpuRequestSpec_distinguishesA100_80G_and_A100_40G() {
        val a100_40 = resolveColabGpuRequestSpec("A100_40G")
        assertEquals("A100", a100_40.accelerator)
        assertEquals(listOf<String?>(null), a100_40.shapes)

        val a100_80 = resolveColabGpuRequestSpec("A100")
        assertEquals("A100", a100_80.accelerator)
        assertEquals(listOf<String?>("hm"), a100_80.shapes)

        val g4 = resolveColabGpuRequestSpec("g4")
        assertEquals("G4", g4.accelerator)
        assertEquals(listOf(null, "hm"), g4.shapes)

        val fallback = resolveColabGpuRequestSpec("UNKNOWN")
        assertEquals("L4", fallback.accelerator)
        assertEquals(listOf<String?>(null), fallback.shapes)
    }
}
