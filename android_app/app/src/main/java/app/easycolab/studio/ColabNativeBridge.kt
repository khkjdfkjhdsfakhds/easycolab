package app.easycolab.studio

import android.content.Context
import android.net.Uri
import android.util.Base64
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.FormBody
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import java.security.SecureRandom
import java.time.Instant
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.math.roundToInt

data class NativeAuthStatus(
    val ok: Boolean,
    val loggedIn: Boolean,
    val email: String,
    val paidBalance: Double? = null,
    val burnRateHourly: Double? = null,
    val activeAssignments: Int = 0,
    val message: String? = null,
    val error: String? = null,
    val savedAccounts: List<SavedGoogleAccountItem> = emptyList(),
    val needsReauth: Boolean = false,
    val assignments: List<CloudAssignmentItem> = emptyList()
)

data class NativeOAuthSessionRequest(
    val authUrl: String,
    val callbackScheme: String?,
    val redirectUri: String
)

private data class StoredOAuthCredentials(
    var accessToken: String,
    var refreshToken: String,
    var expiryTimestamp: Double,
    var clientId: String,
    var clientSecret: String,
    var scopes: List<String>,
    var email: String
)

private data class RuntimeSessionRecord(
    val name: String,
    val token: String,
    val url: String,
    val endpoint: String,
    val accelerator: String,
    val kernelId: String? = null,
    val sessionId: String? = null
)

class ColabBridgeException(message: String, val httpCode: Int = 0) : Exception(message)

class ColabNativeBridge private constructor(context: Context) {

    companion object {
        @Volatile
        private var INSTANCE: ColabNativeBridge? = null

        fun getInstance(context: Context): ColabNativeBridge =
            INSTANCE ?: synchronized(this) {
                INSTANCE ?: ColabNativeBridge(context.applicationContext).also { INSTANCE = it }
            }

        private val encodedClientIdBytes = intArrayOf(
            109, 108, 110, 106, 98, 108, 106, 111, 107, 98, 111, 106, 119, 108, 43, 40, 110, 42,
            108, 61, 42, 51, 108, 50, 52, 111, 106, 108, 42, 46, 98, 63, 48, 47, 43, 98, 105, 62,
            51, 105, 110, 107, 50, 47, 40, 116, 59, 42, 42, 41, 116, 61, 53, 53, 61, 54, 63, 47,
            41, 63, 40, 57, 53, 52, 46, 63, 52, 46, 116, 57, 53, 55
        )
        private val encodedClientSecretBytes = intArrayOf(
            62, 119, 28, 22, 99, 111, 11, 107, 99, 43, 109, 23, 11, 55, 28, 42, 62, 109, 50, 18, 30, 106, 14, 35
        )

        private fun decodeXor(bytes: IntArray, key: Int = 0x5A): String =
            String(ByteArray(bytes.size) { i -> (bytes[i] xor key).toByte() }, Charsets.UTF_8)
    }

    private val colabDomain = "https://colab.research.google.com"
    private val remoteRedirectUri = "https://sdk.cloud.google.com/applicationdefaultauthcode.html"
    private val publicScopes = listOf(
        "openid",
        "https://www.googleapis.com/auth/userinfo.profile",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/cloud-platform",
        "https://www.googleapis.com/auth/colaboratory",
        "https://www.googleapis.com/auth/drive.file"
    )

    private val secureDir = File(context.filesDir, "easycolab_secure").apply { mkdirs() }
    private val accountsVaultDir = File(secureDir, "accounts").apply { mkdirs() }
    private val credsFile = File(secureDir, "oauth_creds.json")
    private val sessionFile = File(secureDir, "colab_session.json")
    private val customOAuthFile = File(secureDir, "custom_oauth_client.json")
    private val pkceStateFile = File(secureDir, "pkce_state.json")
    private val rcloneDriveConfFile = File(secureDir, "rclone_gdrive.conf")
    private val hfMirrorFile = File(secureDir, "hf_mirror.json")
    private val clientManifestCacheFile = File(secureDir, "client_manifest_cache.json")

    private val mutex = Mutex()
    private var pendingVerifier: String? = null
    private var pendingRedirectUri: String? = null

    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(25, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private fun writeSecureText(file: File, text: String) {
        file.parentFile?.mkdirs()
        file.writeText(text, Charsets.UTF_8)
        try {
            file.setReadable(false, false)
            file.setReadable(true, true)
            file.setWritable(false, false)
            file.setWritable(true, true)
        } catch (_: Exception) {
        }
    }

    fun hasCustomOAuthConfig(): Boolean = customOAuthFile.exists()

    fun hasRcloneDriveConf(): Boolean = !loadRcloneDriveConf().isNullOrEmpty()

    fun loadRcloneDriveConf(): String? {
        if (!rcloneDriveConfFile.exists()) return null
        return try {
            val sanitized = parseAndSanitizeRcloneDriveSection(rcloneDriveConfFile.readText(Charsets.UTF_8))
            sanitized.takeIf { it.isNotEmpty() }
        } catch (_: Exception) {
            null
        }
    }

    fun saveRcloneDriveConf(rawConf: String): Boolean {
        val trimmed = rawConf.trim()
        if (trimmed.isEmpty()) {
            rcloneDriveConfFile.delete()
            return false
        }
        if (trimmed.contains(ADC_PUBLIC_CLIENT_PREFIX)) {
            throw ColabBridgeException(
                L(
                    "检测到公共 ADC 凭证 (764086051850-*)，已拒绝写入。请使用自有 Google Drive OAuth rclone 配置。",
                    "Rejected public ADC client (764086051850-*). Use your own Google Drive OAuth rclone config."
                )
            )
        }
        val sanitized = parseAndSanitizeRcloneDriveSection(trimmed)
        if (sanitized.isEmpty()) {
            throw ColabBridgeException(
                L(
                    "未检测到有效的 [easycolab_gdrive] 配置节",
                    "Missing valid [easycolab_gdrive] section in rclone.conf"
                )
            )
        }
        writeSecureText(rcloneDriveConfFile, sanitized)
        return true
    }

    fun loadHfMirrorConfig(): Pair<String, String> {
        if (!hfMirrorFile.exists()) return "" to ""
        return try {
            val obj = JSONObject(hfMirrorFile.readText(Charsets.UTF_8))
            obj.optString("hf_repo", "").trim() to obj.optString("hf_token", "").trim()
        } catch (_: Exception) {
            "" to ""
        }
    }

    fun hasHfMirrorConfig(): Boolean {
        val (repo, tok) = loadHfMirrorConfig()
        return repo.isNotEmpty() || tok.isNotEmpty()
    }

    fun saveHfMirrorConfig(hfRepo: String, hfToken: String) {
        val cleanRepo = hfRepo.trim()
        val cleanTok = hfToken.trim()
        if (cleanRepo.isEmpty() && cleanTok.isEmpty()) {
            hfMirrorFile.delete()
            return
        }
        val obj = JSONObject()
            .put("hf_repo", cleanRepo)
            .put("hf_token", cleanTok)
        writeSecureText(hfMirrorFile, obj.toString())
    }

    fun clearImportedDriveAndHfConfig() {
        rcloneDriveConfFile.delete()
        hfMirrorFile.delete()
        clientManifestCacheFile.delete()
    }

    fun importPortableConfigJson(rawJson: String): PortableConfigPayload {
        val payload = try {
            parsePortableConfigJson(rawJson)
        } catch (e: Exception) {
            throw ColabBridgeException(
                L("便携配置 JSON 格式无效: ${e.message}", "Invalid portable config JSON: ${e.message}")
            )
        }
        if (payload.rcloneRejectedReason.isNotEmpty()) {
            throw ColabBridgeException(
                L(
                    "rclone 配置未通过校验: ${payload.rcloneRejectedReason}",
                    "rclone config rejected: ${payload.rcloneRejectedReason}"
                )
            )
        }
        if (payload.sanitizedRcloneConf.isNotEmpty()) {
            writeSecureText(rcloneDriveConfFile, payload.sanitizedRcloneConf)
        }
        if (payload.hfRepo.isNotEmpty() || payload.hfToken.isNotEmpty()) {
            val (prevRepo, prevTok) = loadHfMirrorConfig()
            saveHfMirrorConfig(
                hfRepo = payload.hfRepo.ifEmpty { prevRepo },
                hfToken = payload.hfToken.ifEmpty { prevTok }
            )
        }
        return payload
    }

    fun loadCachedClientManifest(): JSONObject? {
        if (!clientManifestCacheFile.exists()) return null
        return try {
            JSONObject(clientManifestCacheFile.readText(Charsets.UTF_8))
        } catch (_: Exception) {
            null
        }
    }

    private fun refreshGoogleOAuthToken(
        clientId: String,
        clientSecret: String,
        refreshToken: String
    ): Pair<String, Double> {
        val form = FormBody.Builder()
            .add("client_id", clientId)
            .add("client_secret", clientSecret)
            .add("refresh_token", refreshToken)
            .add("grant_type", "refresh_token")
            .build()
        val req = Request.Builder()
            .url("https://oauth2.googleapis.com/token")
            .post(form)
            .build()
        httpClient.newCall(req).execute().use { resp ->
            val bodyStr = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw ColabBridgeException(
                    L("刷新 Google Token 失败 (HTTP ${resp.code})", "Failed to refresh Google token (HTTP ${resp.code})"),
                    resp.code
                )
            }
            val json = JSONObject(bodyStr)
            val newToken = json.optString("access_token", "").trim()
            if (newToken.isEmpty()) throw ColabBridgeException("Empty refreshed token")
            val expiresIn = json.optDouble("expires_in", 3500.0)
            return newToken to expiresIn
        }
    }

