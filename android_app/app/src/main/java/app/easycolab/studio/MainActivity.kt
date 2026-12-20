package app.easycolab.studio

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Cloud
import androidx.compose.material.icons.filled.NotificationsActive
import androidx.compose.material.icons.filled.Terminal
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner

private val EasyColabLightColors = lightColorScheme(
    primary = Color(0xFF2563EB),
    onPrimary = Color.White,
    secondary = Color(0xFF0891B2),
    background = Color(0xFFF3F5F9),
    surface = Color.White,
    surfaceVariant = Color(0xFFE5EAF2)
)

private val EasyColabDarkColors = darkColorScheme(
    primary = Color(0xFF60A5FA),
    onPrimary = Color(0xFF0B192C),
    secondary = Color(0xFF22D3EE),
    background = Color(0xFF0B1120),
    surface = Color(0xFF141D2F),
    surfaceVariant = Color(0xFF1E293B)
)

class MainActivity : ComponentActivity() {

    private val studioViewModel: StudioViewModel by viewModels()
    private val notificationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { _ -> }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        GpuNotificationHelper.ensureChannel(this)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && !GpuNotificationHelper.hasPermission(this)) {
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        consumeOAuthIntentIfPresent(intent)

        setContent {
            val darkTheme = isSystemInDarkTheme()
            MaterialTheme(
                colorScheme = if (darkTheme) EasyColabDarkColors else EasyColabLightColors
            ) {
                EasyColabRootApp(vm = studioViewModel)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        consumeOAuthIntentIfPresent(intent)
    }

    private fun consumeOAuthIntentIfPresent(incoming: Intent?) {
        if (incoming != null && studioViewModel.handleOAuthCallbackIntent(incoming)) {
            incoming.data = null
        }
    }
}

@Composable
fun EasyColabRootApp(vm: StudioViewModel) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val screenWidthDp = LocalConfiguration.current.screenWidthDp
    val isDesktopTablet = isDesktopTabletWidth(screenWidthDp)

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                vm.onAppResumed(context)
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    val navItems = listOf(
        Triple(AppTab.CREATE, Icons.Default.AutoAwesome, L("创作台", "Create")),
        Triple(AppTab.CLOUD, Icons.Default.Cloud, L("云算力", "Cloud")),
        Triple(AppTab.GALLERY, Icons.Default.VideoLibrary, L("作品库", "Gallery")),
        Triple(AppTab.SETTINGS, Icons.Default.Terminal, L("设置", "Console"))
    )

    @Composable
    fun ActiveTabContent() {
        when (vm.selectedTab) {
            AppTab.CREATE -> CreateTabScreen(vm = vm)
            AppTab.CLOUD -> CloudGpuTabScreen(vm = vm)
            AppTab.GALLERY -> GalleryTabScreen(vm = vm)
            AppTab.SETTINGS -> ConsoleAndSettingsTabScreen(vm = vm)
        }
    }

    Box(modifier = Modifier.fillMaxSize()) {
        if (isDesktopTablet) {
            DesktopTabletStudioLayout(vm = vm, screenWidthDp = screenWidthDp)
        } else {
            Scaffold(
                bottomBar = {
                    NavigationBar {
                        navItems.forEach { (tab, icon, label) ->
                            NavigationBarItem(
                                selected = vm.selectedTab == tab,
                                onClick = { vm.selectedTab = tab },
                                icon = { Icon(icon, contentDescription = label) },
                                label = { Text(label, maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis) }
                            )
                        }
                    }
                }
            ) { innerPadding ->
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding)
                ) {
                    ActiveTabContent()
                }
            }
        }

        // Fullscreen Authenticated In-App WebView Modal (ComfyUI Canvas or Full Gradio Web UI)
        vm.embeddedWebUrl?.let { webUrl ->
            key(webUrl, vm.webViewSessionEpoch) {
                EmbeddedWebCanvasScreen(
                    vm = vm,
                    initialUrl = webUrl,
                    title = vm.embeddedWebTitle,
                    onClose = { vm.closeEmbeddedWebCanvas() }
                )
            }
        }

        // Persistent Dismissible GPU Allocation Banner
        AnimatedVisibility(
            visible = vm.persistentAlertBanner != null,
            enter = slideInVertically(initialOffsetY = { -it }) + fadeIn(),
            exit = slideOutVertically(targetOffsetY = { -it }) + fadeOut(),
            modifier = Modifier
                .align(Alignment.TopCenter)
                .statusBarsPadding()
                .padding(top = 10.dp, start = 16.dp, end = 16.dp)
        ) {
            Surface(
                shape = RoundedCornerShape(16.dp),
                color = Color(0xFF065F46),
                border = BorderStroke(1.dp, Color(0xFF34D399).copy(alpha = 0.65f)),
                shadowElevation = 10.dp
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.NotificationsActive,
                        contentDescription = null,
                        tint = Color(0xFF6EE7B7)
                    )
                    Text(
                        text = vm.persistentAlertBanner.orEmpty(),
                        color = Color.White,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.weight(1f, fill = false)
                    )
                    TextButton(onClick = { vm.dismissPersistentAlertBanner() }) {
                        Text(
                            text = L("知道了", "Dismiss"),
                            color = Color(0xFFA7F3D0),
                            fontWeight = FontWeight.Bold
                        )
                    }
                }
            }
        }

        // Floating Toast Banner
        AnimatedVisibility(
            visible = vm.toastBanner != null,
            enter = slideInVertically(initialOffsetY = { -it }) + fadeIn(),
            exit = slideOutVertically(targetOffsetY = { -it }) + fadeOut(),
            modifier = Modifier
                .align(Alignment.TopCenter)
                .statusBarsPadding()
                .padding(top = 10.dp, start = 20.dp, end = 20.dp)
        ) {
            Surface(
                shape = CircleShape,
                color = Color(0xFF0F172A).copy(alpha = 0.92f),
                shadowElevation = 6.dp
            ) {
                Text(
                    text = vm.toastBanner.orEmpty(),
                    color = Color.White,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 9.dp)
                )
            }
        }
    }

    if (vm.showOnboardingDialog) {
        OnboardingGuideDialog(
            onDismiss = { vm.setOnboardingVisible(false) },
            onJumpToCloud = {
                vm.setOnboardingVisible(false)
                vm.selectedTab = if (isDesktopTablet) AppTab.CREATE else AppTab.CLOUD
            }
        )
    }
}

