package app.easycolab.studio

import android.annotation.SuppressLint
import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Base64
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.DownloadListener
import android.webkit.HttpAuthHandler
import android.webkit.JavascriptInterface
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.WebViewDatabase
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.DesktopWindows
import androidx.compose.material.icons.filled.Key
import androidx.compose.material.icons.filled.OpenInBrowser
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.FileOutputStream
import java.util.Locale
import java.util.concurrent.TimeUnit

private const val DESKTOP_CHROME_UA =
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

private class BlobDownloadBridge(
    private val onDataPayload: (dataUrl: String, filename: String, mimeType: String) -> Unit
) {
    @JavascriptInterface
    fun saveBlob(dataUrl: String, filename: String, mimeType: String) {
        onDataPayload(dataUrl, filename, mimeType)
    }
}

internal fun clearEmbeddedWebViewStorage(context: Context, webView: WebView? = null) {
    try {
        webView?.clearCache(true)
        webView?.clearHistory()
        webView?.clearFormData()
    } catch (_: Throwable) {
    }
    try {
        CookieManager.getInstance().removeAllCookies(null)
        CookieManager.getInstance().flush()
    } catch (_: Throwable) {
    }
    try {
        WebStorage.getInstance().deleteAllData()
    } catch (_: Throwable) {
    }
    try {
        WebViewDatabase.getInstance(context).clearHttpAuthUsernamePassword()
    } catch (_: Throwable) {
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
fun EmbeddedWebCanvasScreen(
    vm: StudioViewModel,
    initialUrl: String,
    title: String,
    onClose: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var useDesktopUa by remember { mutableStateOf(false) }
    var pageProgress by remember { mutableIntStateOf(0) }
    var currentUrl by remember(initialUrl) { mutableStateOf(initialUrl) }
    var loadedInitialUrl by remember { mutableStateOf("") }
    var webViewRef by remember { mutableStateOf<WebView?>(null) }
    var defaultMobileUa by remember { mutableStateOf("") }
    var pendingFileCallback by remember { mutableStateOf<ValueCallback<Array<Uri>>?>(null) }
    val authGate = remember { WebViewHttpAuthGate() }

    val trustedUrls = remember(
        vm.normalizedBaseURL,
        vm.comfyPublicURL,
        vm.simpaiComfyURL,
        vm.forgeNeoURL,
        initialUrl
    ) {
        buildTrustedWebViewUrls(
            initialUrl = initialUrl,
            baseUrl = vm.normalizedBaseURL,
            comfyPublicUrl = vm.comfyPublicURL,
            simpaiComfyUrl = vm.simpaiComfyURL,
            forgeNeoUrl = vm.forgeNeoURL
        )
    }
    val latestTrustedUrls by rememberUpdatedState(trustedUrls)
    val latestAdminPassword by rememberUpdatedState(vm.adminPassword)

    val singleFileChooser = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        val cb = pendingFileCallback
        pendingFileCallback = null
        cb?.onReceiveValue(if (uri != null) arrayOf(uri) else null)
    }

    val multiFileChooser = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenMultipleDocuments()
    ) { uris ->
        val cb = pendingFileCallback
        pendingFileCallback = null
        cb?.onReceiveValue(if (uris.isNotEmpty()) uris.toTypedArray() else null)
    }

    val downloadHttpClient = remember {
        OkHttpClient.Builder()
            .connectTimeout(20, TimeUnit.SECONDS)
            .readTimeout(120, TimeUnit.SECONDS)
            .build()
    }

    fun persistDownloadedBytes(bytes: ByteArray, rawFilename: String, mimeType: String) {
        scope.launch {
            val safeName = rawFilename.substringAfterLast('/').substringAfterLast('\\')
                .replace(Regex("[\\\\/:*?\"<>|]"), "_")
                .ifBlank { "easycolab_download_${System.currentTimeMillis()}.bin" }
            val ext = safeName.substringAfterLast('.', "").lowercase(Locale.US)
            val isGalleryMedia = ext in setOf("png", "jpg", "jpeg", "webp", "mp4")

            val savedMsg = withContext(Dispatchers.IO) {
                try {
                    if (isGalleryMedia) {
                        val dst = File(vm.localGalleryDir, safeName)
                        FileOutputStream(dst).use { it.write(bytes) }
                        withContext(Dispatchers.Main) {
                            vm.refreshLocalMedia()
                            vm.selectMedia(dst)
                            if (vm.autoSaveToGallery) {
                                vm.saveMediaToSystemGallery(dst, silent = true)
                            }
                        }
                        L("已保存到作品库: $safeName", "Saved to Gallery: $safeName")
                    } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        val values = ContentValues().apply {
                            put(MediaStore.MediaColumns.DISPLAY_NAME, safeName)
                            put(MediaStore.MediaColumns.MIME_TYPE, mimeType.ifBlank { "application/octet-stream" })
                            put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/EasyColab")
                            put(MediaStore.MediaColumns.IS_PENDING, 1)
                        }
                        val uri = context.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                        if (uri != null) {
                            context.contentResolver.openOutputStream(uri)?.use { it.write(bytes) }
                            values.clear()
                            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
                            context.contentResolver.update(uri, values, null, null)
                            L("已保存到 Downloads/EasyColab: $safeName", "Saved to Downloads/EasyColab: $safeName")
                        } else {
                            val fallback = File(context.cacheDir, safeName)
                            FileOutputStream(fallback).use { it.write(bytes) }
                            L("已保存: $safeName", "Saved: $safeName")
                        }
                    } else {
                        val dlDir = File(
                            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS),
                            "EasyColab"
                        ).apply { mkdirs() }
                        FileOutputStream(File(dlDir, safeName)).use { it.write(bytes) }
                        L("已保存到 Downloads/EasyColab: $safeName", "Saved to Downloads/EasyColab: $safeName")
                    }
                } catch (e: Exception) {
                    L("保存下载文件失败: ${e.message}", "Download save failed: ${e.message}")
                }
            }
            vm.showToast(savedMsg)
        }
    }

    fun handleDataOrBlobBytes(dataUrl: String, filename: String, mimeType: String) {
        val commaIdx = dataUrl.indexOf(',')
        if (commaIdx <= 0) return
        val meta = dataUrl.substring(0, commaIdx)
        val payload = dataUrl.substring(commaIdx + 1)
        val bytes = try {
            if (meta.contains(";base64", ignoreCase = true)) {
                Base64.decode(payload, Base64.DEFAULT)
            } else {
                Uri.decode(payload).toByteArray(Charsets.UTF_8)
            }
        } catch (_: Exception) {
            return
        }
        persistDownloadedBytes(bytes, filename, mimeType)
    }

    BackHandler(enabled = true) {
        val wv = webViewRef
        if (wv != null && wv.canGoBack()) {
            wv.goBack()
        } else {
            onClose()
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            pendingFileCallback?.onReceiveValue(null)
            pendingFileCallback = null
            webViewRef?.apply {
                stopLoading()
                try {
                    clearCache(false)
                } catch (_: Throwable) {
                }
                removeJavascriptInterface("EasyColabBlobBridge")
                destroy()
            }
            webViewRef = null
        }
    }

    LaunchedEffect(useDesktopUa) {
        val wv = webViewRef ?: return@LaunchedEffect
        val targetUa = if (useDesktopUa) DESKTOP_CHROME_UA else defaultMobileUa.ifEmpty { null }
        if (wv.settings.userAgentString != targetUa) {
            wv.settings.userAgentString = targetUa
            wv.settings.useWideViewPort = true
            wv.settings.loadWithOverviewMode = true
            wv.reload()
        }
    }

    Surface(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .systemBarsPadding()
            .imePadding(),
        color = MaterialTheme.colorScheme.background
    ) {
        Column(modifier = Modifier.fillMaxSize()) {
            // Compact Top Bar
            Surface(
                color = MaterialTheme.colorScheme.surface,
                shadowElevation = 2.dp
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 8.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(2.dp)
                ) {
                    Text(
                        text = title,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier
                            .weight(1f)
                            .padding(start = 6.dp)
                    )

                    Surface(
                        onClick = { useDesktopUa = !useDesktopUa },
                        shape = CircleShape,
                        color = if (useDesktopUa) MaterialTheme.colorScheme.primary.copy(alpha = 0.16f)
                        else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.65f)
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 5.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Icon(
                                Icons.Default.DesktopWindows,
                                contentDescription = "Desktop UA",
                                tint = if (useDesktopUa) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(14.dp)
                            )
                            Spacer(Modifier.width(4.dp))
                            Text(
                                text = if (useDesktopUa) L("桌面", "Desk") else L("移动", "Mob"),
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = if (useDesktopUa) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1
                            )
                        }
                    }

                    IconButton(
                        onClick = {
                            authGate.resetAll()
                            webViewRef?.reload()
                        },
                        modifier = Modifier.size(36.dp)
                    ) {
                        Icon(Icons.Default.Refresh, contentDescription = L("刷新", "Refresh"), modifier = Modifier.size(18.dp))
                    }

                    IconButton(
                        onClick = { vm.openExternalOrCustomTab(context, currentUrl) },
                        modifier = Modifier.size(36.dp)
                    ) {
                        Icon(Icons.Default.OpenInBrowser, contentDescription = L("外部浏览器", "External Browser"), modifier = Modifier.size(18.dp))
                    }

                    IconButton(
                        onClick = {
                            vm.copyToClipboard(
                                context,
                                "EasyColab Admin Password",
                                vm.adminPassword,
                                L("已复制免密登录密码 (账号 easycolab)", "Copied password (user: easycolab)")
                            )
                        },
                        modifier = Modifier.size(36.dp)
                    ) {
                        Icon(Icons.Default.Key, contentDescription = L("复制密码", "Copy Password"), modifier = Modifier.size(18.dp))
                    }

                    IconButton(
                        onClick = onClose,
                        modifier = Modifier.size(36.dp)
                    ) {
                        Icon(Icons.Default.Close, contentDescription = L("关闭", "Close"), modifier = Modifier.size(20.dp))
                    }
                }
            }

            if (pageProgress in 1..99) {
                LinearProgressIndicator(
                    progress = { pageProgress / 100f },
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(2.dp)
                )
            }

            Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                AndroidView(
                    factory = { ctx ->
                        WebView(ctx).apply {
                            layoutParams = ViewGroup.LayoutParams(
                                ViewGroup.LayoutParams.MATCH_PARENT,
                                ViewGroup.LayoutParams.MATCH_PARENT
                            )
                            defaultMobileUa = settings.userAgentString.orEmpty()
                            settings.javaScriptEnabled = true
                            settings.domStorageEnabled = true
                            settings.allowFileAccess = true
                            settings.allowContentAccess = true
                            settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                            settings.setSupportZoom(true)
                            settings.builtInZoomControls = true
                            settings.displayZoomControls = false
                            settings.useWideViewPort = true
                            settings.loadWithOverviewMode = true
                            settings.mediaPlaybackRequiresUserGesture = false

                            addJavascriptInterface(
                                BlobDownloadBridge { dataUrl, filename, mime ->
                                    handleDataOrBlobBytes(dataUrl, filename, mime)
                                },
                                "EasyColabBlobBridge"
                            )

                            webViewClient = object : WebViewClient() {
                                override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                                    super.onPageStarted(view, url, favicon)
                                    if (!url.isNullOrBlank()) currentUrl = url
                                }

                                override fun onPageFinished(view: WebView?, url: String?) {
                                    super.onPageFinished(view, url)
                                    if (!url.isNullOrBlank()) currentUrl = url
                                    pageProgress = 100
                                    authGate.onPageFinished()
                                }

                                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                                    val target = request?.url?.toString().orEmpty()
                                    if (target.isEmpty()) return false
                                    if (isTrustedTunnelUrl(target, latestTrustedUrls)) {
                                        return false
                                    }
                                    if (target.startsWith("https://", ignoreCase = true) ||
                                        target.startsWith("http://", ignoreCase = true)
                                    ) {
                                        vm.openExternalOrCustomTab(ctx, target)
                                        return true
                                    }
                                    return true
                                }

                                override fun onReceivedHttpAuthRequest(
                                    view: WebView?,
                                    handler: HttpAuthHandler?,
                                    host: String?,
                                    realm: String?
                                ) {
                                    if (handler == null) return
                                    val pwd = latestAdminPassword
                                    val activeTrusted = latestTrustedUrls
                                    val pageUrl = view?.url
                                    val pageTrusted = pageUrl.isNullOrBlank() || isTrustedTunnelUrl(pageUrl, activeTrusted)
                                    val hostTrusted = isTrustedTunnelAuthHost(
                                        requestHost = host,
                                        requestScheme = "https",
                                        trustedUrls = activeTrusted
                                    )
                                    if (!hostTrusted || !pageTrusted || pwd.isBlank()) {
                                        handler.cancel()
                                        return
                                    }
                                    when (
                                        authGate.evaluateChallenge(
                                            host = host,
                                            realm = realm,
                                            password = pwd,
                                            useHttpAuthUsernamePassword = handler.useHttpAuthUsernamePassword()
                                        )
                                    ) {
                                        WebViewAuthDecision.PROCEED -> handler.proceed("easycolab", pwd)
                                        WebViewAuthDecision.CANCEL_SILENT -> handler.cancel()
                                        WebViewAuthDecision.CANCEL_AND_TOAST_401 -> {
                                            handler.cancel()
                                            vm.showToast(
                                                L(
                                                    "内置浏览器鉴权失败 (401)，请核对管理密码",
                                                    "WebView auth failed (401); verify Management Password"
                                                )
                                            )
                                        }
                                    }
                                }
                            }

                            webChromeClient = object : WebChromeClient() {
                                override fun onProgressChanged(view: WebView?, newProgress: Int) {
                                    pageProgress = newProgress
                                }

                                override fun onShowFileChooser(
                                    webView: WebView?,
                                    filePathCallback: ValueCallback<Array<Uri>>?,
                                    fileChooserParams: FileChooserParams?
                                ): Boolean {
                                    pendingFileCallback?.onReceiveValue(null)
                                    pendingFileCallback = filePathCallback
                                    val accept = normalizeWebViewAcceptMimeTypes(fileChooserParams?.acceptTypes)
                                    val allowMulti = fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                                    try {
                                        if (allowMulti) {
                                            multiFileChooser.launch(accept)
                                        } else {
                                            singleFileChooser.launch(accept)
                                        }
                                        return true
                                    } catch (_: Exception) {
                                        pendingFileCallback = null
                                        return false
                                    }
                                }
                            }

                            setDownloadListener(DownloadListener { dlUrl, userAgent, contentDisposition, mimeType, _ ->
                                val cleanUrl = dlUrl.orEmpty().trim()
                                if (cleanUrl.isEmpty()) return@DownloadListener
                                val guessedName = URLUtil.guessFileName(cleanUrl, contentDisposition, mimeType)
                                val safeMime = mimeType.orEmpty()

                                if (cleanUrl.startsWith("data:", ignoreCase = true)) {
                                    handleDataOrBlobBytes(cleanUrl, guessedName, safeMime)
                                    return@DownloadListener
                                }
                                if (cleanUrl.startsWith("blob:", ignoreCase = true)) {
                                    val jsUrl = org.json.JSONObject.quote(cleanUrl)
                                    val jsName = org.json.JSONObject.quote(guessedName)
                                    val jsMime = org.json.JSONObject.quote(safeMime)
                                    evaluateJavascript(
                                        """
                                        (function(){
                                            fetch($jsUrl).then(function(r){ return r.blob(); }).then(function(b){
                                                var fr = new FileReader();
                                                fr.onloadend = function(){
                                                    if (window.EasyColabBlobBridge && fr.result) {
                                                        window.EasyColabBlobBridge.saveBlob(fr.result, $jsName, b.type || $jsMime);
                                                    }
                                                };
                                                fr.readAsDataURL(b);
                                            });
                                        })();
                                        """.trimIndent(),
                                        null
                                    )
                                    return@DownloadListener
                                }

                                scope.launch {
                                    try {
                                        val activeTrusted = latestTrustedUrls
                                        val activePwd = latestAdminPassword
                                        val bytes = withContext(Dispatchers.IO) {
                                            val rb = Request.Builder().url(cleanUrl)
                                            if (isTrustedTunnelUrl(cleanUrl, activeTrusted) && activePwd.isNotBlank()) {
                                                rb.header("Authorization", encodeBasicAuthHeader("easycolab", activePwd))
                                            }
                                            if (!userAgent.isNullOrBlank()) {
                                                rb.header("User-Agent", userAgent)
                                            }
                                            downloadHttpClient.newCall(rb.build()).execute().use { resp ->
                                                if (!resp.isSuccessful) throw Exception("HTTP ${resp.code}")
                                                resp.body?.bytes() ?: ByteArray(0)
                                            }
                                        }
                                        if (bytes.isNotEmpty()) {
                                            persistDownloadedBytes(bytes, guessedName, safeMime)
                                        }
                                    } catch (e: Exception) {
                                        vm.showToast(L("下载失败: ${e.message}", "Download failed: ${e.message}"))
                                    }
                                }
                            })

                            webViewRef = this
                            if (isTrustedTunnelUrl(initialUrl, latestTrustedUrls)) {
                                loadedInitialUrl = initialUrl
                                loadUrl(initialUrl)
                            }
                        }
                    },
                    update = { wv ->
                        if (initialUrl.isNotBlank() &&
                            initialUrl != loadedInitialUrl &&
                            isTrustedTunnelUrl(initialUrl, latestTrustedUrls)
                        ) {
                            authGate.resetAll()
                            loadedInitialUrl = initialUrl
                            currentUrl = initialUrl
                            wv.stopLoading()
                            wv.loadUrl(initialUrl)
                        }
                    },
                    modifier = Modifier.fillMaxSize()
                )
            }
        }
    }
}