    private fun driveApiSearchFirstId(accessToken: String, query: String): String? {
        val url = "https://www.googleapis.com/drive/v3/files".toHttpUrl().newBuilder()
            .addQueryParameter("q", query)
            .addQueryParameter("fields", "files(id,name,modifiedTime)")
            .addQueryParameter("orderBy", "modifiedTime desc")
            .addQueryParameter("pageSize", "10")
            .addQueryParameter("supportsAllDrives", "true")
            .addQueryParameter("includeItemsFromAllDrives", "true")
            .build()
        val req = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .header("Accept", "application/json")
            .get()
            .build()
        httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) {
                throw ColabBridgeException("Drive API search failed (HTTP ${resp.code})", resp.code)
            }
            val arr = JSONObject(resp.body?.string().orEmpty()).optJSONArray("files") ?: return null
            return arr.optJSONObject(0)?.optString("id", "")?.trim()?.takeIf { it.isNotEmpty() }
        }
    }

    private fun driveApiDownloadMedia(accessToken: String, fileId: String): String {
        val url = "https://www.googleapis.com/drive/v3/files/$fileId".toHttpUrl().newBuilder()
            .addQueryParameter("alt", "media")
            .addQueryParameter("supportsAllDrives", "true")
            .build()
        val req = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) {
                throw ColabBridgeException("Drive API download failed (HTTP ${resp.code})", resp.code)
            }
            return resp.body?.string().orEmpty()
        }
    }

    suspend fun fetchDriveClientManifest(): JSONObject? = withContext(Dispatchers.IO) {
        val accessToken = resolveDriveAccessToken() ?: return@withContext loadCachedClientManifest()
        try {
            val driveFolderId = driveApiSearchFirstId(
                accessToken,
                "'root' in parents and name = 'EasyColab_Drive' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
            ) ?: driveApiSearchFirstId(
                accessToken,
                "name = 'EasyColab_Drive' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
            ) ?: return@withContext loadCachedClientManifest()

            val runtimeFolderId = driveApiSearchFirstId(
                accessToken,
                "'$driveFolderId' in parents and name = 'EasyColab_Runtime' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
            ) ?: return@withContext loadCachedClientManifest()

            val manifestFileId = driveApiSearchFirstId(
                accessToken,
                "'$runtimeFolderId' in parents and name = 'client_manifest.json' and trashed = false"
            ) ?: return@withContext loadCachedClientManifest()

            val rawText = driveApiDownloadMedia(accessToken, manifestFileId).trim()
            if (rawText.isEmpty()) return@withContext loadCachedClientManifest()
            val parsed = JSONObject(rawText)
            writeSecureText(clientManifestCacheFile, parsed.toString())
            parsed
        } catch (_: Exception) {
            loadCachedClientManifest()
        }
    }

    private suspend fun resolveDriveAccessToken(): String? {
        loadRcloneDriveConf()?.let { confText ->
            extractRcloneDriveCredentials(confText)?.let { rcCreds ->
                if (rcCreds.refreshToken.isNotEmpty()) {
                    try {
                        val (tok, _) = refreshGoogleOAuthToken(
                            clientId = rcCreds.clientId,
                            clientSecret = rcCreds.clientSecret,
                            refreshToken = rcCreds.refreshToken
                        )
                        return tok
                    } catch (_: Exception) {
                    }
                }
                if (rcCreds.accessToken.isNotEmpty()) {
                    return rcCreds.accessToken
                }
            }
        }
        val stored = loadCredentials() ?: return null
        if (stored.clientId.startsWith(ADC_PUBLIC_CLIENT_PREFIX)) return null
        if (stored.scopes.none { it.endsWith("/drive") || it.contains("drive.file") }) return null
        return try {
            validAccessToken().accessToken.takeIf { it.isNotEmpty() }
        } catch (_: Exception) {
            null
        }
    }

    private fun loadActiveOAuthClient(): Pair<String, String> {
        if (customOAuthFile.exists()) {
            try {
                val obj = JSONObject(customOAuthFile.readText(Charsets.UTF_8))
                val cid = obj.optString("client_id", "")
                val sec = obj.optString("client_secret", "")
                if (cid.isNotBlank() && sec.isNotBlank()) return cid to sec
            } catch (_: Exception) {
            }
        }
        return decodeXor(encodedClientIdBytes) to decodeXor(encodedClientSecretBytes)
    }

    suspend fun saveCustomOAuthJson(rawJson: String): Boolean = withContext(Dispatchers.IO) {
        val trimmed = rawJson.trim()
        if (trimmed.isEmpty()) {
            customOAuthFile.delete()
            return@withContext false
        }
        val root = JSONObject(trimmed)
        val inner = root.optJSONObject("installed") ?: root.optJSONObject("web") ?: root
        val cid = inner.optString("client_id", "").trim()
        val sec = inner.optString("client_secret", "").trim()
        if (cid.isEmpty() || sec.isEmpty()) {
            throw ColabBridgeException(L("JSON 中缺少 client_id 或 client_secret", "Missing client_id or client_secret in JSON"))
        }
        val saved = JSONObject().put("client_id", cid).put("client_secret", sec)
        writeSecureText(customOAuthFile, saved.toString())
        true
    }

    private fun credentialsToJson(creds: StoredOAuthCredentials): JSONObject =
        JSONObject()
            .put("accessToken", creds.accessToken)
            .put("refreshToken", creds.refreshToken)
            .put("expiryTimestamp", creds.expiryTimestamp)
            .put("clientId", creds.clientId)
            .put("clientSecret", creds.clientSecret)
            .put("scopes", JSONArray(creds.scopes))
            .put("email", creds.email)

    private fun credentialsFromJson(obj: JSONObject?): StoredOAuthCredentials? {
        if (obj == null) return null
        return StoredOAuthCredentials(
            accessToken = obj.optString("accessToken", ""),
            refreshToken = obj.optString("refreshToken", ""),
            expiryTimestamp = obj.optDouble("expiryTimestamp", 0.0),
            clientId = obj.optString("clientId", ""),
            clientSecret = obj.optString("clientSecret", ""),
            scopes = obj.optJSONArray("scopes")?.toStringList() ?: publicScopes,
            email = obj.optString("email", "")
        )
    }

    private fun sessionToJson(rec: RuntimeSessionRecord): JSONObject =
        JSONObject()
            .put("name", rec.name)
            .put("token", rec.token)
            .put("url", rec.url)
            .put("endpoint", rec.endpoint)
            .put("accelerator", rec.accelerator)
            .put("kernelId", rec.kernelId ?: JSONObject.NULL)
            .put("sessionId", rec.sessionId ?: JSONObject.NULL)

    private fun sessionFromJson(obj: JSONObject?): RuntimeSessionRecord? {
        if (obj == null) return null
        val ep = obj.optString("endpoint", "")
        if (ep.isEmpty()) return null
        return RuntimeSessionRecord(
            name = obj.optString("name", "easycolab"),
            token = obj.optString("token", ""),
            url = obj.optString("url", ""),
            endpoint = ep,
            accelerator = obj.optString("accelerator", "L4"),
            kernelId = obj.optStringOrNull("kernelId"),
            sessionId = obj.optStringOrNull("sessionId")
        )
    }

    private fun saveCredentials(creds: StoredOAuthCredentials) {
        writeSecureText(credsFile, credentialsToJson(creds).toString())
    }

    private fun loadCredentials(): StoredOAuthCredentials? {
        if (!credsFile.exists()) return null
        return try {
            credentialsFromJson(JSONObject(credsFile.readText(Charsets.UTF_8)))
        } catch (_: Exception) {
            null
        }
    }

    private fun loadSessionRecord(): RuntimeSessionRecord? {
        if (!sessionFile.exists()) return null
        return try {
            sessionFromJson(JSONObject(sessionFile.readText(Charsets.UTF_8)))
        } catch (_: Exception) {
            null
        }
    }

    fun currentSessionEndpoint(): String? = loadSessionRecord()?.endpoint?.takeIf { it.isNotBlank() }

    private fun saveSessionRecord(rec: RuntimeSessionRecord?) {
        if (rec == null) {
            sessionFile.delete()
            return
        }
        writeSecureText(sessionFile, sessionToJson(rec).toString())
    }

    private fun accountVaultFileFor(email: String): File? {
        val key = savedAccountVaultFileKey(email)
        return if (key.isEmpty()) null else File(accountsVaultDir, "$key.json")
    }

    private fun saveAccountToVault(
        creds: StoredOAuthCredentials,
        balance: Double? = null,
        session: RuntimeSessionRecord? = null,
        preserveExistingSessionIfNull: Boolean = false
    ) {
        val cleanEmail = creds.email.trim()
        if (cleanEmail.isEmpty()) return
        val targetFile = accountVaultFileFor(cleanEmail) ?: return
        var existingBalance: Double? = null
        var existingSessionObj: JSONObject? = null
        if (targetFile.exists()) {
            try {
                val prev = JSONObject(targetFile.readText(Charsets.UTF_8))
                existingBalance = prev.optDoubleOrNull("last_known_balance")
                existingSessionObj = prev.optJSONObject("session")
            } catch (_: Exception) {
            }
        }
        val finalBalance = balance ?: existingBalance
        val finalSessionObj = when {
            session != null -> sessionToJson(session)
            preserveExistingSessionIfNull -> existingSessionObj
            else -> null
        }
        val entry = JSONObject()
            .put("email", cleanEmail)
            .put("creds", credentialsToJson(creds.copy(email = cleanEmail)))
            .put("last_used_ts", System.currentTimeMillis() / 1000L)
            .put("last_known_balance", finalBalance ?: JSONObject.NULL)
            .put("session", finalSessionObj ?: JSONObject.NULL)
        writeSecureText(targetFile, entry.toString())
    }

    fun listSavedAccounts(activeEmailOverride: String? = null): List<SavedGoogleAccountItem> {
        val activeEmail = activeEmailOverride ?: loadCredentials()?.email.orEmpty()
        val files = accountsVaultDir.listFiles { f -> f.isFile && f.name.endsWith(".json") } ?: emptyArray()
        val parsed = files.mapNotNull { f ->
            try {
                val obj = JSONObject(f.readText(Charsets.UTF_8))
                val email = obj.optString("email", "").trim()
                if (email.isEmpty()) return@mapNotNull null
                SavedGoogleAccountItem(
                    email = email,
                    lastUsedTs = obj.optLong("last_used_ts", 0L),
                    lastKnownBalance = obj.optDoubleOrNull("last_known_balance")
                )
            } catch (_: Exception) {
                null
            }
        }
        return sortSavedGoogleAccounts(parsed, activeEmail)
    }

    suspend fun logout(): List<SavedGoogleAccountItem> = withContext(Dispatchers.IO) {
        mutex.withLock {
            loadCredentials()?.takeIf { it.email.isNotBlank() }?.let { activeCreds ->
                saveAccountToVault(activeCreds, session = loadSessionRecord(), preserveExistingSessionIfNull = false)
            }
            credsFile.delete()
            sessionFile.delete()
            pkceStateFile.delete()
            pendingVerifier = null
            pendingRedirectUri = null
        }
        listSavedAccounts("")
    }

    private fun base64UrlNoPad(bytes: ByteArray): String =
        Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)

    suspend fun generateAuthSession(preferCustomScheme: Boolean = true): NativeOAuthSessionRequest =
        withContext(Dispatchers.IO) {
            mutex.withLock {
                val rng = SecureRandom()
                val verifierBytes = ByteArray(36).also { rng.nextBytes(it) }
                val verifier = base64UrlNoPad(verifierBytes)
                val challenge = base64UrlNoPad(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.UTF_8)))
                val stateStr = base64UrlNoPad(ByteArray(18).also { rng.nextBytes(it) })

                val (clientId, _) = loadActiveOAuthClient()
                val suffix = ".apps.googleusercontent.com"
                val callbackScheme: String?
                val redirectUri: String

                if (preferCustomScheme && clientId.endsWith(suffix) && !hasCustomOAuthConfig()) {
                    val prefix = clientId.removeSuffix(suffix)
                    callbackScheme = "com.googleusercontent.apps.$prefix"
                    redirectUri = "$callbackScheme:/oauth2redirect"
                } else {
                    callbackScheme = null
                    redirectUri = remoteRedirectUri
                }

                pendingVerifier = verifier
                pendingRedirectUri = redirectUri
                writeSecureText(
                    pkceStateFile,
                    JSONObject().put("verifier", verifier).put("redirectUri", redirectUri).toString()
                )

                val urlBuilder = "https://accounts.google.com/o/oauth2/v2/auth".toHttpUrl().newBuilder()
                    .addQueryParameter("response_type", "code")
                    .addQueryParameter("client_id", clientId)
                    .addQueryParameter("redirect_uri", redirectUri)
                    .addQueryParameter("scope", publicScopes.joinToString(" "))
                    .addQueryParameter("state", stateStr)
                    .addQueryParameter("code_challenge", challenge)
                    .addQueryParameter("code_challenge_method", "S256")
                    .addQueryParameter("prompt", "select_account consent")
                    .addQueryParameter("access_type", "offline")

                if (callbackScheme == null) {
                    urlBuilder.addQueryParameter("token_usage", "remote")
                }

                NativeOAuthSessionRequest(
                    authUrl = urlBuilder.build().toString(),
                    callbackScheme = callbackScheme,
                    redirectUri = redirectUri
                )
            }
        }

    suspend fun exchangeAuthCode(rawInput: String, overrideRedirectUri: String? = null): NativeAuthStatus =
        withContext(Dispatchers.IO) {
            val trimmed = rawInput.trim()
            if (trimmed.isEmpty()) {
                return@withContext NativeAuthStatus(ok = false, loggedIn = false, email = "", error = "Empty code")
            }

            var code = trimmed
            if (trimmed.contains(":/") || trimmed.contains("code=") || trimmed.contains("error=")) {
                try {
                    val uri = Uri.parse(trimmed)
                    val oauthErr = uri.getQueryParameter("error")
                    if (!oauthErr.isNullOrEmpty()) {
                        return@withContext NativeAuthStatus(ok = false, loggedIn = false, email = "", error = oauthErr)
                    }
                    val extracted = uri.getQueryParameter("code")
                    if (!extracted.isNullOrEmpty()) {
                        code = extracted
                    }
                } catch (_: Exception) {
                }
            }

            var persistedVerifier: String? = null
            var persistedRedirect: String? = null
            if (pkceStateFile.exists()) {
                try {
                    val st = JSONObject(pkceStateFile.readText(Charsets.UTF_8))
                    persistedVerifier = st.optStringOrNull("verifier")
                    persistedRedirect = st.optStringOrNull("redirectUri")
                } catch (_: Exception) {
                }
            }

            val verifier = pendingVerifier ?: persistedVerifier ?: ""
            val activeRedirectUri = overrideRedirectUri ?: pendingRedirectUri ?: persistedRedirect ?: remoteRedirectUri
            val (clientId, clientSecret) = loadActiveOAuthClient()

            val formBuilder = FormBody.Builder()
                .add("code", code)
                .add("client_id", clientId)
                .add("client_secret", clientSecret)
                .add("redirect_uri", activeRedirectUri)
                .add("grant_type", "authorization_code")
            if (verifier.isNotEmpty()) {
                formBuilder.add("code_verifier", verifier)
            }

            val req = Request.Builder()
                .url("https://oauth2.googleapis.com/token")
                .post(formBuilder.build())
                .build()

            try {
                httpClient.newCall(req).execute().use { resp ->
                    val bodyStr = resp.body?.string().orEmpty()
                    val json = try { JSONObject(bodyStr) } catch (_: Exception) { null }
                    if (!resp.isSuccessful || json == null || !json.has("access_token")) {
                        val errDesc = json?.optStringOrNull("error_description")
                            ?: json?.optStringOrNull("error")
                            ?: "HTTP ${resp.code}"
                        return@withContext NativeAuthStatus(ok = false, loggedIn = false, email = "", error = errDesc)
                    }

                    val accessToken = json.optString("access_token", "")
                    val refreshToken = json.optStringOrNull("refresh_token")?.takeIf { it.isNotEmpty() }
                        ?: loadCredentials()?.refreshToken.orEmpty()
                    val expiresIn = json.optDouble("expires_in", 3500.0)
                    val scopeStr = json.optString("scope", publicScopes.joinToString(" "))
                    val email = fetchUserEmail(accessToken)

                    mutex.withLock {
                        saveSessionRecord(null)
                        pkceStateFile.delete()
                        pendingVerifier = null
                        pendingRedirectUri = null
                        val stored = StoredOAuthCredentials(
                            accessToken = accessToken,
                            refreshToken = refreshToken,
                            expiryTimestamp = System.currentTimeMillis() / 1000.0 + expiresIn - 60.0,
                            clientId = clientId,
                            clientSecret = clientSecret,
                            scopes = scopeStr.split(" ").filter { it.isNotBlank() },
                            email = email
                        )
                        saveCredentials(stored)
                        saveAccountToVault(stored, balance = null, session = null, preserveExistingSessionIfNull = false)
                    }
                }
                fetchAuthStatus()
            } catch (e: Exception) {
                NativeAuthStatus(ok = false, loggedIn = false, email = "", error = e.message ?: "Network error")
            }
        }

    private fun fetchUserEmail(accessToken: String): String {
        return try {
            val req = Request.Builder()
                .url("https://www.googleapis.com/oauth2/v2/userinfo")
                .header("Authorization", "Bearer $accessToken")
                .build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return ""
                JSONObject(resp.body?.string().orEmpty()).optString("email", "").trim()
            }
        } catch (_: Exception) {
            ""
        }
    }

    private suspend fun validAccessToken(): StoredOAuthCredentials = withContext(Dispatchers.IO) {
        mutex.withLock {
            val creds = loadCredentials() ?: throw ColabBridgeException(L("尚未绑定 Google 账号", "Google account not bound"))
            val nowSec = System.currentTimeMillis() / 1000.0
            if (nowSec < creds.expiryTimestamp && creds.accessToken.isNotEmpty()) {
                return@withLock creds
            }
            if (creds.refreshToken.isEmpty()) {
                throw ColabBridgeException(L("登录凭证已过期，请重新绑定账号", "Session expired, please sign in again"))
            }
            val (newToken, expiresIn) = refreshGoogleOAuthToken(creds.clientId, creds.clientSecret, creds.refreshToken)
            creds.accessToken = newToken
            creds.expiryTimestamp = System.currentTimeMillis() / 1000.0 + expiresIn - 60.0
            if (creds.email.isEmpty()) {
                creds.email = fetchUserEmail(newToken)
            }
            saveCredentials(creds)
            creds
        }
    }

    private fun stripXssi(text: String): String {
        if (text.startsWith(")]}'\n")) return text.substring(5)
        if (text.startsWith(")]}'")) return text.substring(4).trim()
        return text
    }

    private suspend fun colabTunnelRequest(
        path: String,
        method: String = "GET",
        queryParams: List<Pair<String, String>> = emptyList(),
        extraHeaders: Map<String, String> = emptyMap()
    ): JSONObject = withContext(Dispatchers.IO) {
        val creds = validAccessToken()
        val urlBuilder = (colabDomain + path).toHttpUrl().newBuilder()
        var hasAuthUser = false
        for ((k, v) in queryParams) {
            if (k == "authuser") hasAuthUser = true
            urlBuilder.addQueryParameter(k, v)
        }
        if (!hasAuthUser) urlBuilder.addQueryParameter("authuser", "0")

        val reqBuilder = Request.Builder()
            .url(urlBuilder.build())
            .header("Authorization", "Bearer ${creds.accessToken}")
            .header("Accept", "application/json")
            .header("X-Colab-Client-Agent", "colab-cli")

        for ((k, v) in extraHeaders) reqBuilder.header(k, v)
        if (method == "POST") {
            reqBuilder.post(ByteArray(0).toRequestBody(null))
        } else {
            reqBuilder.get()
        }

        httpClient.newCall(reqBuilder.build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                if (resp.code == 412) {
                    throw ColabBridgeException(
                        L("当前账号活跃 Colab 实例已达上限 (HTTP 412)，请先释放已有实例", "Too many active Colab instances (HTTP 412). Terminate existing VMs first."),
                        412
                    )
                }
                throw ColabBridgeException("HTTP ${resp.code}: ${raw.take(200)}", resp.code)
            }
            val clean = stripXssi(raw).trim()
            if (clean.isEmpty()) JSONObject() else try { JSONObject(clean) } catch (_: Exception) { JSONObject() }
        }
    }

    suspend fun fetchAuthStatus(): NativeAuthStatus = withContext(Dispatchers.IO) {
        val stored = loadCredentials() ?: return@withContext NativeAuthStatus(
            ok = true,
            loggedIn = false,
            email = "",
            savedAccounts = listSavedAccounts("")
        )
        try {
            val creds = validAccessToken()
            val ccu = colabTunnelRequest("/tun/m/ccu-info")
            val bal = ccu.optDouble("currentBalance", 0.0)
            val rate = ccu.optDouble("consumptionRateHourly", 0.0)
            val count = ccu.optInt("assignmentsCount", 0)
            val roundedBal = (bal * 100.0).roundToInt() / 100.0
            val currentEp = loadSessionRecord()?.endpoint
            val assignmentItems = if (count > 0) {
                try {
                    listAssignments().mapNotNull { obj ->
                        val ep = obj.optString("endpoint", "").trim()
                        if (ep.isEmpty()) null
                        else CloudAssignmentItem(
                            endpoint = ep,
                            accelerator = obj.optString("accelerator", "").trim(),
                            isCurrent = !currentEp.isNullOrBlank() && ep == currentEp
                        )
                    }
                } catch (_: Exception) {
                    emptyList()
                }
            } else {
                emptyList()
            }
            mutex.withLock {
                saveAccountToVault(creds, balance = roundedBal, session = loadSessionRecord(), preserveExistingSessionIfNull = true)
            }
            NativeAuthStatus(
                ok = true,
                loggedIn = true,
                email = creds.email,
                paidBalance = roundedBal,
                burnRateHourly = (rate * 100.0).roundToInt() / 100.0,
                activeAssignments = count,
                savedAccounts = listSavedAccounts(creds.email),
                assignments = assignmentItems
            )
        } catch (e: ColabBridgeException) {
            if (e.message?.contains("绑定") == true || e.message?.contains("bound") == true) {
                NativeAuthStatus(ok = true, loggedIn = false, email = "", savedAccounts = listSavedAccounts(""))
            } else {
                val isTokenExpired = e.httpCode in setOf(400, 401) ||
                    e.message?.contains("过期") == true ||
                    e.message?.contains("expired", ignoreCase = true) == true
                NativeAuthStatus(
                    ok = false,
                    loggedIn = !isTokenExpired,
                    email = stored.email,
                    error = e.message,
                    savedAccounts = listSavedAccounts(stored.email),
                    needsReauth = isTokenExpired
                )
            }
        } catch (e: Exception) {
            NativeAuthStatus(
                ok = false,
                loggedIn = true,
                email = stored.email,
                error = e.message,
                savedAccounts = listSavedAccounts(stored.email)
            )
        }
    }

    suspend fun switchSavedAccount(email: String): NativeAuthStatus = withContext(Dispatchers.IO) {
        val targetEmail = email.trim()
        if (targetEmail.isEmpty()) {
            return@withContext NativeAuthStatus(
                ok = false,
                loggedIn = false,
                email = "",
                error = "Empty email",
                savedAccounts = listSavedAccounts()
            )
        }
        val loadedTuple: Pair<StoredOAuthCredentials, RuntimeSessionRecord?>? = mutex.withLock {
            loadCredentials()?.takeIf { it.email.isNotBlank() && !it.email.equals(targetEmail, ignoreCase = true) }?.let { prevCreds ->
                saveAccountToVault(prevCreds, session = loadSessionRecord(), preserveExistingSessionIfNull = false)
            }
            val targetFile = accountVaultFileFor(targetEmail)
            if (targetFile == null || !targetFile.exists()) {
                return@withLock null
            }
            try {
                val entry = JSONObject(targetFile.readText(Charsets.UTF_8))
                val targetCreds = credentialsFromJson(entry.optJSONObject("creds")) ?: return@withLock null
                val targetSession = sessionFromJson(entry.optJSONObject("session"))
                saveCredentials(targetCreds)
                saveSessionRecord(targetSession)
                pkceStateFile.delete()
                pendingVerifier = null
                pendingRedirectUri = null
                targetCreds to targetSession
            } catch (_: Exception) {
                null
            }
        }
        if (loadedTuple == null) {
            return@withContext NativeAuthStatus(
                ok = false,
                loggedIn = false,
                email = "",
                error = L("未找到已记住的账号: $targetEmail", "Saved account not found: $targetEmail"),
                savedAccounts = listSavedAccounts()
            )
        }
        val status = fetchAuthStatus()
        if (status.needsReauth) {
            mutex.withLock {
                credsFile.delete()
                sessionFile.delete()
            }
            return@withContext status.copy(
                loggedIn = false,
                email = targetEmail,
                savedAccounts = listSavedAccounts(""),
                needsReauth = true
            )
        }
        status
    }

    suspend fun removeSavedAccount(email: String): NativeAuthStatus = withContext(Dispatchers.IO) {
        val targetEmail = email.trim()
        val removedActive = mutex.withLock {
            accountVaultFileFor(targetEmail)?.delete()
            val cur = loadCredentials()
            val wasActive = cur != null && cur.email.equals(targetEmail, ignoreCase = true)
            if (wasActive) {
                credsFile.delete()
                sessionFile.delete()
                pkceStateFile.delete()
                pendingVerifier = null
                pendingRedirectUri = null
            }
            wasActive
        }
        if (removedActive || loadCredentials() == null) {
            NativeAuthStatus(
                ok = true,
                loggedIn = false,
                email = "",
                savedAccounts = listSavedAccounts("")
            )
        } else {
            fetchAuthStatus()
        }
    }

    private suspend fun listAssignments(): List<JSONObject> {
        val res = colabTunnelRequest("/tun/m/assignments")
        val arr = res.optJSONArray("assignments") ?: return emptyList()
        return (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }
    }

    private suspend fun unassignEndpoint(endpoint: String): Boolean {
        if (endpoint.isEmpty()) return false
        return try {
            val getResp = colabTunnelRequest("/tun/m/unassign/$endpoint", method = "GET")
            val xsrf = getResp.optString("token", "")
            if (xsrf.isNotEmpty()) {
                colabTunnelRequest(
                    "/tun/m/unassign/$endpoint",
                    method = "POST",
                    extraHeaders = mapOf("X-Goog-Colab-Token" to xsrf)
                )
                true
            } else {
                false
            }
        } catch (_: Exception) {
            false
        }
    }

    private suspend fun unassignEndpointsAndWaitQuotaRelease(endpoints: List<String>, waitMs: Long = 8_000L): Int {
        val uniqueEps = endpoints.filter { it.isNotBlank() }.distinct()
        if (uniqueEps.isEmpty()) return 0
        var stoppedCount = 0
        for (ep in uniqueEps) {
            if (unassignEndpoint(ep)) stoppedCount += 1
        }
        if (waitMs > 0L) {
            val deadline = System.currentTimeMillis() + waitMs
            val targetSet = uniqueEps.toSet()
            while (System.currentTimeMillis() < deadline) {
                val remaining = try {
                    listAssignments().mapNotNull { it.optString("endpoint", "").takeIf(String::isNotBlank) }.toSet()
                } catch (_: Exception) {
                    break
                }
                if (remaining.intersect(targetSet).isEmpty()) break
                delay(1500)
            }
        }
        return stoppedCount
    }

    private fun probeServerLogExists(session: RuntimeSessionRecord): Boolean {
        val base = session.url.trimEnd('/')
        if (base.isEmpty()) return false
        val url = "$base/api/contents/content/easycolab_server.log".toHttpUrl().newBuilder()
            .addQueryParameter("authuser", "0")
            .addQueryParameter("colab-runtime-proxy-token", session.token)
            .addQueryParameter("content", "0")
            .build()
        val req = Request.Builder()
            .url(url)
            .header("Accept", "application/json")
            .header("X-Colab-Client-Agent", "vscode")
            .header("X-Colab-Runtime-Proxy-Token", session.token)
            .header("Authorization", "Bearer ${session.token}")
            .get()
            .build()
        return try {
            val shortClient = httpClient.newBuilder().readTimeout(5, TimeUnit.SECONDS).build()
            shortClient.newCall(req).execute().use { it.code == 200 }
        } catch (_: Exception) {
            false
        }
    }

    private suspend fun flushAndStopKernelForSession(rec: RuntimeSessionRecord, adminPassword: String) {
        if (rec.url.isBlank() || rec.token.isBlank() || !probeServerLogExists(rec)) return
        var authStageRemote: String? = null
        if (adminPassword.isNotBlank()) {
            try {
                val stageName = ".easycolab-stop-" + UUID.randomUUID().toString().replace("-", "")
                uploadFileToColab(rec, adminPassword.toByteArray(Charsets.UTF_8), "content/$stageName")
                authStageRemote = "/content/$stageName"
            } catch (_: Exception) {
            }
        }
        val flushCode = """
            import base64, json, os, time, urllib.request
            _auth_hdr = ""
            _stage = ${if (authStageRemote != null) "\"$authStageRemote\"" else "None"}
            if _stage and os.path.exists(_stage):
                try:
                    with open(_stage, "r", encoding="utf-8") as _sf:
                        _pw = _sf.read().strip()
                    if _pw:
                        _auth_hdr = "Basic " + base64.b64encode(f"easycolab:{_pw}".encode("utf-8")).decode("ascii")
                finally:
                    try:
                        os.unlink(_stage)
                    except OSError:
                        pass
            _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _port, _use_auth in ((7860, True), (27860, False)):
                try:
                    _hdrs = {"Content-Type": "application/json"}
                    if _use_auth and _auth_hdr:
                        _hdrs["Authorization"] = _auth_hdr
                    _opener.open(
                        urllib.request.Request(
                            f"http://127.0.0.1:{_port}/minimax_api/comfyui/sync_drive",
                            data=b"{}",
                            headers=_hdrs,
                            method="POST",
                        ),
                        timeout=15,
                    )
                    break
                except Exception:
                    pass
            try:
                os.sync()
            except Exception:
                pass
            def _rc_post(ep, payload=None):
                req = urllib.request.Request(
                    f"http://127.0.0.1:5572/{ep}",
                    data=json.dumps(payload or {}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _opener.open(req, timeout=2) as resp:
                    return json.loads(resp.read().decode("utf-8") or "{}")
            try:
                _deadline = time.time() + 12.0
                while time.time() < _deadline:
                    _q = _rc_post("vfs/queue").get("queue") or []
                    for _item in _q:
                        if not _item.get("uploading") and float(_item.get("expiry") or 0) > 0 and "id" in _item:
                            try:
                                _rc_post("vfs/queue-set-expiry", {"id": _item["id"], "expiry": -1000000000})
                            except Exception:
                                pass
                    _dc = _rc_post("vfs/stats").get("diskCache") or {}
                    if int(_dc.get("uploadsInProgress") or 0) == 0 and int(_dc.get("uploadsQueued") or 0) == 0 and not _q:
                        break
                    time.sleep(0.4)
            except Exception:
                pass
        """.trimIndent()
        try {
            executeCodeOnKernel(rec, flushCode, timeoutMs = 30_000L)
        } catch (_: Exception) {
        }
        rec.kernelId?.takeIf { it.isNotBlank() }?.let { kid ->
            deleteRemoteKernel(rec, kid)
        }
    }

    suspend fun releaseAssignment(endpoint: String, adminPassword: String = ""): Pair<NativeAuthStatus, Boolean> =
        withContext(Dispatchers.IO) {
            if (loadCredentials() == null) {
                return@withContext NativeAuthStatus(ok = false, loggedIn = false, email = "", error = "Not logged in") to false
            }
            val targetEp = endpoint.trim()
            if (targetEp.isEmpty()) {
                return@withContext fetchAuthStatus() to false
            }
            var releasedCurrent = false
            loadSessionRecord()?.let { rec ->
                if (rec.endpoint == targetEp) {
                    releasedCurrent = true
                    flushAndStopKernelForSession(rec, adminPassword)
                    saveSessionRecord(null)
                }
            }
            unassignEndpointsAndWaitQuotaRelease(listOf(targetEp), waitMs = 6_000L)
            fetchAuthStatus() to releasedCurrent
        }

    suspend fun stopAll(adminPassword: String = ""): NativeAuthStatus = withContext(Dispatchers.IO) {
        if (loadCredentials() == null) {
            return@withContext NativeAuthStatus(ok = false, loggedIn = false, email = "", error = "Not logged in")
        }
        val endpointsToRelease = mutableListOf<String>()
        loadSessionRecord()?.let { rec ->
            flushAndStopKernelForSession(rec, adminPassword)
            if (rec.endpoint.isNotBlank()) endpointsToRelease.add(rec.endpoint)
            saveSessionRecord(null)
        }

        try {
            for (item in listAssignments()) {
                val ep = item.optString("endpoint", "")
                if (ep.isNotEmpty()) endpointsToRelease.add(ep)
            }
        } catch (_: Exception) {
        }

        val stoppedCount = unassignEndpointsAndWaitQuotaRelease(endpointsToRelease, waitMs = 8_000L)
        val st = fetchAuthStatus()
        val rate = st.burnRateHourly ?: 0.0
        st.copy(
            message = L(
                "已彻底释放全部云端实例 ($stoppedCount 台)！当前计费速率: ${String.format(Locale.US, "%.2f", rate)} CU/h",
                "Terminated all cloud instances ($stoppedCount). Current burn rate: ${String.format(Locale.US, "%.2f", rate)} CU/h"
            )
        )
    }

    private fun webSafeNotebookHash(): String {
        val s = UUID.randomUUID().toString().lowercase(Locale.US).replace("-", "_")
        return s + ".".repeat((44 - s.length).coerceAtLeast(0))
    }

    private fun sessionFromAssignmentJson(
        obj: JSONObject,
        existing: RuntimeSessionRecord? = null
    ): RuntimeSessionRecord? {
        val ep = obj.optString("endpoint", "").trim()
        val acc = obj.optString("accelerator", "").trim()
        val proxy = obj.optJSONObject("runtimeProxyInfo") ?: return null
        val tok = proxy.optString("token", "").trim()
        val url = proxy.optString("url", "").trim()
        if (ep.isEmpty() || tok.isEmpty() || url.isEmpty()) return null
        val sameEp = existing != null && existing.endpoint == ep
        return RuntimeSessionRecord(
            name = existing?.name?.takeIf { it.isNotBlank() } ?: "easycolab",
            token = tok,
            url = url,
            endpoint = ep,
            accelerator = acc.ifEmpty { existing?.accelerator ?: "L4" },
            kernelId = if (sameEp) existing?.kernelId else null,
            sessionId = if (sameEp && !existing?.sessionId.isNullOrBlank()) existing?.sessionId else UUID.randomUUID().toString().lowercase(Locale.US)
        )
    }

    private suspend fun tryAdoptMatchingCloudAssignment(requestedAccel: String): RuntimeSessionRecord? {
        val assignments = try { listAssignments() } catch (_: Exception) { return null }
        for (a in assignments) {
            val acc = a.optString("accelerator", "")
            if (acc.equals(requestedAccel, ignoreCase = true)) {
                val rec = sessionFromAssignmentJson(a) ?: continue
                saveSessionRecord(rec)
                return rec
            }
        }
        return null
    }

    private suspend fun allocateFreshSession(
        gpuType: String,
        onLog: (String) -> Unit,
        maxAttempts: Int = 3
    ): RuntimeSessionRecord {
        val reqSpec = resolveColabGpuRequestSpec(gpuType)
        val accel = reqSpec.accelerator
        val shapeCandidates = reqSpec.shapes
        val rejected400Shapes = mutableSetOf<String?>()
        val nbhByShape = mutableMapOf<String?, String>()
        val gpuDesc = reqSpec.displayLabel
        onLog(L("正在向 Google Colab 申请分配 $gpuDesc 实例...", "Requesting $gpuDesc instance from Google Colab..."))

        suspend fun performAssign(shape: String?, nbh: String): JSONObject {
            val q = mutableListOf(
                "nbh" to nbh,
                "variant" to "GPU",
                "accelerator" to accel
            )
            if (!shape.isNullOrEmpty()) q.add("shape" to shape)
            val getResp = colabTunnelRequest("/tun/m/assign", method = "GET", queryParams = q)
            if (getResp.has("runtimeProxyInfo")) return getResp
            val xsrf = getResp.optString("token", "")
            if (xsrf.isEmpty()) {
                throw ColabBridgeException(L("未能获取实例分配令牌，请检查账号 CU 余额", "Failed to obtain assignment token. Check CU balance."))
            }
            return colabTunnelRequest(
                "/tun/m/assign",
                method = "POST",
                queryParams = q,
                extraHeaders = mapOf("X-Goog-Colab-Token" to xsrf)
            )
        }

        val effectiveMaxAttempts = maxAttempts.coerceAtLeast(1)
        val retryDelays = listOf(6_000L, 10_000L)
        var attempt = 0
        var shapeIdx = 0
        var cleaned412Orphans = false
        var lastErrTag = "HTTP 503"
        var lastErrHttpCode = 503
        var resp: JSONObject? = null

        while (attempt < effectiveMaxAttempts) {
            val validShapes = shapeCandidates.filter { it !in rejected400Shapes }.ifEmpty { listOf(null) }
            val chosenShape = validShapes[shapeIdx % validShapes.size]
            val nbh = nbhByShape.getOrPut(chosenShape) { webSafeNotebookHash() }

            try {
                resp = performAssign(chosenShape, nbh)
                break
            } catch (ce: kotlinx.coroutines.CancellationException) {
                throw ce
            } catch (e: ColabBridgeException) {
                tryAdoptMatchingCloudAssignment(accel)?.let { adopted ->
                    onLog(L("检测到云端已在后台完成 $accel 实例分配，直接接管！", "Detected background-provisioned $accel VM; adopting it!"))
                    return adopted
                }
                if (e.httpCode == 412) {
                    if (!cleaned412Orphans) {
                        cleaned412Orphans = true
                        val lingering = try {
                            listAssignments().mapNotNull { it.optString("endpoint", "").takeIf(String::isNotBlank) }
                        } catch (ce: kotlinx.coroutines.CancellationException) {
                            throw ce
                        } catch (_: Exception) {
                            emptyList()
                        }
                        if (lingering.isNotEmpty()) {
                            onLog(L("检测到账号下残留未释放实例占用并发名额，正在自动清理后重试...", "Cleaning lingering Colab assignments before retry..."))
                            unassignEndpointsAndWaitQuotaRelease(lingering, waitMs = 8_000L)
                            continue
                        }
                    }
                    throw ColabBridgeException(
                        L(
                            "Google Colab 拒绝分配 $gpuDesc (HTTP 412)：当前账号并发实例数已达上限，或高配机型触发临时配额限制。",
                            "Colab denied $gpuDesc allocation (HTTP 412): concurrent VM limit reached."
                        ),
                        412
                    )
                }
                if (e.httpCode == 400 && chosenShape != null && null !in rejected400Shapes) {
                    rejected400Shapes.add(chosenShape)
                    shapeIdx = 0
                    continue
                }
                if (e.httpCode == 400) {
                    throw ColabBridgeException(
                        L(
                            "Google Colab 拒绝分配 $gpuDesc (HTTP 400)：账号订阅等级暂不支持或计算单元不足，请尝试切换 L4 / T4。",
                            "Colab denied $gpuDesc (HTTP 400): unsupported GPU or insufficient CU balance. Try L4 / T4."
                        ),
                        400
                    )
                }
                val retryable = e.httpCode in setOf(429, 500, 502, 503, 504) || e.httpCode == 0
                if (!retryable) throw e

                lastErrHttpCode = e.httpCode
                lastErrTag = if (e.httpCode > 0) "HTTP ${e.httpCode}" else "NetworkError"
                attempt += 1
                shapeIdx += 1
                if (attempt >= effectiveMaxAttempts) break
                val delayMs = retryDelays[minOf(attempt - 1, retryDelays.lastIndex)]
                onLog(
                    L(
                        "Colab 算力池繁忙 ($lastErrTag)，${delayMs / 1000} 秒后进行第 ${attempt + 1}/$effectiveMaxAttempts 次申请...",
                        "Colab GPU pool busy ($lastErrTag), retrying (${attempt + 1}/$effectiveMaxAttempts) in ${delayMs / 1000}s..."
                    )
                )
                delay(delayMs)
                tryAdoptMatchingCloudAssignment(accel)?.let { adopted ->
                    onLog(L("检测到云端已完成 $accel 实例分配，直接接管！", "Adopted ready $accel VM!"))
                    return adopted
                }
            } catch (_: Exception) {
                tryAdoptMatchingCloudAssignment(accel)?.let { adopted ->
                    return adopted
                }
                lastErrHttpCode = 0
                lastErrTag = "NetworkException"
                attempt += 1
                shapeIdx += 1
                if (attempt >= effectiveMaxAttempts) break
                val delayMs = retryDelays[minOf(attempt - 1, retryDelays.lastIndex)]
                delay(delayMs)
            }
        }

        val finalResp = resp ?: throw ColabBridgeException(
            L(
                "Colab 当前时段 $gpuDesc 算力池库存不足 ($lastErrTag)，连续 $effectiveMaxAttempts 次申请均未分到机器，可稍后重试或切换 A100 / L4。",
                "$gpuDesc pool exhausted ($lastErrTag) after $effectiveMaxAttempts attempts. Try again or switch GPU."
            ),
            lastErrHttpCode
        )

        val endpoint = finalResp.optString("endpoint", "")
        val proxy = finalResp.optJSONObject("runtimeProxyInfo")
        val proxyToken = proxy?.optString("token", "").orEmpty()
        val proxyUrl = proxy?.optString("url", "").orEmpty()
        if (endpoint.isEmpty() || proxyToken.isEmpty() || proxyUrl.isEmpty()) {
            throw ColabBridgeException(
                L("分配失败：账号可能无可用付费 CU 或当前 GPU 缺货，可尝试切换 L4 / A100", "Allocation failed: check paid CU balance or try L4 / A100.")
            )
        }

        val rec = RuntimeSessionRecord("easycolab", proxyToken, proxyUrl, endpoint, accel)
        saveSessionRecord(rec)
        onLog(L("成功分配 $accel 云端虚拟机！正在等待容器内核就绪...", "Allocated $accel cloud VM! Waiting for Jupyter kernel..."))
        return rec
    }

    private suspend fun waitForRuntimeReady(session: RuntimeSessionRecord, timeoutMs: Long): Boolean =
        withContext(Dispatchers.IO) {
            val base = session.url.trimEnd('/')
            val url = "$base/api/kernels".toHttpUrl().newBuilder()
                .addQueryParameter("authuser", "0")
                .addQueryParameter("colab-runtime-proxy-token", session.token)
                .build()

            val deadline = System.currentTimeMillis() + timeoutMs
            var notFoundCount = 0
            while (System.currentTimeMillis() < deadline) {
                try {
                    val req = Request.Builder()
                        .url(url)
                        .header("Accept", "application/json")
                        .header("X-Colab-Client-Agent", "colab-cli")
                        .header("X-Colab-Runtime-Proxy-Token", session.token)
                        .header("Authorization", "Bearer ${session.token}")
                        .build()
                    httpClient.newCall(req).execute().use { resp ->
                        if (resp.code == 200) return@withContext true
                        if (resp.code == 404 || resp.code == 410) {
                            notFoundCount++
                            if (notFoundCount >= 2) return@withContext false
                        }
                    }
                } catch (_: Exception) {
                }
                delay(2000)
            }
            false
        }

    private suspend fun uploadFileToColab(session: RuntimeSessionRecord, bytes: ByteArray, remotePath: String) =
        withContext(Dispatchers.IO) {
            val cleanRemote = remotePath.trim('/')
            val base = session.url.trimEnd('/')
            val url = "$base/api/contents/$cleanRemote".toHttpUrl().newBuilder()
                .addQueryParameter("authuser", "0")
                .addQueryParameter("colab-runtime-proxy-token", session.token)
                .build()

            val filename = cleanRemote.substringAfterLast('/')
            val payload = JSONObject()
                .put("name", filename)
                .put("path", cleanRemote)
                .put("type", "file")
                .put("format", "base64")
                .put("content", Base64.encodeToString(bytes, Base64.NO_WRAP))
                .put("chunk", 1)

            val req = Request.Builder()
                .url(url)
                .put(payload.toString().toRequestBody("application/json".toMediaType()))
                .header("Accept", "application/json")
                .header("X-Colab-Client-Agent", "colab-cli")
                .header("X-Colab-Runtime-Proxy-Token", session.token)
                .header("Authorization", "Bearer ${session.token}")
                .build()

            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) {
                    throw ColabBridgeException("Upload failed HTTP ${resp.code}: ${resp.body?.string()?.take(180)}", resp.code)
                }
            }
        }

    private suspend fun uploadWithRetry(session: RuntimeSessionRecord, bytes: ByteArray, remotePath: String) {
        var lastErr: Exception? = null
        for (attempt in 0 until 4) {
            try {
                uploadFileToColab(session, bytes, remotePath)
                return
            } catch (e: Exception) {
                lastErr = e
                if (attempt < 3) delay(2500)
            }
        }
        if (lastErr != null) throw lastErr
    }

    private fun readRemoteContentText(session: RuntimeSessionRecord, remotePath: String, timeoutSec: Long = 15L): Pair<Int, String> {
        val cleanRemote = remotePath.trim('/')
        val base = session.url.trimEnd('/')
        val url = "$base/api/contents/$cleanRemote".toHttpUrl().newBuilder()
            .addQueryParameter("authuser", "0")
            .addQueryParameter("colab-runtime-proxy-token", session.token)
            .addQueryParameter("content", "1")
            .build()
        val req = Request.Builder()
            .url(url)
            .header("Accept", "application/json")
            .header("X-Colab-Client-Agent", "vscode")
            .header("X-Colab-Runtime-Proxy-Token", session.token)
            .header("Authorization", "Bearer ${session.token}")
            .get()
            .build()
        val client = httpClient.newBuilder()
            .readTimeout(timeoutSec, TimeUnit.SECONDS)
            .callTimeout(timeoutSec + 15L, TimeUnit.SECONDS)
            .build()
        client.newCall(req).execute().use { resp ->
            if (resp.code != 200) return resp.code to ""
            val bodyStr = resp.body?.string().orEmpty()
            val obj = try { JSONObject(bodyStr) } catch (_: Exception) { return 200 to "" }
            var txt = obj.optString("content", "")
            if (obj.optString("format", "") == "base64" && txt.isNotEmpty()) {
                txt = try {
                    String(Base64.decode(txt, Base64.DEFAULT), Charsets.UTF_8)
                } catch (_: Exception) {
                    txt
                }
            }
            return 200 to txt
        }
    }

    /**
     * Builds `[easycolab_gdrive]` rclone config.
     * Prefers imported custom `[easycolab_gdrive]` (`easycolab_secure/rclone_gdrive.conf`) and
     * NEVER emits broken public ADC `764086051850-*` rclone config.
     */
    suspend fun buildRcloneDriveConf(): String? {
        loadRcloneDriveConf()?.let { return it }
        val creds = try { validAccessToken() } catch (_: Exception) { return null }
        if (creds.clientId.isBlank() || creds.clientId.startsWith(ADC_PUBLIC_CLIENT_PREFIX)) {
            return null
        }
        if (creds.refreshToken.isEmpty()) return null
        val driveScope = when {
            creds.scopes.any { it.endsWith("/drive") } -> "drive"
            creds.scopes.any { it.contains("drive.file") } -> "drive.file"
            else -> ""
        }
        if (driveScope.isEmpty()) return null
        val tokJson = JSONObject()
            .put("access_token", creds.accessToken)
            .put("token_type", "Bearer")
            .put("refresh_token", creds.refreshToken)
            .toString()
        val candidate = listOf(
            "[easycolab_gdrive]",
            "type = drive",
            "client_id = ${creds.clientId}",
            "client_secret = ${creds.clientSecret}",
            "scope = $driveScope",
            "token = $tokJson",
            ""
        ).joinToString("\n")
        return parseAndSanitizeRcloneDriveSection(candidate).takeIf { it.isNotEmpty() }
    }

    private fun deleteRemoteKernel(session: RuntimeSessionRecord, kernelId: String) {
        val base = session.url.trimEnd('/')
        val delUrl = "$base/api/kernels/$kernelId".toHttpUrl().newBuilder()
            .addQueryParameter("authuser", "0")
            .addQueryParameter("colab-runtime-proxy-token", session.token)
            .build()
        try {
            httpClient.newCall(
                Request.Builder().url(delUrl).delete()
                    .header("X-Colab-Client-Agent", "colab-cli")
                    .header("X-Colab-Runtime-Proxy-Token", session.token)
                    .header("Authorization", "Bearer ${session.token}")
                    .build()
            ).execute().close()
        } catch (_: Exception) {
        }
    }

    private suspend fun resolveOrStartKernelId(session: RuntimeSessionRecord, cleanExtra: Boolean = false): String =
        withContext(Dispatchers.IO) {
            val base = session.url.trimEnd('/')
            val kernelsUrl = "$base/api/kernels".toHttpUrl().newBuilder()
                .addQueryParameter("authuser", "0")
                .addQueryParameter("colab-runtime-proxy-token", session.token)
                .build()

            try {
                val listReq = Request.Builder()
                    .url(kernelsUrl)
                    .header("Accept", "application/json")
                    .header("X-Colab-Client-Agent", "colab-cli")
                    .header("X-Colab-Runtime-Proxy-Token", session.token)
                    .header("Authorization", "Bearer ${session.token}")
                    .build()
                httpClient.newCall(listReq).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val arr = JSONArray(resp.body?.string().orEmpty())
                        val ids = (0 until arr.length()).mapNotNull { arr.optJSONObject(it)?.optStringOrNull("id") }
                        if (ids.isNotEmpty()) {
                            val primary = if (session.kernelId != null && ids.contains(session.kernelId)) session.kernelId else ids.first()
                            if (cleanExtra) {
                                for (extra in ids) {
                                    if (extra != primary) deleteRemoteKernel(session, extra)
                                }
                            }
                            return@withContext primary
                        }
                    }
                }
            } catch (_: Exception) {
            }

            val startReq = Request.Builder()
                .url(kernelsUrl)
                .post(JSONObject().put("name", "python3").toString().toRequestBody("application/json".toMediaType()))
                .header("Accept", "application/json")
                .header("X-Colab-Client-Agent", "colab-cli")
                .header("X-Colab-Runtime-Proxy-Token", session.token)
                .header("Authorization", "Bearer ${session.token}")
                .build()

            httpClient.newCall(startReq).execute().use { resp ->
                if (!resp.isSuccessful) throw ColabBridgeException("Failed to start Jupyter kernel (HTTP ${resp.code})", resp.code)
                val kid = JSONObject(resp.body?.string().orEmpty()).optString("id", "")
                if (kid.isEmpty()) throw ColabBridgeException("Empty kernel ID")
                kid
            }
        }

    private fun decodeJupyterBinaryMessage(bytes: ByteArray): JSONObject? {
        try {
            return JSONObject(String(bytes, Charsets.UTF_8))
        } catch (_: Exception) {
        }
        if (bytes.size < 12) return null
        val bb = ByteBuffer.wrap(bytes).order(ByteOrder.BIG_ENDIAN)
        val nbufs = bb.int.toLong() and 0xFFFFFFFFL
        if (nbufs < 1 || bytes.size < 4 * (nbufs + 1)) return null
        val o0 = bb.int
        val o1 = if (nbufs >= 2) bb.int else bytes.size
        if (o0 < 0 || o1 < o0 || o1 > bytes.size) return null
        return try {
            JSONObject(String(bytes, o0, o1 - o0, Charsets.UTF_8))
        } catch (_: Exception) {
            null
        }
    }

    private suspend fun executeCodeOnKernel(
        session: RuntimeSessionRecord,
        code: String,
        timeoutMs: Long,
        onStdoutLine: ((String) -> Unit)? = null
    ): List<String> = withContext(Dispatchers.IO) {
        val kernelId = resolveOrStartKernelId(session, cleanExtra = true)
        val sessionId = session.sessionId ?: UUID.randomUUID().toString().lowercase(Locale.US)
        val updated = session.copy(kernelId = kernelId, sessionId = sessionId)
        saveSessionRecord(updated)

        val wsUrl = session.url.trimEnd('/').toHttpUrl().newBuilder()
            .addPathSegments("api/kernels/$kernelId/channels")
            .addQueryParameter("session_id", sessionId)
            .addQueryParameter("token", session.token)
            .addQueryParameter("colab-runtime-proxy-token", session.token)
            .addQueryParameter("authuser", "0")
            .build()

        val wsReq = Request.Builder()
            .url(wsUrl)
            .header("X-Colab-Client-Agent", "colab-cli")
            .header("X-Colab-Runtime-Proxy-Token", session.token)
            .header("Authorization", "Bearer ${session.token}")
            .build()

        val msgId = UUID.randomUUID().toString().lowercase(Locale.US)
        val execPayload = JSONObject()
            .put("channel", "shell")
            .put(
                "header", JSONObject()
                    .put("msg_id", msgId)
                    .put("username", "easycolab")
                    .put("session", sessionId)
                    .put("date", Instant.now().toString())
                    .put("msg_type", "execute_request")
                    .put("version", "5.3")
            )
            .put("parent_header", JSONObject())
            .put("metadata", JSONObject())
            .put(
                "content", JSONObject()
                    .put("code", code)
                    .put("silent", false)
                    .put("store_history", false)
                    .put("user_expressions", JSONObject())
                    .put("allow_stdin", false)
                    .put("stop_on_error", true)
            )
            .toString()

        val collected = mutableListOf<String>()
        val doneDeferred = CompletableDeferred<Unit>()

        val ws = httpClient.newWebSocket(wsReq, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send(execPayload)
            }

            private fun handleMsg(msg: JSONObject?) {
                if (msg == null || doneDeferred.isCompleted) return
                val parentId = msg.optJSONObject("parent_header")?.optString("msg_id", "")
                if (parentId != msgId) return

                val msgType = msg.optStringOrNull("msg_type")
                    ?: msg.optJSONObject("header")?.optString("msg_type", "").orEmpty()
                val content = msg.optJSONObject("content") ?: JSONObject()

                when (msgType) {
                    "stream" -> {
                        val text = content.optString("text", "")
                        for (rawLine in text.lines()) {
                            val trimmed = rawLine.trim()
                            if (trimmed.isEmpty()) continue
                            synchronized(collected) { collected.add(trimmed) }
                            onStdoutLine?.invoke(trimmed)
                        }
                    }
                    "error" -> {
                        val eval = content.optString("evalue", "Kernel execution error")
                        val errLine = "WAKE_ERROR: $eval"
                        synchronized(collected) { collected.add(errLine) }
                        onStdoutLine?.invoke(errLine)
                        doneDeferred.complete(Unit)
                    }
                    "execute_reply" -> {
                        doneDeferred.complete(Unit)
                    }
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleMsg(try { JSONObject(text) } catch (_: Exception) { null })
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                handleMsg(decodeJupyterBinaryMessage(bytes.toByteArray()))
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (!doneDeferred.isCompleted) {
                    doneDeferred.completeExceptionally(t)
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (!doneDeferred.isCompleted) {
                    doneDeferred.complete(Unit)
                }
            }
        })

        try {
            withTimeoutOrNull(timeoutMs) {
                doneDeferred.await()
            }
        } finally {
            ws.close(1000, null)
        }
        synchronized(collected) { collected.toList() }
    }

    private fun pyQuote(value: String): String {
        val escaped = value
            .replace("\\", "\\\\")
            .replace("\"", "\\\"")
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        return "\"$escaped\""
    }

    suspend fun wakeAndDeploy(
        gpuType: String,
        appPyBytes: ByteArray,
        runtimeAuthBytes: ByteArray,
        adminPassword: String,
        idleTimeoutMinutes: Int,
        autostartComfyProfile: String,
        prewarmModel: Boolean,
        prewarmGroups: String = "",
        enableDriveHotUpdate: Boolean = true,
        hfToken: String = "",
        hfRepo: String = "",
        maxAssignAttempts: Int = 3,
        targetEndpoint: String? = null,
        onGpuAssigned: ((gpuId: String, endpoint: String) -> Unit)? = null,
        onLog: (String) -> Unit
    ): String = withContext(Dispatchers.IO) {
        validAccessToken()
        if (!isValidAdminPassword(adminPassword)) {
            throw ColabBridgeException(
                L(
                    "管理密码格式无效：需要 24~256 位 URL 安全字符 (A-Za-z0-9_-)",
                    "Invalid management password: must be 24–256 URL-safe chars (A-Za-z0-9_-)"
                )
            )
        }

        val requestedAccel = resolveColabGpuRequestSpec(gpuType).accelerator
        val normalizedProfile = if (autostartComfyProfile.isBlank()) "" else normalizeComfyProfileId(autostartComfyProfile)
        val normalizedPrewarmGroups = run {
            val raw = prewarmGroups.trim()
            when {
                raw.isEmpty() -> ""
                raw.equals("none", ignoreCase = true) -> "none"
                else -> {
                    val parsed = parseAllInOnePrewarmGroupsCsv(raw)
                    if (parsed.isEmpty()) "none" else parsed.joinToString(",")
                }
            }
        }
        val (storedHfRepo, storedHfToken) = loadHfMirrorConfig()
        val effectiveHfToken = hfToken.trim().ifEmpty { storedHfToken }
        val effectiveHfRepo = hfRepo.trim().ifEmpty { storedHfRepo }

        onLog(L("正在检查账号下已有的 Colab 云端实例...", "Checking active Colab cloud instances on your account..."))
        val assignments = try { listAssignments() } catch (_: Exception) { emptyList() }
        val existingLocal = loadSessionRecord()

        val cleanTargetEp = targetEndpoint?.trim().orEmpty()
        var targetSession: RuntimeSessionRecord? = null

        if (cleanTargetEp.isNotEmpty()) {
            val matchedAssign = assignments.firstOrNull {
                it.optString("endpoint", "").trim() == cleanTargetEp
            } ?: throw ColabBridgeException(
                L(
                    "未找到目标云端实例 ($cleanTargetEp)，可能已释放或过期",
                    "Target cloud runtime ($cleanTargetEp) was not found; it may have been released"
                )
            )
            val cand = sessionFromAssignmentJson(matchedAssign, existingLocal)
                ?: throw ColabBridgeException(
                    L("目标云端实例 ($cleanTargetEp) 凭据无效", "Invalid proxy info for runtime ($cleanTargetEp)")
                )
            onLog(L("正在检查目标实例 (${cand.accelerator}) 连通性...", "Checking target (${cand.accelerator}) runtime connectivity..."))
            if (!waitForRuntimeReady(cand, 18_000L)) {
                throw ColabBridgeException(
                    L("目标实例 ($cleanTargetEp) 当前不可达或已失效", "Target runtime ($cleanTargetEp) is unreachable or expired")
                )
            }
            targetSession = cand
            saveSessionRecord(cand)
        } else {
            val matchingAssignments = assignments.filter {
                it.optString("accelerator", "").equals(requestedAccel, ignoreCase = true)
            }
            val otherAssignments = assignments.filter {
                !it.optString("accelerator", "").equals(requestedAccel, ignoreCase = true)
            }
            val deadMatchingEps = mutableListOf<String>()

            for (a in matchingAssignments) {
                val cand = sessionFromAssignmentJson(a, existingLocal) ?: continue
                onLog(L("正在检查已有实例 (${cand.accelerator}) 连通性...", "Checking existing (${cand.accelerator}) runtime connectivity..."))
                if (waitForRuntimeReady(cand, 18_000L)) {
                    targetSession = cand
                    saveSessionRecord(cand)
                    break
                } else {
                    onLog(L("旧实例 (${cand.endpoint.take(18)}...) 已失效或正在销毁，准备清理...", "Previous runtime expired; cleaning up..."))
                    deadMatchingEps.add(cand.endpoint)
                }
            }

            if (targetSession != null) {
                val extraEps = mutableListOf<String>()
                extraEps.addAll(deadMatchingEps)
                for (a in matchingAssignments) {
                    val ep = a.optString("endpoint", "")
                    if (ep.isNotBlank() && ep != targetSession.endpoint) extraEps.add(ep)
                }
                for (a in otherAssignments) {
                    val ep = a.optString("endpoint", "")
                    if (ep.isNotBlank()) extraEps.add(ep)
                }
                if (existingLocal != null && existingLocal.endpoint.isNotBlank() && existingLocal.endpoint != targetSession.endpoint) {
                    extraEps.add(existingLocal.endpoint)
                }
                if (extraEps.isNotEmpty()) {
                    unassignEndpointsAndWaitQuotaRelease(extraEps, waitMs = 5_000L)
                }
            } else {
                val releaseEps = mutableListOf<String>()
                releaseEps.addAll(deadMatchingEps)
                otherAssignments.mapNotNullTo(releaseEps) { it.optString("endpoint", "").takeIf(String::isNotBlank) }
                if (existingLocal != null && existingLocal.endpoint.isNotBlank()) {
                    releaseEps.add(existingLocal.endpoint)
                }
                saveSessionRecord(null)
                if (releaseEps.isNotEmpty()) {
                    onLog(
                        L(
                            "当前已占用其他或失效实例，正在彻底释放并等待配额就绪以切换为 [$requestedAccel]...",
                            "Releasing lingering/incompatible VMs before provisioning [$requestedAccel]..."
                        )
                    )
                    unassignEndpointsAndWaitQuotaRelease(releaseEps, waitMs = 8_000L)
                }
                targetSession = allocateFreshSession(requestedAccel, onLog, maxAttempts = maxAssignAttempts).also {
                    if (!waitForRuntimeReady(it, 50_000L)) {
                        onLog(L("容器仍在初始化，继续尝试连接内核...", "Container still initializing; connecting kernel..."))
                    }
                }
            }
        }

        onGpuAssigned?.invoke(requestedAccel, targetSession.endpoint)
        onLog(L("正在上传服务端代码 (app.py + runtime_auth.py) 与安全凭据...", "Uploading server engine (app.py + runtime_auth.py) & credentials..."))
        uploadWithRetry(targetSession, appPyBytes, "content/app.py")
        uploadWithRetry(targetSession, runtimeAuthBytes, "content/runtime_auth.py")

        val mgmtStageName = ".easycolab-management-" + UUID.randomUUID().toString().replace("-", "")
        uploadWithRetry(targetSession, adminPassword.toByteArray(Charsets.US_ASCII), "content/$mgmtStageName")

        var hfStageRemote: String? = null
        if (effectiveHfToken.isNotEmpty()) {
            val hfStageName = ".easycolab-hf-" + UUID.randomUUID().toString().replace("-", "")
            uploadWithRetry(targetSession, effectiveHfToken.toByteArray(Charsets.UTF_8), "content/$hfStageName")
            hfStageRemote = "/content/$hfStageName"
        }

        buildRcloneDriveConf()?.let { conf ->
            try {
                uploadFileToColab(targetSession, conf.toByteArray(Charsets.UTF_8), "content/.easycolab_rclone.conf")
            } catch (_: Exception) {
            }
        }

        val headerVars = buildString {
            appendLine("import sys")
            appendLine("ADMIN_STAGE = ${pyQuote("/content/$mgmtStageName")}")
            appendLine("HF_STAGE = ${if (hfStageRemote != null) pyQuote(hfStageRemote) else "None"}")
            appendLine("HF_MODEL_REPO = ${pyQuote(effectiveHfRepo)}")
            appendLine("INITIAL_IDLE_MINUTES = $idleTimeoutMinutes")
            appendLine("AUTOSTART_COMFY_PROFILE = ${pyQuote(normalizedProfile)}")
            appendLine("PREWARM_MODEL = ${if (prewarmModel) "True" else "False"}")
            appendLine("AUTOSTART_PREWARM_GROUPS = ${pyQuote(normalizedPrewarmGroups)}")
            appendLine("ENABLE_DRIVE_HOT_UPDATE = ${if (enableDriveHotUpdate) "True" else "False"}")
        }

        val bootBody = buildAndroidRemoteBootScriptBody()

        val fullBootScript = headerVars + "\n" + bootBody
        onLog(L("正在云端并行配置系统组件、Google Drive 挂载与多模型引擎...", "Configuring system tools, Google Drive mount & multi-model engine in parallel..."))
        uploadWithRetry(targetSession, fullBootScript.toByteArray(Charsets.UTF_8), "content/.easycolab_boot_runner.py")

        val launchSnippet = """
            import os, subprocess, sys
            for p in ('/content/.easycolab_boot.log', '/content/.easycolab_boot.exit'):
                if os.path.exists(p): os.remove(p)
            cmd = f"{sys.executable} -u /content/.easycolab_boot_runner.py > /content/.easycolab_boot.log 2>&1; echo $? > /content/.easycolab_boot.exit"
            subprocess.Popen(['bash', '-lc', cmd], cwd='/content', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            print('BOOT_LAUNCHED', flush=True)
        """.trimIndent()

        try {
            executeCodeOnKernel(targetSession, launchSnippet, timeoutMs = 30_000L)
        } catch (_: Exception) {
            val fresh = targetSession.copy(kernelId = null, sessionId = null)
            saveSessionRecord(fresh)
            targetSession = fresh
            executeCodeOnKernel(fresh, launchSnippet, timeoutMs = 30_000L)
        }

        var pollSession: RuntimeSessionRecord = targetSession
            ?: throw ColabBridgeException(L("云端会话已失效", "Cloud runtime session unavailable"))
        var seenLines = 0
        var foundUrlLine = ""
        var consecutivePollErrors = 0
        var warnedPollIssue = false
        val bootDeadline = System.currentTimeMillis() + 540_000L
        while (System.currentTimeMillis() < bootDeadline) {
            delay(1000)
            try {
                val (lCode, logTxt) = readRemoteContentText(pollSession, "content/.easycolab_boot.log", timeoutSec = 15L)
                if (lCode == 200) {
                    consecutivePollErrors = 0
                    if (logTxt.isNotEmpty()) {
                        val step = parseIncrementalBootLogChunk(logTxt, seenLines)
                        for (ln in step.newLogLines) {
                            onLog(ln)
                        }
                        seenLines = step.nextSeenCount
                        if (step.terminalLine.isNotEmpty()) {
                            foundUrlLine = step.terminalLine
                        }
                        if (foundUrlLine.isNotEmpty()) break
                    }
                } else {
                    consecutivePollErrors += 1
                    if (lCode in setOf(401, 403)) {
                        try {
                            listAssignments().firstOrNull {
                                it.optString("endpoint", "").trim() == pollSession.endpoint
                            }?.let { freshObj ->
                                sessionFromAssignmentJson(freshObj, pollSession)?.let { refreshed ->
                                    pollSession = refreshed
                                    saveSessionRecord(refreshed)
                                }
                            }
                        } catch (_: Exception) {
                        }
                    }
                    if (!warnedPollIssue && consecutivePollErrors >= 5) {
                        warnedPollIssue = true
                        onLog(L("读取云端启动日志重试中 (HTTP $lCode)...", "Retrying cloud boot log poll (HTTP $lCode)..."))
                    }
                }

                val (eCode, exitTxt) = readRemoteContentText(pollSession, "content/.easycolab_boot.exit", timeoutSec = 10L)
                if (eCode == 200) {
                    val ecVal = exitTxt.trim()
                    if (ecVal.isNotEmpty() && ecVal != "0" && foundUrlLine.isEmpty()) {
                        throw ColabBridgeException(
                            L("远端初始化异常退出 (code=$ecVal)", "Remote initialization exited abnormally (code=$ecVal)")
                        )
                    }
                }
            } catch (e: ColabBridgeException) {
                throw e
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                consecutivePollErrors += 1
                if (!warnedPollIssue && consecutivePollErrors >= 5) {
                    warnedPollIssue = true
                    val reason = e.message?.take(80)?.ifBlank { "Network retry" } ?: "Network retry"
                    onLog(L("云端日志轮询波动重试中 ($reason)...", "Retrying cloud boot log poll ($reason)..."))
                }
            }
        }

        if (foundUrlLine.startsWith("WAKE_URL:")) {
            val rawUrl = foundUrlLine.removePrefix("WAKE_URL:").trim()
            return@withContext extractGradioTunnelUrl(rawUrl) ?: rawUrl
        }
        if (foundUrlLine.startsWith("WAKE_ERROR:")) {
            throw ColabBridgeException(foundUrlLine)
        }
        throw ColabBridgeException(
            L("等待远端初始化与隧道就绪超时 (540s)", "Timed out waiting for remote bootstrap & tunnel (540s)")
        )
    }

    suspend fun keepalive(): NativeAuthStatus = withContext(Dispatchers.IO) {
        if (loadCredentials() == null) {
            return@withContext NativeAuthStatus(ok = true, loggedIn = false, email = "")
        }
        try {
            listAssignments().firstOrNull()?.let { first ->
                val ep = first.optString("endpoint", "")
                val acc = first.optString("accelerator", "")
                val proxy = first.optJSONObject("runtimeProxyInfo")
                val tok = proxy?.optString("token", "").orEmpty()
                val url = proxy?.optString("url", "").orEmpty()
                if (ep.isNotEmpty() && tok.isNotEmpty() && url.isNotEmpty()) {
                    try {
                        colabTunnelRequest(
                            "/tun/m/$ep/keep-alive/",
                            method = "GET",
                            extraHeaders = mapOf("X-Colab-Tunnel" to "Google")
                        )
                    } catch (_: Exception) {
                    }
                    val prev = loadSessionRecord()
                    val updated = RuntimeSessionRecord("easycolab", tok, url, ep, acc, prev?.kernelId, prev?.sessionId)
                    saveSessionRecord(updated)
                    try {
                        executeCodeOnKernel(
                            updated,
                            "import pathlib; pathlib.Path('/tmp/.easycolab_proxy_hb').touch(); _easycolab_hb = 1",
                            timeoutMs = 12_000L
                        )
                    } catch (_: Exception) {
                    }
                }
            }
        } catch (_: Exception) {
        }
        fetchAuthStatus()
    }
}