@Composable
private fun OnboardingGuideDialog(
    onDismiss: () -> Unit,
    onJumpToCloud: () -> Unit
) {
    var step by remember { mutableIntStateOf(0) }
    val steps = listOf(
        Triple(
            L("1. 一键绑定 Google 账号", "1. 1-Tap Google Sign-In"),
            L("在「云算力」页点击绑定 Google 账号，通过系统安全标签页完成授权后将自动跳回 App，实时同步付费 CU 余额。", "Sign in with Google via Chrome Custom Tabs — redirects right back to the app and syncs your paid CU balance."),
            "☁️"
        ),
        Triple(
            L("2. 免网页唤醒 L4 / G4 云端显卡", "2. Headless L4 / G4 Wake"),
            L("无需打开 Colab 网页，一键分配 L4 (24GB) 或 G4 (96GB) 实例并自动挂载 Google Drive 独立通道与云端热更新。", "Provision L4 (24GB) or G4 (96GB) VMs headlessly with dedicated rclone Google Drive persistence & cloud hot-update."),
            "⚡"
        ),
        Triple(
            L("3. SimpAI + ComfyUI 多工作区 + 内置免密画布", "3. SimpAI + ComfyUI Multi-Workspace + Built-in Canvas"),
            L("内置 SimpAI 全能台（105+ 预设、无限画布与 Forge Neo）、全能整合、Qwen 2.1、H3 与 SDXL 多工作区，支持内置免密全屏画布与文件上传。", "Includes SimpAI Studio (105+ presets, Infinite Canvas & Forge Neo), All-in-One, Qwen 2.1, H3 & SDXL workspaces with built-in auto-auth WebView canvas & file upload."),
            "🎬"
        ),
        Triple(
            L("4. 自动存相册 & 零闲置扣费", "4. Auto-Save & Zero Idle Drain"),
            L("生成成片自动存入手机系统相册；闲置超时自动关机，也可随时一键销毁所有云端实例将扣费归零 (0.00 CU/h)。", "Outputs auto-save to Android Gallery; idle auto-sleep and 1-tap VM termination protect your CU balance."),
            "🛡️"
        )
    )

    val (title, body, iconText) = steps[step]

    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(iconText, fontSize = 22.sp)
                Spacer(Modifier.width(8.dp))
                Text(title, fontWeight = FontWeight.Bold, fontSize = 17.sp)
            }
        },
        text = {
            Column {
                Text(body, fontSize = 14.sp, lineHeight = 20.sp)
                Spacer(Modifier.height(12.dp))
                Text(
                    text = "${step + 1} / ${steps.size}",
                    fontSize = 12.sp,
                    color = MaterialTheme.colorScheme.primary,
                    fontWeight = FontWeight.SemiBold
                )
            }
        },
        confirmButton = {
            if (step < steps.lastIndex) {
                Button(onClick = { step += 1 }) {
                    Text(L("下一步", "Next"))
                }
            } else {
                Button(onClick = onJumpToCloud) {
                    Text(L("前往云算力绑定", "Go to Cloud Tab"))
                }
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text(L("跳过", "Skip"))
            }
        },
        shape = RoundedCornerShape(20.dp)
    )
}
