package app.easycolab.studio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BridgeConfigHelpersTest {

    @Test
    fun basicAuthEncoding_andPasswordGeneration_followRuntimeAuthContract() {
        val pwd = generateUrlSafeAdminPassword(24)
        assertEquals(24, pwd.length)
        assertTrue(isValidAdminPassword(pwd))
        assertFalse(isValidAdminPassword(""))
        assertFalse(isValidAdminPassword("short"))
        assertFalse(isValidAdminPassword("has spaces and invalid!!chars1234"))

        val header = encodeBasicAuthHeader("easycolab", "AbCdEfGhIjKlMnOpQrStUvWx")
        assertEquals("Basic ZWFzeWNvbGFiOkFiQ2RFZkdoSWpLbE1uT3BRclN0VXZXeA==", header)
    }

    @Test
    fun trustedTunnelHostGuard_onlyPermitsExactHttpsTunnelHosts() {
        val trusted = listOf(
            "https://1234567890abcdef.gradio.live",
            "https://comfy-canvas-sample.trycloudflare.com/"
        )
        assertTrue(isTrustedTunnelAuthHost("1234567890abcdef.gradio.live", -1, "https", trusted))
        assertTrue(isTrustedTunnelAuthHost("COMFY-CANVAS-SAMPLE.trycloudflare.com", 443, "https", trusted))
        assertTrue(isTrustedTunnelUrl("https://1234567890abcdef.gradio.live/minimax_api/status", trusted))

        // Reject HTTP, spoofed subdomains, arbitrary domains, userinfo URLs
        assertFalse(isTrustedTunnelAuthHost("1234567890abcdef.gradio.live", -1, "http", trusted))
        assertFalse(isTrustedTunnelAuthHost("evil.gradio.live", -1, "https", trusted))
        assertFalse(isTrustedTunnelAuthHost("1234567890abcdef.gradio.live.evil.com", -1, "https", trusted))
        assertFalse(isTrustedTunnelAuthHost("example.com", -1, "https", trusted))
        assertFalse(isTrustedTunnelAuthHost("", -1, "https", trusted))
        assertFalse(isTrustedTunnelUrl("http://1234567890abcdef.gradio.live/", trusted))
        assertFalse(isTrustedTunnelUrl("https://user:pass@1234567890abcdef.gradio.live/", trusted))
    }

    @Test
    fun rcloneConfParsing_extractsCustomDriveSectionAndRejectsPublicAdc() {
        val validMultiSection = """
            [other_remote]
            type = s3
            provider = AWS

            [easycolab_gdrive]
            type = drive
            client_id = 998877665544-customapp.apps.googleusercontent.com
            client_secret = GOCSPX-customSecretValue
            scope = drive
            token = {"access_token":"ya29.test_access","token_type":"Bearer","refresh_token":"1//0g_test_refresh","expiry":"2026-11-22T00:00:00Z"}
        """.trimIndent()

        val sanitized = parseAndSanitizeRcloneDriveSection(validMultiSection)
        assertTrue(sanitized.startsWith("[easycolab_gdrive]\n"))
        assertFalse(sanitized.contains("other_remote"))
        assertTrue(sanitized.contains("client_id = 998877665544-customapp.apps.googleusercontent.com"))

        val creds = extractRcloneDriveCredentials(sanitized)
        assertNotNull(creds)
        assertEquals("998877665544-customapp.apps.googleusercontent.com", creds!!.clientId)
        assertEquals("GOCSPX-customSecretValue", creds.clientSecret)
        assertEquals("1//0g_test_refresh", creds.refreshToken)
        assertEquals("ya29.test_access", creds.accessToken)

        val brokenPublicAdc = """
            [easycolab_gdrive]
            type = drive
            client_id = 764086051850-6qr4p6gpi6hn506pt8ejuq83di341hur.apps.googleusercontent.com
            token = {"access_token":"x","refresh_token":"y"}
        """.trimIndent()
        assertEquals("", parseAndSanitizeRcloneDriveSection(brokenPublicAdc))
        assertNull(extractRcloneDriveCredentials(brokenPublicAdc))

        val wrongType = """
            [easycolab_gdrive]
            type = s3
            client_id = custom-id
        """.trimIndent()
        assertEquals("", parseAndSanitizeRcloneDriveSection(wrongType))
    }

    @Test
    fun clientManifestParsing_handlesDynamicProfilesExtrasAndTraversalSanitization() {
        val rawManifest = """
            {
              "schema_version": 1,
              "manifest_version": "2026.11.21.2",
              "runtime_version": "1.2.1-20261121",
              "runtime_source": "drive_hot_update",
              "announcements": [
                {"id": "a1", "title_zh": "新工作流已上线", "title_en": "New Workflows Live", "body": "已新增修手修脚与换装工作流", "level": "success"}
              ],
              "gpu_options": [
                {"id": "L4", "label_zh": "L4 24G (推荐)", "label_en": "L4 24G (Pick)", "vram_gb": 24, "recommended": true},
                {"id": "G4", "label_zh": "G4 96G", "label_en": "G4 96G", "vram_gb": 96, "recommended": false}
              ],
              "comfy_profiles": [
                {"id": "qwen21", "persist_dir": "EasyColab_Qwen21", "title_zh": "Qwen 2.1", "show_preset_packs": false},
                {"id": "anime_flux", "persist_dir": "../bad/traversal", "title_zh": "Anime Flux", "badge": "Hot"}
              ],
              "active_workflows": [
                "qwen2.1 修手工作流-分享版.json",
                "qwen2.1 修脚工作流-分享版.json"
              ],
              "model_catalog_extras": [
                {"id": "extra_flux", "name": "Flux-Anime", "repo_id": "org/flux-anime", "modality": "image", "approx_size_gb": 12.5}
              ],
              "prompt_templates": [
                {"id": "tpl_qwen_hand", "category": "comfyui", "name_zh": "修手提示词", "visual_zh": "将图片中人物手部重绘为自然五指"}
              ]
            }
        """.trimIndent()

        val parsed = parseClientManifestJson(rawManifest)
        assertEquals("2026.11.21.2", parsed.manifestVersion)
        assertEquals("1.2.1-20261121", parsed.runtimeVersion)
        assertEquals("drive_hot_update", parsed.runtimeSource)
        assertEquals(1, parsed.announcements.size)
        assertEquals("New Workflows Live", parsed.announcements[0].titleEn)
        assertEquals(2, parsed.gpuOptions.size)
        assertTrue(parsed.gpuOptions[0].recommended)
        assertEquals(2, parsed.comfyProfiles.size)
        assertEquals("EasyColab_Qwen21", parsed.comfyProfiles[0].persistDir)
        // Unsafe persist_dir traversal must fall back safely
        assertEquals("EasyColab_ComfyUI", parsed.comfyProfiles[1].persistDir)
        assertEquals("anime_flux", parsed.comfyProfiles[1].id)
        assertEquals(2, parsed.activeWorkflows.size)
        assertEquals(1, parsed.modelCatalogExtras.size)
        assertEquals("extra_flux", parsed.modelCatalogExtras[0].id)
        assertEquals(1, parsed.promptTemplates.size)
        assertEquals("comfyui", parsed.promptTemplates[0].category)

        // Malformed JSON falls back cleanly
        val fallback = parseClientManifestJson("{broken")
        assertEquals("", fallback.runtimeVersion)
        assertTrue(fallback.comfyProfiles.isEmpty())
    }

    @Test
    fun clientManifestParsing_matchesBackendPublishSchemaLabelsAndSubtitles() {
        val backendJson = """
            {
              "schema_version": 1,
              "manifest_version": "2026.11.21.1",
              "runtime_version": "1.2.0-20261121",
              "runtime_source": "drive_hot_update",
              "comfy_profiles": [
                {
                  "id": "qwen21",
                  "name": "Qwen 2.1 独立工作区",
                  "label_zh": "Qwen 2.1 独立工作区",
                  "label_en": "Qwen 2.1 Studio",
                  "subtitle_zh": "图像编辑 / 扩图 / 消除 / 局部重绘 / 文生图",
                  "subtitle_en": "Image Edit / Outpaint / Remove / Inpaint / T2I",
                  "persist_dir": "EasyColab_Qwen21",
                  "show_preset_packs": false
                }
              ]
            }
        """.trimIndent()

        val parsed = parseClientManifestJson(backendJson)
        assertEquals(1, parsed.comfyProfiles.size)
        val p = parsed.comfyProfiles[0]
        assertEquals("Qwen 2.1 独立工作区", p.titleZh)
        assertEquals("Qwen 2.1 Studio", p.titleEn)
        assertEquals("图像编辑 / 扩图 / 消除 / 局部重绘 / 文生图", p.descZh)
        assertEquals("Image Edit / Outpaint / Remove / Inpaint / T2I", p.descEn)
        assertEquals("EasyColab_Qwen21", p.persistDir)
    }

    @Test
    fun portableConfigImport_parsesFieldsAndRejectsAdcRclone() {
        val validJson = """
            {
              "schema_version": 1,
              "rclone_conf": "[easycolab_gdrive]\ntype = drive\nclient_id = 12345-custom.apps.googleusercontent.com\ntoken = {\"refresh_token\":\"rt_ok\"}\n",
              "hf_repo": "myuser/qwen21-mirror",
              "hf_token": "hf_dummy_test_token",
              "admin_password": "ValidUrlSafePassword123456",
              "wake_gpu": "l4",
              "comfy_profile": "qwen2.1",
              "autostart_comfy": true,
              "prewarm_model": false
            }
        """.trimIndent()

        val parsed = parsePortableConfigJson(validJson)
        assertEquals("", parsed.rcloneRejectedReason)
        assertTrue(parsed.sanitizedRcloneConf.contains("[easycolab_gdrive]"))
        assertEquals("myuser/qwen21-mirror", parsed.hfRepo)
        assertEquals("hf_dummy_test_token", parsed.hfToken)
        assertEquals("ValidUrlSafePassword123456", parsed.adminPassword)
        assertEquals("L4", parsed.wakeGpu)
        assertEquals("qwen21", parsed.comfyProfile)
        assertEquals(true, parsed.autostartComfy)
        assertEquals(false, parsed.prewarmModel)

        val adcJson = """
            {
              "schema_version": 1,
              "rclone_conf": "[easycolab_gdrive]\ntype = drive\nclient_id = 764086051850-bad.apps.googleusercontent.com\n"
            }
        """.trimIndent()
        val rejected = parsePortableConfigJson(adcJson)
        assertEquals("", rejected.sanitizedRcloneConf)
        assertTrue(rejected.rcloneRejectedReason.contains("764086051850-"))
    }

    @Test
    fun allInOneProfileNormalization_persistDirAndManifestFallback_workConsistently() {
        for (alias in listOf("allinone", "ALLINONE", "all_in_one", "all-in-one", "merged", "unified", "all")) {
            assertEquals("allinone", normalizeComfyProfileId(alias))
            assertEquals("EasyColab_AllInOne", defaultComfyPersistDir(alias))
        }
        assertEquals("EasyColab_Qwen21", defaultComfyPersistDir("qwen2.1"))
        assertEquals("EasyColab_H3", defaultComfyPersistDir("minimax-h3"))
        assertEquals("EasyColab_ComfyUI", defaultComfyPersistDir("sdxl"))

        val manifestJson = """
            {
              "schema_version": 1,
              "comfy_profiles": [
                {
                  "id": "all-in-one",
                  "label_zh": "全能整合工作区",
                  "label_en": "All-in-One Studio"
                }
              ]
            }
        """.trimIndent()
        val parsedManifest = parseClientManifestJson(manifestJson)
        assertEquals(1, parsedManifest.comfyProfiles.size)
        val p = parsedManifest.comfyProfiles[0]
        assertEquals("allinone", p.id)
        assertEquals("EasyColab_AllInOne", p.persistDir)
        assertFalse(p.showPresetPacks)

        val portableAllInOne = parsePortableConfigJson("""{"comfy_profile": "all-in-one"}""")
        assertEquals("allinone", portableAllInOne.comfyProfile)
    }

    @Test
    fun simpaiProfileNormalization_persistDirAndManifestFallback_workConsistently() {
        for (alias in listOf("simpai", "SIMPAI", "simpai_studio", "simpai-studio", "simpleai", "SimpleAI")) {
            assertEquals("simpai", normalizeComfyProfileId(alias))
            assertEquals("EasyColab_SimpAI", defaultComfyPersistDir(alias))
        }

        val manifestJson = """
            {
              "schema_version": 1,
              "comfy_profiles": [
                {
                  "id": "simpai-studio",
                  "label_zh": "SimpAI 全能工作台",
                  "label_en": "SimpAI Studio",
                  "supports_prewarm": false
                }
              ]
            }
        """.trimIndent()
        val parsedManifest = parseClientManifestJson(manifestJson)
        assertEquals(1, parsedManifest.comfyProfiles.size)
        val p = parsedManifest.comfyProfiles[0]
        assertEquals("simpai", p.id)
        assertEquals("EasyColab_SimpAI", p.persistDir)
        assertEquals("SimpAI 全能工作台", p.titleZh)
        assertEquals("SimpAI Studio", p.titleEn)
        assertFalse(p.showPresetPacks)
        assertFalse(p.supportsPrewarm)

        val portableSimpAI = parsePortableConfigJson("""{"comfy_profile": "simpai_studio"}""")
        assertEquals("simpai", portableSimpAI.comfyProfile)

        val defaultSimpAI = DEFAULT_COMFY_PROFILES.firstOrNull { it.id == "simpai" }
        assertNotNull(defaultSimpAI)
        assertTrue(defaultSimpAI!!.supportsPrewarm)
    }

    @Test
    fun allInOnePrewarmGroups_normalizeSortAndDefaultCanvasHint_matchBackendContract() {
        assertEquals(
            listOf("qwen21", "sdxl", "h3_image", "h3_video"),
            normalizeAllInOnePrewarmGroups(listOf("h3-video", "wai", "h3", "qwen2.1", "qwen", "unknown"))
        )
        assertEquals(emptyList<String>(), normalizeAllInOnePrewarmGroups(listOf("none", "")))
        assertEquals(listOf("qwen21"), parseAllInOnePrewarmGroupsCsv(null))
        assertEquals(emptyList<String>(), parseAllInOnePrewarmGroupsCsv(""))
        assertEquals(emptyList<String>(), parseAllInOnePrewarmGroupsCsv("none"))
        assertEquals(listOf("sdxl", "h3_video"), parseAllInOnePrewarmGroupsCsv("h3_video,sdxl"))

        assertTrue(resolveAllInOneDefaultCanvasHint(emptyList(), isEn = true).contains("Qwen 2.1"))
        assertTrue(resolveAllInOneDefaultCanvasHint(listOf("sdxl", "qwen21"), isEn = false).contains("Qwen 2.1"))
        assertTrue(resolveAllInOneDefaultCanvasHint(listOf("sdxl", "h3_image"), isEn = false).contains("H3 图像"))
        assertTrue(resolveAllInOneDefaultCanvasHint(listOf("sdxl", "h3_video"), isEn = false).contains("有声视频"))
        assertTrue(resolveAllInOneDefaultCanvasHint(listOf("sdxl"), isEn = false).contains("SDXL"))
    }

    @Test
    fun gradioUrlExtractor_matchesStrictTunnelPattern() {
        val log = """
            Running on local URL:  http://127.0.0.1:27860
            EasyColab URL: https://a1b2c3d4e5f6.gradio.live
            Ready!
        """.trimIndent()
        assertEquals("https://a1b2c3d4e5f6.gradio.live", extractGradioTunnelUrl(log))
        assertNull(extractGradioTunnelUrl("EasyColab URL: http://insecure.gradio.live"))
    }

    @Test
    fun webViewAcceptMimeTypes_normalizesGradioExtensionsAndUnknownsSafely() {
        assertEquals(listOf("*/*"), normalizeWebViewAcceptMimeTypes(null).toList())
        assertEquals(listOf("*/*"), normalizeWebViewAcceptMimeTypes(emptyArray()).toList())
        assertEquals(
            listOf("image/png", "image/jpeg", "image/webp"),
            normalizeWebViewAcceptMimeTypes(arrayOf(".png,.jpg, .WEBP")).toList()
        )
        assertEquals(
            listOf("image/*", "video/mp4"),
            normalizeWebViewAcceptMimeTypes(arrayOf("image/*", ".mp4")).toList()
        )
        assertEquals(
            listOf("*/*"),
            normalizeWebViewAcceptMimeTypes(arrayOf(".json,.safetensors")).toList()
        )
    }

    @Test
    fun savedGoogleAccountHelpers_hashSortAndFormatConsistently() {
        val k1 = savedAccountVaultFileKey("  Arthur@Example.COM ")
        val k2 = savedAccountVaultFileKey("arthur@example.com")
        assertEquals(16, k1.length)
        assertEquals(k1, k2)
        assertEquals("", savedAccountVaultFileKey("   "))

        val sorted = sortSavedGoogleAccounts(
            listOf(
                SavedGoogleAccountItem("older@gmail.com", lastUsedTs = 100L, lastKnownBalance = 12.5),
                SavedGoogleAccountItem("active@gmail.com", lastUsedTs = 50L, lastKnownBalance = 148.24),
                SavedGoogleAccountItem("newer@gmail.com", lastUsedTs = 200L, lastKnownBalance = null),
                SavedGoogleAccountItem("NEWER@gmail.com", lastUsedTs = 300L, lastKnownBalance = 99.0)
            ),
            activeEmail = "ACTIVE@gmail.com"
        )
        assertEquals(3, sorted.size)
        assertEquals("active@gmail.com", sorted[0].email)
        assertTrue(sorted[0].active)
        assertEquals("NEWER@gmail.com", sorted[1].email)
        assertFalse(sorted[1].active)
        assertEquals("older@gmail.com", sorted[2].email)

        assertEquals("al•••@gmail.com · 148.2 CU", formatSavedAccountLabel("alice@gmail.com", 148.24, maskEmail = true))
        assertEquals("alice@gmail.com · 148.2 CU", formatSavedAccountLabel("alice@gmail.com", 148.24, maskEmail = false))
        assertEquals("al•••@gmail.com", formatSavedAccountLabel("alice@gmail.com", null, maskEmail = true))
    }

    @Test
    fun tabletStudioResponsiveBreakpoints_andAssignmentLabels_matchSpec() {
        assertFalse(isDesktopTabletWidth(412))
        assertFalse(isDesktopTabletWidth(759))
        assertTrue(isDesktopTabletWidth(760))
        assertTrue(isDesktopTabletWidth(1200))

        assertEquals(308, resolveTabletSidebarWidthDp(760))
        assertEquals(308, resolveTabletSidebarWidthDp(1049))
        assertEquals(336, resolveTabletSidebarWidthDp(1050))
        assertEquals(336, resolveTabletSidebarWidthDp(1280))

        assertFalse(shouldDefaultExpandLogPanel(760))
        assertFalse(shouldDefaultExpandLogPanel(1059))
        assertTrue(shouldDefaultExpandLogPanel(1060))
        assertTrue(shouldDefaultExpandLogPanel(1280))

        val item = CloudAssignmentItem(endpoint = "m-hm-abc123def", accelerator = "l4", isCurrent = true)
        assertEquals("123def", item.shortTag)
        assertEquals("L4 (24GB)", item.displayName)
        assertEquals("G4 · RTX PRO 6000 (96GB)", resolveCloudAssignmentDisplayName("g4"))
    }

    @Test
    fun parseIncrementalBootLogChunk_neverSkipsLinesOrWakeUrlOnSingleLinePolls() {
        val lines = listOf(
            "WAKE_LOG: 检测到自有 Google Drive 独立通道，已开启高并发提速模式！",
            "WAKE_LOG: 已通过自定义 OAuth 自动挂载 Google Drive (/content/drive/MyDrive)！",
            "WAKE_LOG: 已切换到云端热更新运行时 (v1.2.0-20261121)！",
            "WAKE_URL:https://b98a8dbb744cf0ab87.gradio.live"
        )
        val collected = mutableListOf<String>()
        var seen = 0
        var terminal = ""
        val sb = StringBuilder()
        for (line in lines) {
            sb.append(line).append('\n')
            val step = parseIncrementalBootLogChunk(sb.toString(), seen)
            collected.addAll(step.newLogLines)
            seen = step.nextSeenCount
            if (step.terminalLine.isNotEmpty()) {
                terminal = step.terminalLine
            }
        }
        assertEquals(
            listOf(
                "检测到自有 Google Drive 独立通道，已开启高并发提速模式！",
                "已通过自定义 OAuth 自动挂载 Google Drive (/content/drive/MyDrive)！",
                "已切换到云端热更新运行时 (v1.2.0-20261121)！"
            ),
            collected
        )
        assertEquals("WAKE_URL:https://b98a8dbb744cf0ab87.gradio.live", terminal)
        assertEquals(4, seen)

        // CRLF + WAKE_ERROR detection
        val errStep = parseIncrementalBootLogChunk("WAKE_LOG: step1\r\nWAKE_ERROR: failed boot\r\n", 0)
        assertEquals(listOf("step1"), errStep.newLogLines)
        assertEquals("WAKE_ERROR: failed boot", errStep.terminalLine)
    }
}
