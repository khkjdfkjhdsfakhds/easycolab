package app.easycolab.studio

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandHorizontally
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkHorizontally
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.HelpOutline
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.CleaningServices
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Cloud
import androidx.compose.material.icons.filled.CloudSync
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DeleteSweep
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Layers
import androidx.compose.material.icons.filled.Memory
import androidx.compose.material.icons.filled.PhotoLibrary
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Storage
import androidx.compose.material.icons.filled.Terminal
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.util.Locale

private data class DesktopStudioPalette(val isDark: Boolean) {
    val sidebarBackground: Color
        get() = if (isDark) Color(0xFF1C1F25) else Color(0xFFE9EDF4)
    val sidebarCardFill: Color
        get() = if (isDark) Color(0xFF272B33) else Color(0xFFFBFDFE)
    val workspaceCanvas: Color
        get() = if (isDark) Color(0xFF121418) else Color(0xFFF8F9FB)
    val workspaceCardFill: Color
        get() = if (isDark) Color(0xFF202229) else Color.White
    val logHeaderBackground: Color
        get() = if (isDark) Color(0xFF1A1C23) else Color(0xFFECEFF3)
    val logPanelBackground: Color
        get() = if (isDark) Color(0xFF16181E) else Color(0xFFEFF1F5)
    val logTerminalFill: Color
        get() = Color(0xFF12151B)
    val splitDivider: Color
        get() = if (isDark) Color.White.copy(alpha = 0.14f) else Color(0xFFC2CCDB)
    val cardBorder: Color
        get() = if (isDark) Color.White.copy(alpha = 0.09f) else Color(0xFFD1D9E6)
    val inputFill: Color
        get() = if (isDark) Color(0xFF17191E) else Color(0xFFFBFDFE)
}

@Composable
fun DesktopTabletStudioLayout(
    vm: StudioViewModel,
    screenWidthDp: Int
) {
    val palette = DesktopStudioPalette(isDark = isSystemInDarkTheme())
    val sidebarWidth = resolveTabletSidebarWidthDp(screenWidthDp).dp
    val defaultLogExpanded = shouldDefaultExpandLogPanel(screenWidthDp)

    var showRightLogPanel by remember { mutableStateOf(defaultLogExpanded) }
    LaunchedEffect(defaultLogExpanded) {
        showRightLogPanel = defaultLogExpanded
    }

    var showPortableConfigPasteDialog by remember { mutableStateOf(false) }
    var pendingSidebarProfileSwitch by remember { mutableStateOf<ComfyProfileItem?>(null) }

    pendingSidebarProfileSwitch?.let { targetProf ->
        AlertDialog(
            onDismissRequest = { pendingSidebarProfileSwitch = null },
            title = { Text(L("切换独立工作区并停止当前画布？", "Switch Workspace & Stop Active Canvas?")) },
            text = {
                val curNameZh = if (vm.isSimpAIProfileSelected) "SimpAI 工作台" else "ComfyUI"
                val curNameEn = if (vm.isSimpAIProfileSelected) "SimpAI Studio" else "ComfyUI"
                Text(
                    L(
                        "当前 $curNameZh 正在运行或启动中，切换至「${targetProf.localizedTitle}」将先同步数据并停止当前服务。",
                        "$curNameEn is running or starting. Switching to \"${targetProf.localizedTitle}\" will sync data and stop the current server."
                    )
                )
            },
            confirmButton = {
                Button(
                    onClick = {
                        pendingSidebarProfileSwitch = null
                        vm.allAvailableModels.firstOrNull { it.id == "comfyui_studio" }?.let {
                            vm.switchSelectedModel(it)
                        }
                        vm.switchComfyWorkspaceProfile(targetProf.id)
                        if (vm.selectedTab != AppTab.CREATE) vm.selectedTab = AppTab.CREATE
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
                ) {
                    Text(L("停止并切换", "Stop & Switch"))
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingSidebarProfileSwitch = null }) {
                    Text(L("取消", "Cancel"))
                }
            }
        )
    }

    Row(
        modifier = Modifier
            .fillMaxSize()
            .background(palette.workspaceCanvas)
            .statusBarsPadding()
            .navigationBarsPadding()
    ) {
        // 1. Left Control Sidebar
        Column(
            modifier = Modifier
                .width(sidebarWidth)
                .fillMaxHeight()
                .background(palette.sidebarBackground)
        ) {
            SidebarSeamlessHeader(vm = vm, palette = palette)
            HorizontalDivider(thickness = 1.dp, color = palette.splitDivider)
            SidebarControlContent(
                vm = vm,
                palette = palette,
                onOpenPasteConfigDialog = { showPortableConfigPasteDialog = true },
                onRequestProfileSwitchConfirm = { pendingSidebarProfileSwitch = it }
            )
        }

        // Crisp 1dp vertical divider
        Box(
            modifier = Modifier
                .width(1.dp)
                .fillMaxHeight()
                .background(palette.splitDivider)
        )

        // 2. Center Main Workspace
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxHeight()
                .background(palette.workspaceCanvas)
        ) {
            CenterWorkspaceSeamlessHeader(
                vm = vm,
                palette = palette,
                showRightLogPanel = showRightLogPanel,
                onToggleLogPanel = { showRightLogPanel = !showRightLogPanel }
            )
            HorizontalDivider(thickness = 1.dp, color = palette.splitDivider)
            CenterWorkspaceBody(
                vm = vm,
                screenWidthDp = screenWidthDp,
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
            )
        }

        // 3. Right Collapsible Runtime Log Panel
        AnimatedVisibility(
            visible = showRightLogPanel,
            enter = expandHorizontally(expandFrom = Alignment.End) + fadeIn(),
            exit = shrinkHorizontally(shrinkTowards = Alignment.End) + fadeOut()
        ) {
            Row(modifier = Modifier.fillMaxHeight()) {
                Box(
                    modifier = Modifier
                        .width(1.dp)
                        .fillMaxHeight()
                        .background(palette.splitDivider)
                )
                Column(
                    modifier = Modifier
                        .width(TABLET_LOG_PANEL_WIDTH_DP.dp)
                        .fillMaxHeight()
                        .background(palette.logPanelBackground)
                ) {
                    RightLogPanelSeamlessHeader(
                        vm = vm,
                        palette = palette,
                        onCollapse = { showRightLogPanel = false }
                    )
                    HorizontalDivider(thickness = 1.dp, color = palette.splitDivider)
                    RightLogPanelBody(
                        vm = vm,
                        palette = palette,
                        modifier = Modifier
                            .weight(1f)
                            .fillMaxWidth()
                    )
                }
            }
        }
    }

    CloudInstanceDialogs(vm = vm)

    if (vm.showAddCustomModelDialog) {
        AddCustomHFModelDialog(vm = vm)
    }

    if (showPortableConfigPasteDialog) {
        PortableConfigPasteDialog(
            vm = vm,
            onDismiss = { showPortableConfigPasteDialog = false }
        )
    }
}