internal fun buildAndroidRemoteBootScriptBody(): String = """
import hashlib, json, os, py_compile, re, shutil, subprocess, sys, threading, time

with open(ADMIN_STAGE, encoding="ascii") as stream:
    admin_password = stream.read().strip()
try:
    os.unlink(ADMIN_STAGE)
except OSError:
    pass

_autostart_prof = (AUTOSTART_COMFY_PROFILE or "").strip().lower()
_prewarm_flag = bool(PREWARM_MODEL)
_prewarm_groups_raw = (AUTOSTART_PREWARM_GROUPS or "").strip()
_hf_token = ""
if HF_STAGE and os.path.exists(HF_STAGE):
    try:
        with open(HF_STAGE, encoding="utf-8") as _hff:
            _hf_token = _hff.read().strip()
    finally:
        try:
            os.unlink(HF_STAGE)
        except OSError:
            pass
_hf_repo = (HF_MODEL_REPO or "").strip()

if os.path.isdir("/content") and not os.path.exists("/content/.colab_base_pkgs.json"):
    try:
        import importlib.metadata as _imeta
        _base_pkgs = {}
        for _d in _imeta.distributions():
            _nm = (_d.metadata.get("Name") or "").strip() if _d.metadata else ""
            _vr = (_d.version or "").strip()
            if _nm and _vr:
                _base_pkgs[re.sub(r"[-_.]+", "-", _nm).lower()] = _vr
        with open("/content/.colab_base_pkgs.json", "w", encoding="utf-8") as _bf:
            json.dump(_base_pkgs, _bf)
    except Exception:
        pass

_sys_errors = []

def _setup_sys_tools():
    try:
        _apt_pkgs = [
            pkg
            for bin_name, pkg in (("nginx", "nginx-light"), ("zstd", "zstd"))
            if not shutil.which(bin_name)
        ]
        if _apt_pkgs:
            try:
                os.remove("/var/lib/man-db/auto-update")
            except OSError:
                pass
            _apt_env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
            subprocess.run(["apt-get", "update", "-qq"], env=_apt_env, check=True)
            subprocess.run(
                ["apt-get", "install", "-y", "-qq", "--no-install-recommends", *_apt_pkgs],
                env=_apt_env,
                check=True,
            )
            if "nginx-light" in _apt_pkgs:
                subprocess.run(["service", "nginx", "stop"], check=False)

        if os.path.isdir("/content"):
            if not shutil.which("uv"):
                subprocess.run(
                    [
                        "bash",
                        "-lc",
                        "curl -fsSL https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-unknown-linux-gnu.tar.gz -o /tmp/uv.tar.gz && tar -xzf /tmp/uv.tar.gz -C /tmp && find /tmp -maxdepth 2 -type f -name uv -exec cp -f {} /usr/local/bin/uv \\; && chmod +x /usr/local/bin/uv && rm -rf /tmp/uv*",
                    ],
                    check=False,
                )
            if not shutil.which("cloudflared"):
                subprocess.run(
                    [
                        "bash",
                        "-lc",
                        "curl -fsSL https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o /usr/local/bin/cloudflared && chmod +x /usr/local/bin/cloudflared",
                    ],
                    check=False,
                )
    except Exception as _se:
        _sys_errors.append(_se)

def _setup_drive_mount():
    rc_existing = os.path.expanduser("~/.config/rclone/rclone.conf")
    rc_stage = "/content/.easycolab_rclone.conf"

    def _extract_section_client_creds(_txt):
        _sec_m = re.search(r"(?ms)^\[easycolab_gdrive\]\s*(.*?)(?:^\[|\Z)", _txt or "")
        _blk = _sec_m.group(1) if _sec_m else (_txt or "")
        _cid_m = re.search(r"(?m)^[ \t]*client_id[ \t]*=[ \t]*([^\s#;]+)", _blk)
        _csec_m = re.search(r"(?m)^[ \t]*client_secret[ \t]*=[ \t]*([^\s#;]+)", _blk)
        _cid = _cid_m.group(1).strip() if _cid_m else ""
        _csec = _csec_m.group(1).strip() if _csec_m else ""
        if _cid.startswith("764086051850-"):
            return "", ""
        return _cid, _csec

    def _preserve_private_creds_in_conf(_src_path, _dst_path):
        try:
            if not (os.path.exists(_src_path) and os.path.exists(_dst_path)):
                return
            with open(_src_path, "r", encoding="utf-8", errors="ignore") as _sf:
                _new_txt = _sf.read()
            with open(_dst_path, "r", encoding="utf-8", errors="ignore") as _df:
                _old_txt = _df.read()
            _new_cid, _new_csec = _extract_section_client_creds(_new_txt)
            _old_cid, _old_csec = _extract_section_client_creds(_old_txt)
            if (not _new_cid or not _new_csec) and _old_cid and _old_csec:
                _patched = _new_txt
                if re.search(r"(?m)^[ \t]*client_id[ \t]*=", _patched):
                    _patched = re.sub(r"(?m)^([ \t]*client_id[ \t]*=).*$", rf"\1 {_old_cid}", _patched, count=1)
                else:
                    _patched = _patched.rstrip("\n") + f"\nclient_id = {_old_cid}\n"
                if re.search(r"(?m)^[ \t]*client_secret[ \t]*=", _patched):
                    _patched = re.sub(r"(?m)^([ \t]*client_secret[ \t]*=).*$", rf"\1 {_old_csec}", _patched, count=1)
                else:
                    _patched = _patched.rstrip("\n") + f"\nclient_secret = {_old_csec}\n"
                with open(_src_path, "w", encoding="utf-8") as _wf:
                    _wf.write(_patched)
        except Exception:
            pass

    def _trigger_vfs_refresh():
        try:
            if os.path.isdir("/content") and _autostart_prof in ("sdxl", "h3", "qwen21", "allinone", "simpai"):
                if _autostart_prof == "simpai":
                    _refresh_specs = (
                        ("EasyColab_SimpAI",),
                        ("EasyColab_Qwen21",),
                        ("EasyColab_ComfyUI",),
                        ("EasyColab_H3",),
                        ("EasyColab_AllInOne",),
                    )
                elif _autostart_prof == "allinone":
                    _refresh_specs = (
                        ("EasyColab_AllInOne/models", "EasyColab_AllInOne", "EasyColab_SimpAI"),
                        ("EasyColab_Qwen21/models",),
                        ("EasyColab_ComfyUI/models",),
                        ("EasyColab_H3/models",),
                    )
                elif _autostart_prof == "h3":
                    _refresh_specs = (
                        ("EasyColab_H3/models", "EasyColab_AllInOne", "EasyColab_SimpAI", "EasyColab_Qwen21", "EasyColab_ComfyUI"),
                    )
                elif _autostart_prof == "qwen21":
                    _refresh_specs = (
                        ("EasyColab_Qwen21/models", "EasyColab_AllInOne", "EasyColab_SimpAI", "EasyColab_ComfyUI", "EasyColab_H3"),
                    )
                else:
                    _refresh_specs = (
                        ("EasyColab_ComfyUI/models", "EasyColab_AllInOne", "EasyColab_SimpAI", "EasyColab_Qwen21", "EasyColab_H3"),
                    )
                for _dir_group in _refresh_specs:
                    _rc_args = ["rclone", "rc", "vfs/refresh"]
                    for _di, _dpath in enumerate(_dir_group):
                        _dk = "dir" if _di == 0 else f"dir{_di + 1}"
                        _rc_args.append(f"{_dk}={_dpath}")
                    _rc_args.extend(["recursive=true", "_async=true", "--url", "http://127.0.0.1:5572"])
                    subprocess.Popen(
                        _rc_args,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
            else:
                subprocess.Popen(
                    ["rclone", "rc", "vfs/refresh", "recursive=true", "_async=true", "--url", "http://127.0.0.1:5572"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        except Exception:
            pass

    if os.path.exists(rc_stage):
        rc_dir = os.path.expanduser("~/.config/rclone")
        os.makedirs(rc_dir, mode=0o700, exist_ok=True)
        _preserve_private_creds_in_conf(rc_stage, rc_existing)
        shutil.move(rc_stage, rc_existing)
        os.chmod(rc_existing, 0o600)
    elif os.path.exists(rc_existing):
        try:
            with open(rc_existing, "r", encoding="utf-8", errors="ignore") as _rcf:
                rc_txt = _rcf.read()
            if "client_id = 764086051850-" in rc_txt:
                os.remove(rc_existing)
        except Exception:
            pass

    _drive_mount_dir = "/content/drive/MyDrive"
    _native_drive_ok = False
    _stale_fuse = False
    if os.path.exists("/content"):
        try:
            _drv_st = os.stat(_drive_mount_dir)
            _cnt_st = os.stat("/content")
            if os.path.isdir(_drive_mount_dir) and _drv_st.st_dev != _cnt_st.st_dev:
                _native_drive_ok = True
        except FileNotFoundError:
            pass
        except OSError:
            _stale_fuse = True

    if _stale_fuse:
        for _um_cmd in (
            ["fusermount3", "-uz", _drive_mount_dir],
            ["fusermount", "-uz", _drive_mount_dir],
            ["umount", "-l", _drive_mount_dir],
        ):
            if shutil.which(_um_cmd[0]):
                subprocess.run(_um_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    if _native_drive_ok and shutil.which("rclone"):
        _trigger_vfs_refresh()

    if not _native_drive_ok and os.path.exists(rc_existing):
        if not shutil.which("rclone"):
            subprocess.run(
                ["bash", "-lc", "curl -fsSL https://downloads.rclone.org/rclone-current-linux-amd64.zip -o /tmp/rclone.zip && unzip -q -o /tmp/rclone.zip -d /tmp && cp /tmp/rclone-*-linux-amd64/rclone /usr/local/bin/rclone && chmod +x /usr/local/bin/rclone && rm -rf /tmp/rclone*"],
                check=False,
            )
        if shutil.which("rclone") and (_stale_fuse or not os.path.ismount(_drive_mount_dir)):
            mk_res = subprocess.run(["rclone", "mkdir", "easycolab_gdrive:EasyColab_Drive"], capture_output=True, text=True, check=False)
            if mk_res.returncode != 0:
                _mk_err = ((mk_res.stderr or "") + "\n" + (mk_res.stdout or "")).strip()
                if "invalid_grant" in _mk_err.lower() or "token expired" in _mk_err.lower():
                    print("WAKE_LOG: ⚠️ Google Drive 凭据已过期（invalid_grant），请从电脑重新导出 easycolab_android_config.json 并在「设置」导入后重新接入！", flush=True)
                elif _mk_err:
                    print(f"WAKE_LOG: ⚠️ Google Drive 预检失败: {_mk_err[-240:]}", flush=True)
            if not shutil.which("fusermount3") and shutil.which("fusermount"):
                try:
                    _fm_src = shutil.which("fusermount")
                    _fm3_dst = "/usr/local/bin/fusermount3"
                    if _fm_src and not os.path.exists(_fm3_dst):
                        os.symlink(_fm_src, _fm3_dst)
                except OSError:
                    pass
            if mk_res.returncode == 0 and os.path.exists("/dev/fuse") and (shutil.which("fusermount3") or shutil.which("fusermount")):
                # Colab FUSE 2.9.9 + rclone v1.76.0 ignores --allow-non-empty and hard-fails with
                # "fusermount3: mountpoint is not empty"; atomically stash any unmounted leftover files aside.
                if os.path.isdir(_drive_mount_dir) and not os.path.ismount(_drive_mount_dir):
                    try:
                        _leftover_entries = os.listdir(_drive_mount_dir)
                    except OSError:
                        _leftover_entries = []
                    if _leftover_entries:
                        _stash_dir = f"/content/drive/.MyDrive_premount_backup_{int(time.time())}_{os.getpid()}"
                        try:
                            os.rename(_drive_mount_dir, _stash_dir)
                            print(f"WAKE_LOG: ℹ️ 检测到未挂载目录残留 {len(_leftover_entries)} 项，已移至 {_stash_dir} 后重新挂载 Google Drive", flush=True)
                        except OSError as _ren_err:
                            try:
                                os.makedirs(_stash_dir, exist_ok=True)
                                for _entry in _leftover_entries:
                                    shutil.move(os.path.join(_drive_mount_dir, _entry), os.path.join(_stash_dir, _entry))
                                print(f"WAKE_LOG: ℹ️ 检测到未挂载目录残留 {len(_leftover_entries)} 项，已逐项移至 {_stash_dir} 后重新挂载 Google Drive", flush=True)
                            except OSError as _mv_err:
                                print(f"WAKE_LOG: ⚠️ 移开残留挂载目录失败 ({_ren_err} / {_mv_err})，尝试直接挂载", flush=True)
                os.makedirs(_drive_mount_dir, exist_ok=True)
                _mnt_cmd = [
                    "rclone", "mount", "easycolab_gdrive:EasyColab_Drive", _drive_mount_dir,
                    "--vfs-cache-mode", "full",
                    "--vfs-cache-max-size", "40G",
                    "--vfs-write-back", "10s",
                    "--dir-cache-time", "24h",
                    "--attr-timeout", "24h",
                    "--no-modtime",
                    "--vfs-fast-fingerprint",
                    "--drive-chunk-size", "256M",
                    "--buffer-size", "64M",
                    "--vfs-read-ahead", "1G",
                    "--vfs-read-chunk-size", "32M",
                    "--vfs-read-chunk-size-limit", "0",
                    "--timeout", "30s",
                    "--contimeout", "15s",
                    "--low-level-retries", "3",
                    "--retries", "2",
                    "--retries-sleep", "2s",
                    "--tpslimit", "8",
                    "--tpslimit-burst", "16",
                    "--rc",
                    "--rc-addr", "127.0.0.1:5572",
                    "--rc-no-auth",
                    "--allow-non-empty",
                ]
                try:
                    _rc_help = subprocess.run(["rclone", "mount", "--help"], capture_output=True, text=True, check=False).stdout or ""
                    if "--vfs-read-chunk-streams" in _rc_help:
                        _mnt_cmd.extend(["--vfs-read-chunk-streams", "8"])
                except Exception:
                    pass
                try:
                    with open(rc_existing, "r", encoding="utf-8", errors="ignore") as _rcf_chk:
                        _rc_chk_txt = _rcf_chk.read()
                    _priv_cid, _ = _extract_section_client_creds(_rc_chk_txt)
                    if _priv_cid:
                        if "--tpslimit" in _mnt_cmd:
                            _ti = _mnt_cmd.index("--tpslimit")
                            if _ti + 1 < len(_mnt_cmd):
                                _mnt_cmd[_ti + 1] = "16"
                        if "--tpslimit-burst" in _mnt_cmd:
                            _bi = _mnt_cmd.index("--tpslimit-burst")
                            if _bi + 1 < len(_mnt_cmd):
                                _mnt_cmd[_bi + 1] = "32"
                        print("WAKE_LOG: ✅ 检测到自有 Google Drive 独立通道，已开启高并发提速模式！", flush=True)
                    else:
                        print("WAKE_LOG: ⚠️ rclone.conf 未配置自有 client_id，正在使用共享通道挂载（已启用超时/重试上限保护）", flush=True)
                except Exception:
                    pass
                _mnt_log = open("/tmp/easycolab_rclone_mount.log", "w")
                try:
                    _mnt_proc = subprocess.Popen(
                        _mnt_cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=_mnt_log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                finally:
                    _mnt_log.close()
                _mnt_ready = False
                for _ in range(120):
                    if os.path.ismount(_drive_mount_dir):
                        _mnt_ready = True
                        _trigger_vfs_refresh()
                        print("WAKE_LOG: ✅ 已通过自定义 OAuth 自动挂载 Google Drive (/content/drive/MyDrive)！", flush=True)
                        break
                    if _mnt_proc.poll() is not None:
                        break
                    time.sleep(0.5)
                if not _mnt_ready:
                    try:
                        with open("/tmp/easycolab_rclone_mount.log", "r", encoding="utf-8", errors="ignore") as _ml:
                            _ml_tail = _ml.read()[-600:].strip()
                            if _ml_tail:
                                print(f"WAKE_LOG: ⚠️ rclone mount 未就绪: {_ml_tail}", flush=True)
                    except Exception:
                        pass
                    if _mnt_proc.poll() is not None:
                        try:
                            if not os.listdir(_drive_mount_dir):
                                os.rmdir(_drive_mount_dir)
                        except Exception:
                            pass

_t_sys = threading.Thread(target=_setup_sys_tools)
_t_mnt = threading.Thread(target=_setup_drive_mount)
_t_sys.start()
_t_mnt.start()
_t_sys.join()
_t_mnt.join()
if _sys_errors:
    raise _sys_errors[0]

def _verify_and_stage_py(src_path, expected_meta, stage_path):
    if not os.path.isfile(src_path):
        raise FileNotFoundError(f"missing {src_path}")
    with open(src_path, "rb") as f:
        data = f.read()
    if isinstance(expected_meta, dict):
        exp_size = expected_meta.get("size_bytes")
        if exp_size is not None and len(data) != int(exp_size):
            raise ValueError(f"size mismatch for {src_path}: {len(data)} != {exp_size}")
        exp_sha = str(expected_meta.get("sha256") or "").strip().lower()
    else:
        exp_sha = ""
    if not exp_sha:
        raise ValueError(f"missing sha256 for {src_path}")
    got_sha = hashlib.sha256(data).hexdigest().lower()
    if got_sha != exp_sha:
        raise ValueError(f"sha256 mismatch for {src_path}")
    with open(stage_path, "wb") as sf:
        sf.write(data)
    py_compile.compile(stage_path, doraise=True)

_runtime_source = "client_bundled"
_runtime_version = ""
_rt_dir = "/content/drive/MyDrive/EasyColab_Runtime"
_rt_manifest_path = os.path.join(_rt_dir, "runtime_manifest.json")
_disable_drive_override = (
    os.environ.get("EASYCOLAB_DISABLE_DRIVE_RUNTIME_OVERRIDE") == "1"
    or os.environ.get("EASYCOLAB_PREFER_LOCAL_RUNTIME") == "1"
)

if ENABLE_DRIVE_HOT_UPDATE and not _disable_drive_override and os.path.isfile(_rt_manifest_path):
    try:
        with open(_rt_manifest_path, "r", encoding="utf-8") as _mf:
            _manifest = json.load(_mf)
        if not isinstance(_manifest, dict) or int(_manifest.get("schema_version") or 0) != 1:
            raise ValueError("invalid runtime_manifest schema_version")
        _files_meta = _manifest.get("files")
        if not isinstance(_files_meta, dict):
            raise ValueError("invalid files metadata")
        _ver = str(_manifest.get("runtime_version") or "").strip()
        _stage_app = "/tmp/.easycolab_hot_app.py"
        _stage_auth = "/tmp/.easycolab_hot_runtime_auth.py"
        _verify_and_stage_py(os.path.join(_rt_dir, "app.py"), _files_meta.get("app.py"), _stage_app)
        _verify_and_stage_py(os.path.join(_rt_dir, "runtime_auth.py"), _files_meta.get("runtime_auth.py"), _stage_auth)

        _opt_patch = _manifest.get("optional_boot_patch")
        if _opt_patch is not None:
            if isinstance(_opt_patch, dict):
                _patch_rel = str(_opt_patch.get("filename") or _opt_patch.get("file") or _opt_patch.get("name") or "").strip()
                _patch_meta = _opt_patch
                _should_exec = bool(_opt_patch.get("execute", True))
            else:
                _patch_rel = str(_opt_patch).strip()
                _patch_meta = _files_meta.get(_patch_rel) or {}
                _should_exec = True
            if (
                not _patch_rel
                or "/" in _patch_rel
                or "\\" in _patch_rel
                or ".." in _patch_rel
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.py", _patch_rel)
            ):
                raise ValueError("unsafe optional_boot_patch filename")
            _patch_src = os.path.join(_rt_dir, _patch_rel)
            _stage_patch = f"/tmp/.easycolab_boot_patch_{_patch_rel}"
            _verify_and_stage_py(_patch_src, _patch_meta, _stage_patch)
            if _should_exec:
                subprocess.run([sys.executable, _stage_patch], check=True)

        shutil.copy2(_stage_app, "/content/app.py.tmp")
        os.replace("/content/app.py.tmp", "/content/app.py")
        shutil.copy2(_stage_auth, "/content/runtime_auth.py.tmp")
        os.replace("/content/runtime_auth.py.tmp", "/content/runtime_auth.py")
        _runtime_source = "drive_hot_update"
        _runtime_version = _ver
        print(f"WAKE_LOG: ✅ 已切换到云端热更新运行时 (v{_ver or 'latest'})！", flush=True)
    except Exception as _he:
        print(f"WAKE_LOG: ⚠️ 云端热更新校验未通过 ({_he})，回退至 APK 内置服务端。", flush=True)
        _runtime_source = "client_bundled"
        _runtime_version = ""

subprocess.run(["pkill", "-f", "python.*/content/app.py"], check=False)
subprocess.run(["pkill", "-f", "llama-server"], check=False)

def _wait_old_app_and_ingress_shutdown():
    import socket as _boot_sock
    _self_pid = os.getpid()
    _ingress_ports = (7860, 27860, 8188, 8186, 8191, 8192)

    def _matching_pids(_pat):
        try:
            _res = subprocess.run(["pgrep", "-f", _pat], capture_output=True, text=True, check=False)
            if _res.returncode != 0:
                return []
            _pids = []
            for _ln in (_res.stdout or "").splitlines():
                _s = _ln.strip()
                if _s.isdigit():
                    _p = int(_s)
                    if _p != _self_pid:
                        _pids.append(_p)
            return _pids
        except Exception:
            return []

    def _listening_ports():
        _busy = []
        for _port in _ingress_ports:
            try:
                with _boot_sock.create_connection(("127.0.0.1", _port), timeout=0.1):
                    _busy.append(_port)
            except OSError:
                pass
        return _busy

    if not os.path.isdir("/content"):
        time.sleep(0.25)
        return

    _term_nginx_sent = False
    _kill_sent = False
    for _step in range(32):
        _app_pids = _matching_pids("python.*/content/app.py")
        _ngx_pids = _matching_pids("easycolab-auth.*nginx")
        _busy_ports = _listening_ports()
        if not _app_pids and not _ngx_pids and not _busy_ports:
            return
        if _step >= 6 and not _term_nginx_sent and (_ngx_pids or _busy_ports):
            subprocess.run(["pkill", "-TERM", "-f", "easycolab-auth.*nginx"], check=False)
            _term_nginx_sent = True
        if _step >= 16 and not _kill_sent:
            subprocess.run(["pkill", "-9", "-f", "python.*/content/app.py"], check=False)
            subprocess.run(["pkill", "-9", "-f", "llama-server"], check=False)
            subprocess.run(["pkill", "-9", "-f", "easycolab-auth.*nginx"], check=False)
            if _busy_ports:
                subprocess.run(["pkill", "-9", "-f", "nginx: (master|worker) process"], check=False)
            _kill_sent = True
        time.sleep(0.25)

    _left_app = _matching_pids("python.*/content/app.py")
    _left_ngx = _matching_pids("easycolab-auth.*nginx")
    _left_ports = _listening_ports()
    if _left_app or _left_ngx or _left_ports:
        print(
            f"WAKE_LOG: ⚠️ 旧 app.py / nginx 清理超时 (app_pids={_left_app}, nginx_pids={_left_ngx}, busy_ports={_left_ports})，继续启动新实例",
            flush=True,
        )

_wait_old_app_and_ingress_shutdown()

log_path = "/content/easycolab_server.log"
if os.path.exists(log_path):
    os.remove(log_path)

with open(log_path, "w") as out_f:
    child_env = {
        **os.environ,
        "EASYCOLAB_ADMIN_PASSWORD": admin_password,
        "EASYCOLAB_RUNTIME_SOURCE": _runtime_source,
        "EASYCOLAB_RUNTIME_VERSION": _runtime_version,
        "EASYCOLAB_PREWARM_MODEL": "1" if _prewarm_flag else "0",
    }
    if INITIAL_IDLE_MINUTES is not None:
        child_env["EASYCOLAB_IDLE_TIMEOUT_MINUTES"] = str(INITIAL_IDLE_MINUTES)
    if _autostart_prof:
        child_env["EASYCOLAB_AUTOSTART_COMFY_PROFILE"] = _autostart_prof
    if _prewarm_groups_raw:
        child_env["EASYCOLAB_PREWARM_GROUPS"] = _prewarm_groups_raw
    if _hf_token:
        child_env["HF_TOKEN"] = _hf_token
        child_env["HUGGINGFACE_HUB_TOKEN"] = _hf_token
        child_env["HF_XET_HIGH_PERFORMANCE"] = "1"
    if _hf_repo:
        child_env["EASYCOLAB_HF_MODEL_REPO"] = _hf_repo
    if os.path.isdir("/content/DiffSynth-Studio"):
        _cur_pp = child_env.get("PYTHONPATH", "")
        _pp_parts = [p for p in _cur_pp.split(os.pathsep) if p]
        if "/content/DiffSynth-Studio" not in _pp_parts:
            _pp_parts.insert(0, "/content/DiffSynth-Studio")
        child_env["PYTHONPATH"] = os.pathsep.join(_pp_parts)
    subprocess.Popen([sys.executable, "-u", "/content/app.py"], cwd="/content", env=child_env, stdout=out_f, stderr=subprocess.STDOUT)

url_re = re.compile(r"^EasyColab URL: (https://[a-zA-Z0-9-]+\.gradio\.live)$", re.MULTILINE)
found_url = None
for _ in range(360):
    if os.path.exists(log_path):
        with open(log_path, "r", errors="replace") as _lf:
            txt = _lf.read()
        m = url_re.search(txt)
        if m:
            found_url = m.group(1)
            break
    time.sleep(0.5)

if found_url:
    print("WAKE_URL:" + found_url, flush=True)
else:
    tail = open(log_path, "r", errors="replace").read()[-600:] if os.path.exists(log_path) else "no log"
    print("WAKE_ERROR: 启动超时，日志尾部: " + tail, flush=True)
""".trimIndent()