@Composable
private fun SidebarSeamlessHeader(
    vm: StudioViewModel,
    palette: DesktopStudioPalette
) {
    val context = LocalContext.current
    val shortGpu = remember(vm.isConnected, vm.gpuName) {
        when {
            !vm.isConnected -> ""
            vm.gpuName.contains("PRO 6000", ignoreCase = true) || vm.gpuName.contains("G4") -> "G4"
            vm.gpuName.contains("H100", ignoreCase = true) -> "H100"
            vm.gpuName.contains("A100", ignoreCase = true) -> "A100"
            vm.gpuName.contains("L4", ignoreCase = true) -> "L4"
            vm.gpuName.contains("T4", ignoreCase = true) -> "T4"
            else -> vm.gpuName.split(" ").firstOrNull().orEmpty().take(6)
        }
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(48.dp)
            .padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        // Stylized EasyColab badge mirroring macOS icon
        Box(
            modifier = Modifier
                .size(22.dp)
                .clip(RoundedCornerShape(6.dp))
                .background(Color(0xFFE0F2FE)),
            contentAlignment = Alignment.Center
        ) {
            Icon(
                imageVector = Icons.Default.Cloud,
                contentDescription = null,
                tint = Color.White,
                modifier = Modifier.size(16.dp)
            )
            Canvas(modifier = Modifier.fillMaxSize()) {
                val p0 = Offset(size.width * 0.28f, size.height * 0.58f)
                val p1 = Offset(size.width * 0.50f, size.height * 0.42f)
                val p2 = Offset(size.width * 0.72f, size.height * 0.58f)
                val path = Path().apply {
                    moveTo(p0.x, p0.y)
                    lineTo(p1.x, p1.y)
                    lineTo(p2.x, p2.y)
                }
                drawPath(
                    path = path,
                    color = Color(0xFFFA6E30),
                    style = Stroke(width = 1.6.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
                )
            }
        }

        Text(
            text = "EasyColab",
            fontSize = 14.sp,
            fontWeight = FontWeight.Bold,
            maxLines = 1,
            softWrap = false
        )

        Surface(
            shape = CircleShape,
            color = if (vm.isConnected) Color(0xFF10B981).copy(alpha = 0.14f)
            else palette.sidebarCardFill,
            border = BorderStroke(0.8.dp, if (vm.isConnected) Color(0xFF10B981).copy(alpha = 0.35f) else palette.cardBorder),
            modifier = Modifier.clickable { vm.refreshAccountAndRemoteStatus() }
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 7.dp, vertical = 3.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(6.dp)
                        .clip(CircleShape)
                        .background(if (vm.isConnected) Color(0xFF10B981) else Color(0xFF9CA3AF))
                )
                Text(
                    text = if (vm.isConnected) shortGpu.ifEmpty { L("在线", "Live") } else L("离线", "Off"),
                    fontSize = 10.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = if (vm.isConnected) Color(0xFF059669) else MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    softWrap = false
                )
            }
        }

        Spacer(Modifier.weight(1f))

        IconButton(
            onClick = { vm.updateMaskServerURL(!vm.maskServerURL) },
            modifier = Modifier.size(28.dp)
        ) {
            Icon(
                imageVector = if (vm.maskServerURL) Icons.Default.VisibilityOff else Icons.Default.Visibility,
                contentDescription = L("隐私打码", "Privacy Mask"),
                tint = if (vm.maskServerURL) Color(0xFFF59E0B) else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(16.dp)
            )
        }

        Surface(
            shape = CircleShape,
            color = palette.sidebarCardFill,
            border = BorderStroke(0.8.dp, palette.cardBorder),
            modifier = Modifier.clickable { LanguageManager.toggle(context) }
        ) {
            Text(
                text = if (LanguageManager.isEN) "中" else "EN",
                fontSize = 10.5.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                softWrap = false,
                modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.5.dp)
            )
        }

        IconButton(
            onClick = { vm.setOnboardingVisible(true) },
            modifier = Modifier.size(28.dp)
        ) {
            Icon(
                imageVector = Icons.AutoMirrored.Filled.HelpOutline,
                contentDescription = L("使用指南", "Guide"),
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(17.dp)
            )
        }
    }
}

@Composable
private fun SidebarSectionCard(
    title: String,
    icon: ImageVector,
    palette: DesktopStudioPalette,
    badge: String? = null,
    content: @Composable ColumnScope.() -> Unit
) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = palette.sidebarCardFill,
        border = BorderStroke(0.9.dp, palette.cardBorder),
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier.padding(11.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(
                        imageVector = icon,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.size(15.dp)
                    )
                    Text(
                        text = title,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                if (!badge.isNullOrBlank()) {
                    Surface(
                        shape = CircleShape,
                        color = MaterialTheme.colorScheme.primary.copy(alpha = 0.11f)
                    ) {
                        Text(
                            text = badge,
                            fontSize = 10.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.primary,
                            maxLines = 1,
                            softWrap = false,
                            modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp)
                        )
                    }
                }
            }
            content()
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SidebarControlContent(
    vm: StudioViewModel,
    palette: DesktopStudioPalette,
    onOpenPasteConfigDialog: () -> Unit,
    onRequestProfileSwitchConfirm: (ComfyProfileItem) -> Unit
) {
    val activeInstancesCount = maxOf(vm.activeCloudAssignments.size, vm.activeVMCount)
    var showFallbackTunnel by remember {
        mutableStateOf(vm.colabServerURL.isNotBlank() || !vm.cliLoggedIn)
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = 11.dp, top = 11.dp, end = 11.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        // Card 1: Colab Compute Instance
        SidebarSectionCard(
            title = L("Colab 算力实例", "Colab Compute Instance"),
            icon = Icons.Default.Memory,
            palette = palette,
            badge = if (vm.isConnected) {
                if (activeInstancesCount > 1) L("${activeInstancesCount} 台在线", "$activeInstancesCount Live")
                else L("在线", "Online")
            } else {
                L("离线", "Offline")
            }
        ) {
            GoogleAccountStatusRow(vm = vm, showRefreshButton = true)

            if (vm.cliLoggedIn) {
                GpuWakeControlsSection(vm = vm, compact = true, controlsEnabled = true)

                if (vm.activeCloudAssignments.isNotEmpty() || vm.activeVMCount > 0) {
                    HorizontalDivider(color = palette.splitDivider.copy(alpha = 0.6f))
                    ActiveCloudAssignmentsSection(vm = vm, compact = true)
                    TerminateAllVmsButton(vm = vm, compact = true)
                }
            }

            HorizontalDivider(color = palette.splitDivider.copy(alpha = 0.6f))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { showFallbackTunnel = !showFallbackTunnel },
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = L("手动隧道连接与密码", "Manual Tunnel & Password"),
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Icon(
                    imageVector = if (showFallbackTunnel) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(16.dp)
                )
            }
            AnimatedVisibility(visible = showFallbackTunnel) {
                Column(verticalArrangement = Arrangement.spacedBy(7.dp)) {
                    CloudTunnelFallbackContent(vm = vm, showHeader = false, compact = true)
                }
            }
        }

        // Card 2: Compute Quota, Auto-Sleep & Portable Google Drive Channel
        SidebarSectionCard(
            title = L("额度休眠与 Drive 通道", "Quota, Auto-Sleep & Drive"),
            icon = Icons.Default.Storage,
            palette = palette,
            badge = if (vm.officialCUBalance != null) {
                String.format(Locale.US, "%.1f CU", vm.displayRemainingCU)
            } else null
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(7.dp)
            ) {
                MetricTile(
                    label = L("剩余 CU", "CU Balance"),
                    value = if (vm.officialCUBalance != null) String.format(Locale.US, "%.2f", vm.displayRemainingCU) else "--",
                    accent = Color(0xFF10B981),
                    modifier = Modifier.weight(1f)
                )
                MetricTile(
                    label = L("扣费速率", "Burn Rate"),
                    value = String.format(Locale.US, "%.2f/h", vm.displayBurnRate),
                    accent = if (vm.displayBurnRate > 0.0) Color(0xFFF59E0B) else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f)
                )
            }

            IdleAutoSleepControls(vm = vm)

            if (vm.isConnected && activeInstancesCount == 0) {
                TerminateAllVmsButton(vm = vm, compact = true)
            }

            HorizontalDivider(color = palette.splitDivider.copy(alpha = 0.6f))
            Text(
                text = L("Google Drive 便携通道与热更新", "Google Drive Portable Config"),
                fontSize = 11.5.sp,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            PortableConfigSectionContent(
                vm = vm,
                compact = true,
                onOpenPasteDialog = onOpenPasteConfigDialog
            )
        }

        // Card 3: Models & Cloud Workspace Selector (Full vertical/wrapped visibility, NO clipped phone strip)
        SidebarSectionCard(
            title = L("模型与云端工作台", "Models & Cloud Studios"),
            icon = Icons.Default.Layers,
            palette = palette,
            badge = if (vm.comfyRunning) L("画布在线", "Canvas Live") else null
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                vm.allAvailableModels.forEach { spec ->
                    val isSelected = vm.selectedModelId == spec.id
                    val isResident = vm.loadedModelIds.contains(spec.id) || (vm.loadedModelId == spec.id && vm.modelLoaded)
                    Surface(
                        shape = RoundedCornerShape(9.dp),
                        color = if (isSelected) MaterialTheme.colorScheme.primary.copy(alpha = 0.12f)
                        else palette.inputFill,
                        border = BorderStroke(
                            width = if (isSelected) 1.1.dp else 0.7.dp,
                            color = if (isSelected) MaterialTheme.colorScheme.primary.copy(alpha = 0.55f) else palette.cardBorder
                        ),
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable {
                                vm.switchSelectedModel(spec)
                                if (vm.selectedTab != AppTab.CREATE) vm.selectedTab = AppTab.CREATE
                            }
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 9.dp, vertical = 7.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(26.dp)
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(
                                        if (isSelected) MaterialTheme.colorScheme.primary
                                        else MaterialTheme.colorScheme.primary.copy(alpha = 0.12f)
                                    ),
                                contentAlignment = Alignment.Center
                            ) {
                                Icon(
                                    imageVector = when (spec.modality) {
                                        ModelModality.COMFY_UI -> Icons.Default.AutoAwesome
                                        ModelModality.LLM_VLM -> Icons.Default.Psychology
                                        ModelModality.VIDEO_AUDIO -> Icons.Default.VideoLibrary
                                        ModelModality.IMAGE -> Icons.Default.PhotoLibrary
                                    },
                                    contentDescription = null,
                                    tint = if (isSelected) Color.White else MaterialTheme.colorScheme.primary,
                                    modifier = Modifier.size(14.dp)
                                )
                            }

                            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                                ) {
                                    Text(
                                        text = spec.name,
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f, fill = false)
                                    )
                                    if (spec.modality == ModelModality.COMFY_UI) {
                                        val pillText = when {
                                            vm.isWorkspaceSwitching -> L("切换中", "Switching")
                                            vm.isStoppingComfyUI -> L("停止中", "Stopping")
                                            vm.comfyStarting -> L("启动中", "Booting")
                                            vm.comfyPrewarmState == "warming" -> L("预热中", "Warming")
                                            vm.comfyRunning -> L("在线", "Live")
                                            else -> null
                                        }
                                        if (pillText != null) {
                                            val pillColor = if (vm.comfyRunning && !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI) Color(0xFF059669) else Color(0xFFD97706)
                                            Text(
                                                text = pillText,
                                                fontSize = 9.5.sp,
                                                fontWeight = FontWeight.Bold,
                                                color = pillColor,
                                                modifier = Modifier
                                                    .clip(CircleShape)
                                                    .background(pillColor.copy(alpha = 0.14f))
                                                    .padding(horizontal = 5.dp, vertical = 1.dp)
                                            )
                                        }
                                    } else if (isResident) {
                                        Text(
                                            text = L("显存常驻", "VRAM"),
                                            fontSize = 9.5.sp,
                                            fontWeight = FontWeight.Bold,
                                            color = Color(0xFF059669),
                                            modifier = Modifier
                                                .clip(CircleShape)
                                                .background(Color(0xFF10B981).copy(alpha = 0.14f))
                                                .padding(horizontal = 5.dp, vertical = 1.dp)
                                        )
                                    }
                                }
                                Text(
                                    text = spec.badge,
                                    fontSize = 10.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }

                            if (spec.isCustom) {
                                IconButton(
                                    onClick = { vm.removeCustomHFModel(spec) },
                                    modifier = Modifier.size(22.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.Close,
                                        contentDescription = L("移除", "Remove"),
                                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.size(13.dp)
                                    )
                                }
                            } else if (isSelected) {
                                Icon(
                                    imageVector = Icons.Default.CheckCircle,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.primary,
                                    modifier = Modifier.size(15.dp)
                                )
                            }
                        }
                    }
                }
            }

            // Direct ComfyUI / SimpAI Workspace Profile Switcher right in Sidebar
            Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Text(
                    text = L("独立工作台直达 (ComfyUI / SimpAI)", "Direct Studio Profiles"),
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    val activeProfId = normalizeComfyProfileId(vm.comfyWorkspaceProfile)
                    val isComfyActive = vm.activeModelSpec.modality == ModelModality.COMFY_UI
                    val effectiveSwitchingTarget = vm.switchingTargetProfile ?: vm.remoteTargetProfile.takeIf { it.isNotBlank() }
                    vm.availableComfyProfiles.forEach { prof ->
                        val profSelected = isComfyActive && activeProfId == prof.id
                        val isSwitchingToThis = vm.isWorkspaceSwitching && effectiveSwitchingTarget == prof.id
                        FilterChip(
                            selected = profSelected || isSwitchingToThis,
                            enabled = !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI,
                            onClick = {
                                if (activeProfId != prof.id && (vm.comfyRunning || vm.comfyStarting)) {
                                    // Do NOT mutate selectedModelId/selectedTab until user confirms the dialog
                                    onRequestProfileSwitchConfirm(prof)
                                } else {
                                    if (!isComfyActive) {
                                        vm.allAvailableModels.firstOrNull { it.id == "comfyui_studio" }?.let {
                                            vm.switchSelectedModel(it)
                                        }
                                        if (vm.selectedTab != AppTab.CREATE) vm.selectedTab = AppTab.CREATE
                                    }
                                    if (activeProfId != prof.id) {
                                        vm.switchComfyWorkspaceProfile(prof.id)
                                    }
                                }
                            },
                            label = {
                                Text(
                                    if (isSwitchingToThis) L("${prof.localizedTitle} (...)", "${prof.localizedTitle} (...)")
                                    else prof.localizedTitle,
                                    fontSize = 11.sp,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                        )
                    }
                }
            }

            OutlinedButton(
                onClick = {
                    vm.customModelErrorMessage = ""
                    vm.showAddCustomModelDialog = true
                },
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                modifier = Modifier.fillMaxWidth()
            ) {
                Icon(Icons.Default.Add, contentDescription = null, modifier = Modifier.size(15.dp))
                Spacer(Modifier.width(4.dp))
                Text(L("导入自定义 HuggingFace 模型", "Import Custom HF Repo"), fontSize = 11.5.sp, maxLines = 1, softWrap = false)
            }

            if (vm.loadedModelsDetail.isNotEmpty()) {
                HorizontalDivider(color = palette.splitDivider.copy(alpha = 0.6f))
                Text(
                    text = L("显存共驻 (${vm.loadedModelsDetail.size})", "In VRAM (${vm.loadedModelsDetail.size})"),
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                ResidentVramModelsList(vm = vm)
            }
        }

        // Card 4: Adaptive Persistence / Sampling Parameters
        SidebarAdaptiveParamsCard(vm = vm, palette = palette)
    }
}

@Composable
private fun SidebarAdaptiveParamsCard(
    vm: StudioViewModel,
    palette: DesktopStudioPalette
) {
    val spec = vm.activeModelSpec
    val title = when (spec.modality) {
        ModelModality.COMFY_UI -> L("云盘持久化与控制", "Persistence & Controls")
        ModelModality.LLM_VLM -> L("推理与上下文参数", "Reasoning & Context Params")
        ModelModality.VIDEO_AUDIO, ModelModality.IMAGE -> L("采样与分辨率参数", "Sampling & Resolution Params")
    }

    SidebarSectionCard(
        title = title,
        icon = Icons.Default.Tune,
        palette = palette
    ) {
        when (spec.modality) {
            ModelModality.COMFY_UI -> {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(L("持久化架构", "Persistence"), fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(
                        text = localizeServerText(vm.comfyPersistenceLabel),
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = if (vm.drivePersisted) Color(0xFF059669) else MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(start = 8.dp)
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Text(L("节点 / 权重 / 流程", "Nodes / Weights / WFs"), fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(
                        text = "${vm.comfyCustomNodesCount} · ${vm.comfyModelsCount} · ${maxOf(vm.comfyWorkflowsCount, vm.comfyActiveWorkflows.size)}",
                        fontSize = 11.5.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Medium
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Text(L("画布队列", "Queue"), fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(
                        text = L("运行 ${vm.comfyQueueRunning} · 排队 ${vm.comfyQueuePending}", "Run ${vm.comfyQueueRunning} · Pend ${vm.comfyQueuePending}"),
                        fontSize = 11.5.sp,
                        fontWeight = FontWeight.Medium,
                        color = if (vm.comfyQueueRunning > 0) Color(0xFF059669) else MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = L("启动前释放其它显存模型", "Unload other VRAM on start"),
                        fontSize = 11.5.sp,
                        modifier = Modifier.weight(1f)
                    )
                    Switch(checked = vm.comfyUnloadOthersOnStart, onCheckedChange = { vm.comfyUnloadOthersOnStart = it })
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    OutlinedButton(
                        onClick = {
                            if (vm.isSimpAIProfileSelected) vm.syncSimpAIStateNow()
                            else vm.syncRemoteComfyUIToDrive()
                        },
                        enabled = vm.isConnected && !vm.comfySyncingDrive && !vm.isSyncingSimpAIState && !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp),
                        modifier = Modifier.weight(1f)
                    ) {
                        Icon(Icons.Default.CloudSync, contentDescription = null, modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(
                            if (vm.comfySyncingDrive || vm.isSyncingSimpAIState) L("同步中...", "Syncing...")
                            else L("同步云盘", "Sync Drive"),
                            fontSize = 11.sp,
                            maxLines = 1,
                            softWrap = false
                        )
                    }
                    OutlinedButton(
                        onClick = { vm.freeRemoteComfyUIVRAM() },
                        enabled = vm.isConnected && vm.comfyRunning && !vm.isFreeingComfyVRAM && !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp),
                        modifier = Modifier.weight(1f)
                    ) {
                        Icon(Icons.Default.CleaningServices, contentDescription = null, modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(L("释放显存", "Free VRAM"), fontSize = 11.sp, maxLines = 1, softWrap = false)
                    }
                }
                Text(
                    text = L("快速文件夹（直接查看/下载生图）", "Quick Folders (Direct Output & Files)"),
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                val quickFolders = listOf(
                    Triple("output", "输出目录", "Output"),
                    Triple("temp", "临时预览", "Temp"),
                    Triple("input", "输入目录", "Input"),
                    Triple("checkpoints", "checkpoints", "Checkpoints"),
                    Triple("loras", "lora目录", "LoRAs"),
                    Triple("comfy_root", "主目录", "Comfy Root")
                )
                quickFolders.chunked(3).forEach { rowItems ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        rowItems.forEach { (key, zh, en) ->
                            FilledTonalButton(
                                onClick = { vm.openEmbeddedQuickFolder(key, zh, en) },
                                enabled = vm.isConnected && vm.normalizedBaseURL.isNotBlank(),
                                contentPadding = PaddingValues(horizontal = 6.dp, vertical = 4.dp),
                                modifier = Modifier.weight(1f)
                            ) {
                                Text(L(zh, en), fontSize = 10.5.sp, maxLines = 1, softWrap = false)
                            }
                        }
                    }
                }
                if (vm.comfyRecentOutputs.isNotEmpty()) {
                    var sidebarRecentExpanded by remember { mutableStateOf(false) }
                    HorizontalDivider(modifier = Modifier.padding(vertical = 2.dp))
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(6.dp))
                            .clickable { sidebarRecentExpanded = !sidebarRecentExpanded }
                            .padding(vertical = 3.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = L(
                                "最近成片直拉 (${vm.comfyRecentOutputs.size})",
                                "Recent Outputs (${vm.comfyRecentOutputs.size})"
                            ),
                            fontSize = 11.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Icon(
                            imageVector = if (sidebarRecentExpanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    if (sidebarRecentExpanded) {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            vm.comfyRecentOutputs.take(8).forEach { outItem ->
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        text = outItem.filename,
                                        fontSize = 10.5.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f)
                                    )
                                    IconButton(
                                        onClick = { vm.pullComfyOutputToPhone(outItem) },
                                        enabled = vm.comfyPullingOutputRelPath == null,
                                        modifier = Modifier.size(26.dp)
                                    ) {
                                        if (vm.comfyPullingOutputRelPath == outItem.relPath) {
                                            CircularProgressIndicator(modifier = Modifier.size(12.dp), strokeWidth = 1.5.dp)
                                        } else {
                                            Icon(Icons.Default.Download, contentDescription = null, modifier = Modifier.size(14.dp))
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            ModelModality.LLM_VLM -> {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(L("深度思维链 (<think>)", "Thinking Mode"), fontSize = 12.sp)
                    Switch(checked = vm.enableThinking, onCheckedChange = { vm.updateEnableThinking(it) })
                }
                if (vm.enableThinking) {
                    Text(L("思考深度", "Reasoning Effort"), fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        listOf("low" to L("精简", "Low"), "medium" to L("均衡", "Med"), "high" to L("深入", "High"), "xhigh" to L("极深", "Max")).forEach { (key, label) ->
                            FilterChip(
                                selected = vm.reasoningEffort == key,
                                onClick = { vm.reasoningEffort = key },
                                label = { Text(label, fontSize = 10.5.sp, maxLines = 1, softWrap = false) },
                                modifier = Modifier.weight(1f)
                            )
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = L("上下文窗口: ${vm.contextLengthK}K", "Context: ${vm.contextLengthK}K"),
                        fontSize = 11.5.sp,
                        fontWeight = FontWeight.Medium
                    )
                    TextButton(
                        onClick = { vm.syncContextLengthNow() },
                        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 2.dp)
                    ) {
                        Text(L("同步云端", "Sync"), fontSize = 11.sp)
                    }
                }
                Slider(
                    value = vm.contextLengthK.toFloat(),
                    onValueChange = { vm.updateContextLengthK(it.toInt()) },
                    valueRange = 4f..256f
                )
            }

            ModelModality.VIDEO_AUDIO, ModelModality.IMAGE -> {
                val isVideo = spec.modality == ModelModality.VIDEO_AUDIO
                val resList = if (isVideo) VIDEO_RESOLUTIONS else IMAGE_RESOLUTIONS
                val currentRes = if (isVideo) vm.selectedVideoResolution else vm.selectedImageResolution
                SingleLineDropdownPill(
                    selectedLabel = currentRes.label,
                    options = resList.map { DropdownChoice(it, it.label) },
                    onSelect = { chosen ->
                        if (isVideo) vm.selectedVideoResolution = chosen
                        else vm.selectedImageResolution = chosen
                    },
                    modifier = Modifier.fillMaxWidth()
                )
                if (isVideo) {
                    Text(
                        text = L(
                            "总帧数: ${vm.numFrames.toInt()} (~${String.format(Locale.US, "%.1f", vm.numFrames / vm.fps)}s)",
                            "Frames: ${vm.numFrames.toInt()} (~${String.format(Locale.US, "%.1f", vm.numFrames / vm.fps)}s)"
                        ),
                        fontSize = 11.5.sp
                    )
                    Slider(value = vm.numFrames, onValueChange = { vm.numFrames = it }, valueRange = 49f..193f)
                }
                Text(
                    text = L("采样步数: ${vm.inferenceSteps.toInt()}", "Steps: ${vm.inferenceSteps.toInt()}"),
                    fontSize = 11.5.sp
                )
                Slider(
                    value = vm.inferenceSteps,
                    onValueChange = { vm.inferenceSteps = it },
                    valueRange = if (spec.id == "z_image_turbo") 4f..16f else 15f..50f
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(L("随机种子", "Random Seed"), fontSize = 11.5.sp)
                    Switch(checked = vm.randomizeSeed, onCheckedChange = { vm.randomizeSeed = it })
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(L("连抽张数", "Batch"), fontSize = 11.5.sp)
                    Row(horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                        listOf(1, 2, 4).forEach { cnt ->
                            FilterChip(
                                selected = vm.batchCount == cnt,
                                onClick = { vm.batchCount = cnt },
                                label = { Text("${cnt}×", fontSize = 11.sp, maxLines = 1) }
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun CenterWorkspaceSeamlessHeader(
    vm: StudioViewModel,
    palette: DesktopStudioPalette,
    showRightLogPanel: Boolean,
    onToggleLogPanel: () -> Unit
) {
    val activeCenterTab = if (vm.selectedTab == AppTab.CLOUD) AppTab.CREATE else vm.selectedTab
    val activeTitle = if (vm.activeModelSpec.modality == ModelModality.COMFY_UI) {
        vm.activeComfyProfileSpec.localizedTitle
    } else {
        vm.activeModelSpec.name
    }
    val telemetryTag = if (vm.isConnected && vm.vramTotalGB > 0) {
        " · ${vm.gpuName.split(" ").firstOrNull().orEmpty()} ${String.format(Locale.US, "%.1f/%.0fG", vm.vramUsedGB, vm.vramTotalGB)}"
    } else {
        ""
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(48.dp)
            .background(palette.workspaceCardFill)
            .padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(7.dp),
            modifier = Modifier.weight(1f)
        ) {
            Box(
                modifier = Modifier
                    .size(8.dp)
                    .clip(CircleShape)
                    .background(if (vm.isConnected) Color(0xFF10B981) else Color(0xFF9CA3AF))
            )
            Text(
                text = activeTitle + telemetryTag,
                fontSize = 13.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
        }

        // Compact Segmented Switcher (Create | Gallery | Settings)
        Surface(
            shape = RoundedCornerShape(10.dp),
            color = palette.sidebarBackground.copy(alpha = 0.72f),
            border = BorderStroke(0.8.dp, palette.cardBorder)
        ) {
            Row(
                modifier = Modifier.padding(3.dp),
                horizontalArrangement = Arrangement.spacedBy(3.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                val segments = listOf(
                    Triple(AppTab.CREATE, Icons.Default.AutoAwesome, L("创作台", "Create")),
                    Triple(AppTab.GALLERY, Icons.Default.VideoLibrary, L("作品库", "Gallery")),
                    Triple(AppTab.SETTINGS, Icons.Default.Settings, L("设置", "Settings"))
                )
                segments.forEach { (tab, icon, label) ->
                    val selected = activeCenterTab == tab
                    Surface(
                        shape = RoundedCornerShape(7.dp),
                        color = if (selected) palette.workspaceCardFill else Color.Transparent,
                        shadowElevation = if (selected) 1.dp else 0.dp,
                        modifier = Modifier.clickable { vm.selectedTab = tab }
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            Icon(
                                imageVector = icon,
                                contentDescription = null,
                                tint = if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(14.dp)
                            )
                            Text(
                                text = label,
                                fontSize = 12.sp,
                                fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                                color = if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                softWrap = false
                            )
                        }
                    }
                }
            }
        }

        // Right Log Panel toggle button with active streaming dot
        Surface(
            shape = RoundedCornerShape(9.dp),
            color = if (showRightLogPanel) MaterialTheme.colorScheme.primary.copy(alpha = 0.13f)
            else palette.sidebarBackground.copy(alpha = 0.65f),
            border = BorderStroke(
                0.9.dp,
                if (showRightLogPanel) MaterialTheme.colorScheme.primary.copy(alpha = 0.45f) else palette.cardBorder
            ),
            modifier = Modifier.clickable { onToggleLogPanel() }
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(5.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(7.dp)
                        .clip(CircleShape)
                        .background(
                            if (vm.isTaskStreaming) Color(0xFF10B981)
                            else if (showRightLogPanel) MaterialTheme.colorScheme.primary
                            else Color(0xFF9CA3AF)
                        )
                )
                Icon(
                    imageVector = Icons.Default.Terminal,
                    contentDescription = null,
                    tint = if (showRightLogPanel) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(14.dp)
                )
                Text(
                    text = L("日志", "Logs"),
                    fontSize = 12.sp,
                    fontWeight = if (showRightLogPanel) FontWeight.Bold else FontWeight.Medium,
                    color = if (showRightLogPanel) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    softWrap = false
                )
            }
        }
    }
}

@Composable
private fun CenterWorkspaceBody(
    vm: StudioViewModel,
    screenWidthDp: Int,
    modifier: Modifier = Modifier
) {
    val activeCenterTab = if (vm.selectedTab == AppTab.CLOUD) AppTab.CREATE else vm.selectedTab
    Box(modifier = modifier) {
        when (activeCenterTab) {
            AppTab.CREATE -> {
                val spec = vm.activeModelSpec
                val showTelemetry = vm.isConnected || vm.vramTotalGB > 0.0 || vm.ramTotalGB > 0.0 || vm.diskTotalGB > 0.0
                val showMediaStage = spec.modality != ModelModality.LLM_VLM && vm.currentMediaFile != null

                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(start = 18.dp, top = 16.dp, end = 18.dp, bottom = 52.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp)
                ) {
                    if (vm.manifestAnnouncements.isNotEmpty()) {
                        item {
                            ManifestAnnouncementsBanner(announcements = vm.manifestAnnouncements)
                        }
                    }

                    if (spec.modality != ModelModality.COMFY_UI) {
                        item {
                            ModelVramReadinessCard(vm = vm)
                        }
                    }

                    when (spec.modality) {
                        ModelModality.VIDEO_AUDIO, ModelModality.IMAGE -> {
                            item { VideoAndImageWorkspaceSection(vm = vm) }
                        }
                        ModelModality.LLM_VLM -> {
                            item { QwenLlmWorkspaceSection(vm = vm) }
                        }
                        ModelModality.COMFY_UI -> {
                            item { ComfyStudioWorkspaceSection(vm = vm) }
                        }
                    }

                    if (showTelemetry && showMediaStage && screenWidthDp >= 1020) {
                        item {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(12.dp),
                                verticalAlignment = Alignment.Top
                            ) {
                                Box(modifier = Modifier.weight(1f)) {
                                    MediaStageCard(vm = vm)
                                }
                                Box(modifier = Modifier.weight(1f)) {
                                    SmoothTelemetryChartCard(vm = vm)
                                }
                            }
                        }
                    } else {
                        if (showMediaStage) {
                            item { MediaStageCard(vm = vm) }
                        }
                        if (showTelemetry) {
                            item { SmoothTelemetryChartCard(vm = vm) }
                        }
                    }

                    item {
                        WorkspaceStatusFooterCard(vm = vm)
                    }

                    item {
                        Spacer(Modifier.height(12.dp))
                    }
                }
            }
            AppTab.GALLERY -> GalleryTabScreen(vm = vm)
            AppTab.SETTINGS -> ConsoleAndSettingsTabScreen(vm = vm, includeConsoleCard = false)
            AppTab.CLOUD -> Unit
        }
    }
}

@Composable
private fun RightLogPanelSeamlessHeader(
    vm: StudioViewModel,
    palette: DesktopStudioPalette,
    onCollapse: () -> Unit
) {
    val context = LocalContext.current
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(48.dp)
            .background(palette.logHeaderBackground)
            .padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        Icon(
            imageVector = Icons.Default.Terminal,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.primary,
            modifier = Modifier.size(15.dp)
        )
        Text(
            text = L("运行日志", "Run Logs"),
            fontSize = 12.5.sp,
            fontWeight = FontWeight.Bold,
            maxLines = 1,
            softWrap = false
        )

        Surface(
            shape = CircleShape,
            color = if (vm.isTaskStreaming) Color(0xFF10B981).copy(alpha = 0.14f)
            else palette.sidebarCardFill.copy(alpha = 0.85f)
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(5.5.dp)
                        .clip(CircleShape)
                        .background(if (vm.isTaskStreaming) Color(0xFF10B981) else Color(0xFF9CA3AF))
                )
                Text(
                    text = if (vm.isTaskStreaming) L("实时", "Live") else "${vm.liveConsoleLines.size}",
                    fontSize = 10.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.SemiBold,
                    color = if (vm.isTaskStreaming) Color(0xFF059669) else MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    softWrap = false
                )
            }
        }

        Spacer(Modifier.weight(1f))

        IconButton(
            onClick = {
                vm.copyToClipboard(
                    context,
                    "EasyColab Logs",
                    vm.liveConsoleLines.joinToString("\n") { stripEmoji(localizeServerText(it)) },
                    L("已复制全部运行日志", "Copied all run logs")
                )
            },
            modifier = Modifier.size(28.dp)
        ) {
            Icon(
                imageVector = Icons.Default.ContentCopy,
                contentDescription = L("复制日志", "Copy Logs"),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(14.dp)
            )
        }

        IconButton(
            onClick = { vm.clearConsoleLogs() },
            modifier = Modifier.size(28.dp)
        ) {
            Icon(
                imageVector = Icons.Default.DeleteSweep,
                contentDescription = L("清空日志", "Clear Logs"),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(15.dp)
            )
        }

        IconButton(
            onClick = onCollapse,
            modifier = Modifier.size(28.dp)
        ) {
            Icon(
                imageVector = Icons.AutoMirrored.Filled.KeyboardArrowRight,
                contentDescription = L("收起日志面板", "Collapse Log Panel"),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(17.dp)
            )
        }
    }
}

@Composable
private fun RightLogPanelBody(
    vm: StudioViewModel,
    palette: DesktopStudioPalette,
    modifier: Modifier = Modifier
) {
    val listState = rememberLazyListState()
    LaunchedEffect(vm.liveConsoleLines.size) {
        if (vm.liveConsoleLines.isNotEmpty()) {
            listState.animateScrollToItem(vm.liveConsoleLines.lastIndex)
        }
    }

    Column(
        modifier = modifier.padding(11.dp),
        verticalArrangement = Arrangement.spacedBy(9.dp)
    ) {
        Surface(
            shape = RoundedCornerShape(9.dp),
            color = palette.sidebarCardFill,
            border = BorderStroke(0.8.dp, palette.cardBorder),
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(
                modifier = Modifier.padding(9.dp),
                verticalArrangement = Arrangement.spacedBy(5.dp)
            ) {
                Text(
                    text = localizeServerText(vm.statusMessage),
                    fontSize = 11.5.sp,
                    lineHeight = 15.sp,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis
                )
                if (vm.isDownloadingWeights || vm.isLoadingModel) {
                    LinearProgressIndicator(
                        progress = { vm.modelTaskProgress.coerceIn(0.03f, 1f) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(4.dp)
                            .clip(CircleShape)
                    )
                } else if (vm.isGenerating && vm.progressValue > 0f) {
                    LinearProgressIndicator(
                        progress = { vm.progressValue.coerceIn(0.02f, 1f) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(4.dp)
                            .clip(CircleShape)
                    )
                }
            }
        }

        Surface(
            shape = RoundedCornerShape(10.dp),
            color = palette.logTerminalFill,
            border = BorderStroke(0.8.dp, Color.White.copy(alpha = 0.08f)),
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
        ) {
            SelectionContainer {
                LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(11.dp),
                    verticalArrangement = Arrangement.spacedBy(5.dp)
                ) {
                    itemsIndexed(vm.liveConsoleLines.toList()) { _, rawLine ->
                        val rendered = stripEmoji(localizeServerText(rawLine))
                        Text(
                            text = rendered,
                            fontSize = 11.sp,
                            lineHeight = 15.sp,
                            fontFamily = FontFamily.Monospace,
                            color = consoleLineColor(rendered)
                        )
                    }
                }
            }
        }
    }
}

private fun consoleLineColor(line: String): Color {
    val low = line.lowercase(Locale.US)
    return when {
        "error" in low || "failed" in low || "失败" in line || "异常" in line || "报错" in line -> Color(0xFFF87171)
        "warn" in low || "警告" in line || "重试" in line || "降级" in line || "过期" in line -> Color(0xFFFBBF24)
        "ready" in low || "success" in low || "已就绪" in line || "完成" in line || "成功" in line || "在线" in line -> Color(0xFF34D399)
        line.startsWith("===") || line.startsWith("[") -> Color(0xFF38BDF8)
        else -> Color(0xFFE2E8F0)
    }
}
