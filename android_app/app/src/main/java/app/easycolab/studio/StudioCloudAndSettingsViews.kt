package app.easycolab.studio

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.HelpOutline
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AddPhotoAlternate
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.Cached
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.CleaningServices
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Cloud
import androidx.compose.material.icons.filled.CloudDownload
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.CloudSync
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DeleteSweep
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Key
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.OpenInBrowser
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.PowerSettingsNew
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Share
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material.icons.filled.UploadFile
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material.icons.filled.Web
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.util.Locale

@Composable
internal fun QwenLlmWorkspaceSection(vm: StudioViewModel) {
    val context = LocalContext.current
    val spec = vm.activeModelSpec
    val pickVisionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
        vm.pickKeyframeFromUri(context, uri, isFirstFrame = true)
    }

    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                spec.modes.forEach { m ->
                    FilterChip(
                        selected = vm.taskModeId == m.id,
                        onClick = { vm.taskModeId = m.id },
                        label = { Text(m.title, maxLines = 1, softWrap = false) }
                    )
                }
            }

            // Dynamic 4K - 256K Context Slider
            Surface(
                shape = RoundedCornerShape(12.dp),
                color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.padding(11.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = L("上下文窗口: ${vm.contextLengthK}K Tokens", "Context Window: ${vm.contextLengthK}K Tokens"),
                            fontSize = 12.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1
                        )
                        TextButton(
                            onClick = { vm.syncContextLengthNow() },
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
                        ) {
                            Text(L("同步至云端", "Sync"), fontSize = 11.sp, maxLines = 1)
                        }
                    }
                    Slider(
                        value = vm.contextLengthK.toFloat(),
                        onValueChange = { vm.updateContextLengthK(it.toInt()) },
                        valueRange = 4f..256f
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Default.Psychology, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(5.dp))
                            Text(L("深度思维链 (<think>)", "Thinking Mode"), fontSize = 12.sp, maxLines = 1)
                        }
                        Switch(checked = vm.enableThinking, onCheckedChange = { vm.updateEnableThinking(it) })
                    }
                }
            }

            if (vm.taskModeId == "api") {
                ApiGatewayPanel(vm = vm)
            } else {
                if (vm.taskModeId == "vlm") {
                    KeyframeSlotBox(
                        title = L("点击从手机相册选择待分析照片", "Tap to pick photo for Vision / Prompt Reverse"),
                        bitmap = vm.firstFrameBitmap,
                        onPick = {
                            pickVisionLauncher.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                        },
                        onClear = { vm.firstFrameBitmap = null },
                        modifier = Modifier.fillMaxWidth()
                    )
                }

                // Chat conversation history
                if (vm.chatHistory.isNotEmpty()) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f))
                            .padding(10.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = L("多轮对话 (${vm.chatHistory.size})", "Messages (${vm.chatHistory.size})"),
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            TextButton(
                                onClick = { vm.chatHistory.clear() },
                                contentPadding = PaddingValues(horizontal = 6.dp, vertical = 2.dp)
                            ) {
                                Icon(Icons.Default.DeleteSweep, contentDescription = null, modifier = Modifier.size(14.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("清空", "Clear"), fontSize = 11.sp)
                            }
                        }

                        vm.chatHistory.forEach { turn ->
                            ChatBubbleRow(turn = turn)
                        }
                    }
                }

                // Quick prompt presets
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    vm.allPromptTemplates.filter { it.category == ModelModality.LLM_VLM }.forEach { tpl ->
                        Surface(
                            shape = CircleShape,
                            color = MaterialTheme.colorScheme.secondaryContainer.copy(alpha = 0.65f),
                            modifier = Modifier.clickable { vm.visualPrompt = tpl.visual }
                        ) {
                            Text(
                                text = "✦ ${tpl.name}",
                                fontSize = 11.sp,
                                maxLines = 1,
                                softWrap = false,
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp)
                            )
                        }
                    }
                }

                OutlinedTextField(
                    value = vm.visualPrompt,
                    onValueChange = { vm.visualPrompt = it },
                    label = { Text(L("输入问题、代码需求或分镜构思...", "Ask anything, code, or reverse-prompt..."), maxLines = 1) },
                    minLines = 2,
                    maxLines = 5,
                    modifier = Modifier.fillMaxWidth()
                )

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    if (vm.isGenerating) {
                        Button(
                            onClick = { vm.cancelCurrentGeneration() },
                            colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Icon(Icons.Default.Stop, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(L("停止生成 (${formatDuration(vm.currentJobElapsed, true)})", "Stop"))
                        }
                    } else {
                        Button(
                            onClick = { vm.startGeneration() },
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(46.dp)
                        ) {
                            Icon(Icons.AutoMirrored.Filled.Send, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(L("发送给云端 Qwen3.8", "Send to Cloud Qwen3.8"), fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ChatBubbleRow(turn: ChatTurnItem) {
    val isUser = turn.role == "user"
    var showThought by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = if (isUser) Alignment.End else Alignment.Start
    ) {
        Surface(
            shape = RoundedCornerShape(12.dp),
            color = if (isUser) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surface
        ) {
            Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (turn.thinking.isNotBlank()) {
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant,
                        modifier = Modifier.clickable { showThought = !showThought }
                    ) {
                        Column(modifier = Modifier.padding(8.dp)) {
                            Text(
                                text = if (showThought) L("▼ 收起思考过程", "▼ Hide Reasoning")
                                else L("▶ 查看思考过程 (${turn.thinking.length} 字)", "▶ View Reasoning (${turn.thinking.length} chars)"),
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = MaterialTheme.colorScheme.primary
                            )
                            if (showThought) {
                                Spacer(Modifier.height(4.dp))
                                Text(
                                    text = turn.thinking,
                                    fontSize = 11.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                        }
                    }
                }
                Text(
                    text = turn.content.ifEmpty { L("正在思考与生成...", "Thinking...") },
                    fontSize = 13.sp,
                    color = if (isUser) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface
                )
            }
        }
    }
}

@Composable
private fun ApiGatewayPanel(vm: StudioViewModel) {
    val context = LocalContext.current
    val base = vm.normalizedBaseURL.ifEmpty { "https://xxxx.gradio.live" }
    val displayBase = if (vm.maskServerURL) vm.maskedURLDisplay(base) else base
    val openAiEndpoint = "$base/v1"
    val anthropicEndpoint = base

    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(
            text = L(
                "已内置兼容 OpenAI SDK (/v1/chat/completions) 与 Anthropic Claude Code (/v1/messages) 双协议网关：",
                "Built-in dual-protocol gateway compatible with OpenAI (/v1) & Anthropic Claude Code (/v1/messages):"
            ),
            fontSize = 12.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(L("启用 API Key 鉴权保护", "Enable Bearer API Key Auth"), fontSize = 12.sp)
            Switch(checked = vm.apiKeyEnabled, onCheckedChange = { vm.updateApiKeyEnabled(it) })
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            OutlinedTextField(
                value = if (vm.maskServerURL) "sk-colab-••••••••••••" else vm.apiAccessKey,
                onValueChange = { if (!vm.maskServerURL) vm.updateApiAccessKey(it) },
                readOnly = vm.maskServerURL,
                label = { Text("API Key", maxLines = 1) },
                singleLine = true,
                modifier = Modifier.weight(1f)
            )
            IconButton(onClick = {
                vm.copyToClipboard(context, "API Key", vm.apiAccessKey, L("已复制 API Key", "API Key copied"))
            }) {
                Icon(Icons.Default.ContentCopy, contentDescription = "Copy")
            }
            IconButton(onClick = { vm.regenerateApiKey() }) {
                Icon(Icons.Default.Refresh, contentDescription = "Regenerate")
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            FilledTonalButton(
                onClick = {
                    vm.copyToClipboard(context, "OpenAI Base URL", openAiEndpoint, L("已复制 OpenAI Base URL", "Copied OpenAI /v1 URL"))
                },
                modifier = Modifier.weight(1f)
            ) {
                Text("Copy /v1", maxLines = 1, softWrap = false)
            }
            FilledTonalButton(
                onClick = {
                    val cmd = "export ANTHROPIC_BASE_URL=\"$anthropicEndpoint\"\nexport ANTHROPIC_API_KEY=\"${vm.apiAccessKey}\"\nclaude --model ${vm.selectedModelId}"
                    vm.copyToClipboard(context, "Claude Code Env", cmd, L("已复制 Claude Code 启动命令", "Copied Claude Code CLI setup"))
                },
                modifier = Modifier.weight(1f)
            ) {
                Text("Claude Code", maxLines = 1, softWrap = false)
            }
        }

        Text(
            text = "OpenAI Base: $displayBase/v1  ·  Requests: ${vm.apiRequestCount}",
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis
        )
    }
}

// ============================================================================
// COMFYUI CLOUD STUDIO WORKSPACE
// ============================================================================

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun ComfyStudioWorkspaceSection(vm: StudioViewModel) {
    val context = LocalContext.current
    var pendingProfileSwitch by remember { mutableStateOf<ComfyProfileItem?>(null) }
    val activeProfileSpec = vm.activeComfyProfileSpec

    pendingProfileSwitch?.let { targetProf ->
        AlertDialog(
            onDismissRequest = { pendingProfileSwitch = null },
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
                        pendingProfileSwitch = null
                        vm.switchComfyWorkspaceProfile(targetProf.id)
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
                ) {
                    Text(L("停止并切换", "Stop & Switch"))
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingProfileSwitch = null }) {
                    Text(L("取消", "Cancel"))
                }
            }
        )
    }

    val isAssetsMode = vm.taskModeId == "comfy_assets"
    val comfyModes = vm.activeModelSpec.modes

    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (comfyModes.isNotEmpty()) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                comfyModes.forEach { m ->
                    val selected = vm.taskModeId == m.id
                    FilterChip(
                        selected = selected,
                        onClick = { vm.taskModeId = m.id },
                        label = { Text(m.title, fontSize = 12.sp, maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis) },
                        modifier = Modifier.weight(1f)
                    )
                }
            }
        }

        if (!isAssetsMode) {
        // 1. ComfyUI Control, Profile Switcher & Canvas Card
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
        ) {
            Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = L("云端 ComfyUI 多工作区面板", "Cloud ComfyUI Multi-Workspace Studio"),
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        Text(
                            text = localizeServerText(vm.comfyStatusMessage),
                            fontSize = 11.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    Surface(
                        shape = CircleShape,
                        color = when {
                            vm.isWorkspaceSwitching || vm.isStoppingComfyUI -> Color(0xFFF59E0B).copy(alpha = 0.16f)
                            vm.comfyRunning -> Color(0xFF10B981).copy(alpha = 0.16f)
                            vm.comfyStarting -> Color(0xFFF59E0B).copy(alpha = 0.16f)
                            else -> MaterialTheme.colorScheme.surfaceVariant
                        }
                    ) {
                        Text(
                            text = when {
                                vm.isWorkspaceSwitching -> L("切换中", "Switching")
                                vm.isStoppingComfyUI -> L("停止中", "Stopping")
                                vm.comfyRunning && vm.comfyQueueRunning > 0 ->
                                    L("渲染中 (${vm.comfyQueueRunning})", "Running (${vm.comfyQueueRunning})")
                                vm.comfyRunning -> L("画布就绪", "Ready")
                                vm.comfyStarting -> L("启动中", "Starting")
                                else -> L("未启动", "Stopped")
                            },
                            fontSize = 11.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = when {
                                vm.isWorkspaceSwitching || vm.isStoppingComfyUI -> Color(0xFFD97706)
                                vm.comfyRunning -> Color(0xFF059669)
                                vm.comfyStarting -> Color(0xFFD97706)
                                else -> MaterialTheme.colorScheme.onSurfaceVariant
                            },
                            maxLines = 1,
                            modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp)
                        )
                    }
                }

                // Workspace Profile Switcher (dynamic from client_manifest + built-in)
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        text = L("独立工作区切换", "Workspace Profile"),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    FlowRow(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        val effectiveSwitchingTarget = vm.switchingTargetProfile ?: vm.remoteTargetProfile.takeIf { it.isNotBlank() }
                        vm.availableComfyProfiles.forEach { prof ->
                            val selected = normalizeComfyProfileId(vm.comfyWorkspaceProfile) == prof.id
                            val isSwitchingToThis = vm.isWorkspaceSwitching && effectiveSwitchingTarget == prof.id
                            FilterChip(
                                selected = selected || isSwitchingToThis,
                                enabled = !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI,
                                onClick = {
                                    if (!selected) {
                                        if (vm.comfyRunning || vm.comfyStarting) {
                                            pendingProfileSwitch = prof
                                        } else {
                                            vm.switchComfyWorkspaceProfile(prof.id)
                                        }
                                    }
                                },
                                label = {
                                    Text(
                                        if (isSwitchingToThis) L("${prof.localizedTitle} (切换中)", "${prof.localizedTitle} (...)")
                                        else prof.localizedTitle,
                                        maxLines = 1,
                                        softWrap = false
                                    )
                                }
                            )
                        }
                    }
                }

                // Boot & Prewarm Toggles
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = if (vm.isSimpAIProfileSelected) {
                                    L("开机自动启动 SimpAI 工作台", "Auto-start SimpAI Studio on wake")
                                } else {
                                    L("开机自动启动 ComfyUI", "Auto-start ComfyUI on wake")
                                },
                                fontSize = 12.sp,
                                modifier = Modifier.weight(1f)
                            )
                            Switch(
                                checked = vm.autoStartComfyOnWake,
                                onCheckedChange = { vm.updateAutoStartComfyOnWake(it) }
                            )
                        }
                        if (activeProfileSpec.supportsPrewarm) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Text(
                                    text = L("启动时预热底模", "Prewarm primary model on start"),
                                    fontSize = 12.sp,
                                    modifier = Modifier.weight(1f)
                                )
                                Switch(
                                    checked = vm.prewarmComfyModelsOnStart,
                                    onCheckedChange = { vm.updatePrewarmComfyModelsOnStart(it) }
                                )
                            }
                        }
                        if (normalizeComfyProfileId(vm.comfyWorkspaceProfile) == "allinone") {
                            HorizontalDivider(modifier = Modifier.padding(vertical = 2.dp))
                            Text(
                                text = L("预热模型", "Prewarm Models"),
                                fontSize = 11.5.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            val groupSpecs = listOf(
                                "qwen21" to "Qwen 2.1",
                                "sdxl" to "SDXL",
                                "h3_image" to L("H3 图像", "H3 Image"),
                                "h3_video" to L("H3 视频", "H3 Video")
                            )
                            FlowRow(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp)
                            ) {
                                groupSpecs.forEach { (groupId, label) ->
                                    val selected = groupId in vm.allInOnePrewarmGroups
                                    FilterChip(
                                        selected = selected,
                                        onClick = { vm.toggleAllInOnePrewarmGroup(groupId) },
                                        label = { Text(label, fontSize = 11.5.sp, maxLines = 1, softWrap = false) }
                                    )
                                }
                            }
                            Text(
                                text = L("首次默认画布：", "Default Canvas: ") +
                                    resolveAllInOneDefaultCanvasHint(vm.allInOnePrewarmGroups, LanguageManager.isEN),
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            if ((vm.comfyRunning || vm.comfyStarting) && !vm.isWorkspaceSwitching) {
                                FlowRow(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    verticalArrangement = Arrangement.spacedBy(6.dp)
                                ) {
                                    Button(
                                        onClick = { vm.triggerComfyPrewarmNow() },
                                        enabled = vm.isConnected && !vm.isTriggeringComfyPrewarm && vm.comfyPrewarmState != "warming" && !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI,
                                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                    ) {
                                        if (vm.isTriggeringComfyPrewarm) {
                                            CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                                        } else {
                                            Icon(Icons.Default.Bolt, contentDescription = null, modifier = Modifier.size(15.dp))
                                        }
                                        Spacer(Modifier.width(4.dp))
                                        Text(L("立即预热所选", "Prewarm Selected"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                                    }
                                    OutlinedButton(
                                        onClick = { vm.freeRemoteComfyUIVRAM() },
                                        enabled = vm.isConnected && vm.comfyRunning && !vm.isFreeingComfyVRAM && !vm.isWorkspaceSwitching && !vm.isStoppingComfyUI,
                                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                    ) {
                                        if (vm.isFreeingComfyVRAM) {
                                            CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                                        } else {
                                            Icon(Icons.Default.CleaningServices, contentDescription = null, modifier = Modifier.size(15.dp))
                                        }
                                        Spacer(Modifier.width(4.dp))
                                        Text(L("释放显存", "Free VRAM"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                                    }
                                }
                            }
                        }
                        if (vm.comfyPrewarmMessage.isNotEmpty()) {
                            Text(
                                text = localizeServerText(vm.comfyPrewarmMessage),
                                fontSize = 11.sp,
                                color = when (vm.comfyPrewarmState) {
                                    "done" -> Color(0xFF059669)
                                    "warming", "error" -> Color(0xFFD97706)
                                    else -> MaterialTheme.colorScheme.onSurfaceVariant
                                }
                            )
                        }
                    }
                }

                if (vm.isWorkspaceSwitching || vm.isStoppingComfyUI) {
                    LinearProgressIndicator(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(6.dp)
                            .clip(CircleShape)
                    )
                } else if (vm.comfyStarting || vm.comfyDownloadingWeight || vm.comfyIsBuildingCache) {
                    LinearProgressIndicator(
                        progress = {
                            if (vm.comfyIsBuildingCache) 0.5f else vm.comfyProgress.coerceIn(0.03f, 1f)
                        },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(6.dp)
                            .clip(CircleShape)
                    )
                }

                // Primary Canvas & Web Panel Actions
                val actionsLocked = vm.isWorkspaceSwitching || vm.isStoppingComfyUI
                if (vm.isWorkspaceSwitching) {
                    val targetId = vm.switchingTargetProfile ?: vm.remoteTargetProfile
                    val targetTitle = vm.availableComfyProfiles.firstOrNull { it.id == targetId }?.localizedTitle
                        ?: targetId.ifBlank { L("目标工作区", "target workspace") }
                    Button(
                        onClick = {},
                        enabled = false,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(46.dp),
                        shape = RoundedCornerShape(12.dp)
                    ) {
                        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                        Spacer(Modifier.width(8.dp))
                        Text(
                            L("正在停止旧服务并切换至 $targetTitle...", "Stopping current service & switching to $targetTitle..."),
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                } else if (vm.comfyRunning && vm.comfyPublicURL.isBlank()) {
                    // Tunnel Reconnecting / Rebuild CTA (parity with macOS)
                    Button(
                        onClick = { vm.startRemoteComfyUI(forceRestart = true) },
                        enabled = vm.isConnected && !vm.comfyStarting && !actionsLocked,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(46.dp),
                        shape = RoundedCornerShape(12.dp)
                    ) {
                        Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(
                            if (vm.isSimpAIProfileSelected) {
                                L("隧道重连中 · 点击重建 SimpAI 访问通道", "Tunnel Reconnecting · Rebuild SimpAI Links")
                            } else {
                                L("隧道重连中 · 点击重建公网画布链接", "Tunnel Reconnecting · Rebuild Canvas URL")
                            },
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    OutlinedButton(
                        onClick = { vm.stopRemoteComfyUI() },
                        enabled = vm.isConnected && !actionsLocked,
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(Icons.Default.Stop, contentDescription = null, modifier = Modifier.size(15.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(
                            if (vm.isSimpAIProfileSelected) L("停止工作台", "Stop Studio") else L("停止 ComfyUI", "Stop ComfyUI"),
                            fontSize = 12.sp,
                            maxLines = 1
                        )
                    }
                } else if (vm.comfyRunning) {
                    if (vm.isSimpAIProfileSelected) {
                        Button(
                            onClick = { vm.openEmbeddedSimpAIMain() },
                            enabled = vm.comfyPublicURL.isNotBlank() && !actionsLocked,
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(46.dp),
                            shape = RoundedCornerShape(12.dp)
                        ) {
                            Icon(Icons.Default.AutoAwesome, contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(L("打开 SimpAI 主界面 (内置免密)", "Open SimpAI Studio (In-App Auth)"), fontWeight = FontWeight.Bold, maxLines = 1)
                        }

                        FlowRow(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp)
                        ) {
                            FilledTonalButton(
                                onClick = { vm.openEmbeddedSimpAICanvas() },
                                enabled = vm.comfyPublicURL.isNotBlank() && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("无限画布 (内置免密)", "Infinite Canvas"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            FilledTonalButton(
                                onClick = { vm.openEmbeddedSimpAIComfy() },
                                enabled = vm.simpaiComfyURL.isNotBlank() && vm.simpaiComfyReady && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(
                                    if (vm.simpaiComfyURL.isNotBlank() && !vm.simpaiComfyReady) {
                                        L("内置 ComfyUI (未就绪)", "Embedded ComfyUI (Not Ready)")
                                    } else {
                                        L("内置 ComfyUI (内置免密)", "Embedded ComfyUI")
                                    },
                                    fontSize = 12.sp,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                            OutlinedButton(
                                onClick = { vm.toggleForgeNeo() },
                                enabled = vm.isConnected && !vm.isTogglingForgeNeo && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                if (vm.forgeNeoStarting || vm.isTogglingForgeNeo) {
                                    CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                                } else {
                                    Icon(
                                        if (vm.forgeNeoRunning) Icons.Default.Stop else Icons.Default.Bolt,
                                        contentDescription = null,
                                        modifier = Modifier.size(15.dp)
                                    )
                                }
                                Spacer(Modifier.width(4.dp))
                                Text(
                                    when {
                                        vm.forgeNeoStarting -> L("Forge 启动中...", "Starting Forge...")
                                        vm.forgeNeoRunning -> L("停止 Forge Neo", "Stop Forge Neo")
                                        else -> L("启动 Forge Neo", "Start Forge Neo")
                                    },
                                    fontSize = 12.sp,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                            if (vm.forgeNeoRunning && vm.forgeNeoURL.isNotBlank()) {
                                FilledTonalButton(
                                    onClick = { vm.openEmbeddedForgeNeo() },
                                    enabled = !actionsLocked,
                                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                ) {
                                    Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(15.dp))
                                    Spacer(Modifier.width(4.dp))
                                    Text(L("打开 Forge Neo", "Open Forge Neo"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                                }
                            }
                            FilledTonalButton(
                                onClick = { vm.openComfyCanvas(context) },
                                enabled = vm.comfyPublicURL.isNotBlank() && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.OpenInBrowser, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("主界面 (外部)", "Main (Ext)"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            FilledTonalButton(
                                onClick = { vm.openExternalSimpAICanvas(context) },
                                enabled = vm.comfyPublicURL.isNotBlank() && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.OpenInBrowser, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("无限画布 (外部)", "Canvas (Ext)"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            if (vm.simpaiComfyURL.isNotBlank() && vm.simpaiComfyReady) {
                                FilledTonalButton(
                                    onClick = { vm.openExternalSimpAIComfy(context) },
                                    enabled = !actionsLocked,
                                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                ) {
                                    Icon(Icons.Default.OpenInBrowser, contentDescription = null, modifier = Modifier.size(15.dp))
                                    Spacer(Modifier.width(4.dp))
                                    Text(L("内置 Comfy (外部)", "Comfy (Ext)"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                                }
                            }
                            if (vm.forgeNeoRunning && vm.forgeNeoURL.isNotBlank()) {
                                FilledTonalButton(
                                    onClick = { vm.openExternalForgeNeo(context) },
                                    enabled = !actionsLocked,
                                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                ) {
                                    Icon(Icons.Default.OpenInBrowser, contentDescription = null, modifier = Modifier.size(15.dp))
                                    Spacer(Modifier.width(4.dp))
                                    Text(L("Forge (外部)", "Forge (Ext)"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                                }
                            }
                            OutlinedButton(
                                onClick = { vm.startRemoteComfyUI(forceRestart = true) },
                                enabled = vm.isConnected && !vm.comfyStarting && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("重启生效", "Restart"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            OutlinedButton(
                                onClick = { vm.stopRemoteComfyUI() },
                                enabled = vm.isConnected && !actionsLocked,
                                colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Stop, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("停止工作台", "Stop"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                        }

                        if (vm.forgeNeoRunning || vm.forgeNeoStarting || vm.forgeNeoStatus.isNotBlank()) {
                            Text(
                                text = if (vm.forgeNeoStatus.isNotBlank()) {
                                    localizeServerText(vm.forgeNeoStatus)
                                } else if (vm.forgeNeoRunning) {
                                    L("Forge Neo 已在线（共享 SDXL 与 LoRA 模型）", "Forge Neo online (sharing SDXL & LoRA models)")
                                } else {
                                    L("正在启动 Forge Neo...", "Starting Forge Neo...")
                                },
                                fontSize = 11.sp,
                                color = if (vm.forgeNeoRunning) Color(0xFF059669) else MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                    } else {
                        Button(
                            onClick = { vm.openEmbeddedComfyCanvas() },
                            enabled = vm.comfyPublicURL.isNotBlank() && !actionsLocked,
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(46.dp),
                            shape = RoundedCornerShape(12.dp)
                        ) {
                            Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(L("打开画布 (内置免密)", "Open Canvas (In-App Auth)"), fontWeight = FontWeight.Bold, maxLines = 1)
                        }

                        FlowRow(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp)
                        ) {
                            FilledTonalButton(
                                onClick = { vm.openComfyCanvas(context) },
                                enabled = vm.comfyPublicURL.isNotBlank() && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.OpenInBrowser, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("外部浏览器", "External Browser"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            FilledTonalButton(
                                onClick = { vm.openEmbeddedFullWebPanel() },
                                enabled = vm.normalizedBaseURL.isNotBlank() && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("云端完整面板 (WebView)", "Cloud Full UI (WebView)"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            OutlinedButton(
                                onClick = { vm.startRemoteComfyUI(forceRestart = true) },
                                enabled = vm.isConnected && !vm.comfyStarting && !actionsLocked,
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("重启生效", "Restart"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                            OutlinedButton(
                                onClick = { vm.stopRemoteComfyUI() },
                                enabled = vm.isConnected && !actionsLocked,
                                colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) {
                                Icon(Icons.Default.Stop, contentDescription = null, modifier = Modifier.size(15.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("停止 ComfyUI", "Stop ComfyUI"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                            }
                        }
                    }
                } else {
                    Button(
                        onClick = { vm.startRemoteComfyUI(forceRestart = false) },
                        enabled = vm.isConnected && !vm.comfyStarting && !actionsLocked,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(46.dp),
                        shape = RoundedCornerShape(12.dp)
                    ) {
                        Icon(Icons.Default.PlayArrow, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(
                            if (vm.isSimpAIProfileSelected) {
                                L("一键部署并启动 SimpAI 工作台", "Deploy & Start SimpAI Studio")
                            } else {
                                L("一键部署并启动云端 ComfyUI", "Start Cloud ComfyUI")
                            },
                            fontWeight = FontWeight.Bold,
                            maxLines = 1
                        )
                    }
                    if (!vm.isConnected) {
                        Text(
                            text = if (vm.isWakingColab) {
                                L(
                                    "正在唤醒/接入云端显卡，左上角变为「在线」后即可部署",
                                    "Waking/attaching cloud GPU — deploy enables once status turns Online"
                                )
                            } else {
                                L(
                                    "当前离线：请先在「Colab 算力实例」唤醒或接入显卡后再部署",
                                    "Offline: wake or attach a cloud GPU first to enable deploy"
                                )
                            },
                            fontSize = 11.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    if (vm.normalizedBaseURL.isNotBlank()) {
                        FilledTonalButton(
                            onClick = { vm.openEmbeddedFullWebPanel() },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(L("云端完整面板 (WebView)", "Cloud Full Panel (WebView)"), maxLines = 1)
                        }
                    }
                }

                // VRAM, Drive Sync & Runtime Cache Controls
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    OutlinedButton(
                        onClick = { vm.freeRemoteComfyUIVRAM() },
                        enabled = vm.isConnected && vm.comfyRunning && !vm.isFreeingComfyVRAM && !actionsLocked,
                        contentPadding = PaddingValues(horizontal = 11.dp, vertical = 6.dp)
                    ) {
                        Icon(Icons.Default.CleaningServices, contentDescription = null, modifier = Modifier.size(15.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(L("释放显存", "Free VRAM"), fontSize = 12.sp, maxLines = 1, softWrap = false)
                    }
                    OutlinedButton(
                        onClick = {
                            if (vm.isSimpAIProfileSelected) {
                                vm.syncSimpAIStateNow()
                            } else {
                                vm.syncRemoteComfyUIToDrive()
                            }
                        },
                        enabled = vm.isConnected && !vm.comfySyncingDrive && !vm.isSyncingSimpAIState && !actionsLocked,
                        contentPadding = PaddingValues(horizontal = 11.dp, vertical = 6.dp)
                    ) {
                        if (vm.isSyncingSimpAIState || vm.comfySyncingDrive) {
                            CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                        } else {
                            Icon(Icons.Default.CloudSync, contentDescription = null, modifier = Modifier.size(15.dp))
                        }
                        Spacer(Modifier.width(4.dp))
                        Text(
                            if (vm.comfySyncingDrive || vm.isSyncingSimpAIState) L("同步中...", "Syncing...")
                            else if (vm.isSimpAIProfileSelected) L("同步云盘状态", "Sync State")
                            else L("同步云盘", "Sync Drive"),
                            fontSize = 12.sp,
                            maxLines = 1,
                            softWrap = false
                        )
                    }
                    OutlinedButton(
                        onClick = { vm.buildComfyRuntimeCache(force = false) },
                        enabled = vm.isConnected && !vm.comfyIsBuildingCache && !actionsLocked,
                        contentPadding = PaddingValues(horizontal = 11.dp, vertical = 6.dp)
                    ) {
                        if (vm.comfyIsBuildingCache) {
                            CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                        } else {
                            Icon(Icons.Default.Cached, contentDescription = null, modifier = Modifier.size(15.dp))
                        }
                        Spacer(Modifier.width(4.dp))
                        Text(
                            if (vm.comfyIsBuildingCache) L("构建缓存中...", "Building...") else L("构建极速缓存", "Build Cache"),
                            fontSize = 12.sp,
                            maxLines = 1,
                            softWrap = false
                        )
                    }
                }

                if (vm.comfyCacheBuildMessage.isNotEmpty()) {
                    Text(
                        text = vm.comfyCacheBuildMessage,
                        fontSize = 11.sp,
                        color = MaterialTheme.colorScheme.primary
                    )
                }

                if (vm.isConnected) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = L("账号: easycolab", "User: easycolab"),
                            fontSize = 11.sp,
                            fontFamily = FontFamily.Monospace,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        TextButton(
                            onClick = {
                                vm.copyToClipboard(
                                    context,
                                    "EasyColab Admin Password",
                                    vm.adminPassword,
                                    L("已复制管理密码", "Management password copied")
                                )
                            },
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
                        ) {
                            Icon(Icons.Default.Key, contentDescription = null, modifier = Modifier.size(13.dp))
                            Spacer(Modifier.width(4.dp))
                            Text(L("复制密码", "Copy Password"), fontSize = 11.sp, maxLines = 1)
                        }
                        if (vm.comfyPublicURL.isNotBlank()) {
                            TextButton(
                                onClick = {
                                    vm.copyToClipboard(
                                        context,
                                        "ComfyUI URL",
                                        vm.comfyPublicURL,
                                        L("已复制画布链接", "Canvas URL copied")
                                    )
                                },
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
                            ) {
                                Icon(Icons.Default.ContentCopy, contentDescription = null, modifier = Modifier.size(13.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(L("复制画布链接", "Copy URL"), fontSize = 11.sp, maxLines = 1)
                            }
                        }
                    }
                }
            }
        }

        ComfyQuickFoldersCard(vm = vm, defaultExpandRecentOutputs = false)
        } else {
        // Custom Cloud Weight Downloader Card
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
        ) {
            Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    text = L("8 线程极速下载权重至 ComfyUI 云盘目录", "8-Thread Weight Downloader to Cloud Models"),
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )

                OutlinedTextField(
                    value = vm.comfyWeightSourceInput,
                    onValueChange = { vm.comfyWeightSourceInput = it },
                    label = { Text(L("HuggingFace Repo 或直链 URL", "HF Repo or Direct Download URL"), maxLines = 1) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )

                OutlinedTextField(
                    value = vm.comfyWeightFilenameInput,
                    onValueChange = { vm.comfyWeightFilenameInput = it },
                    label = { Text(L("仓库内文件路径（填入 Repo 时必填）", "File subpath inside Repo (if Repo ID)"), maxLines = 1) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    SingleLineDropdownPill(
                        selectedLabel = vm.comfyWeightSubfolder,
                        options = listOf(
                            "diffusion_models", "checkpoints", "loras", "vae", "text_encoders",
                            "clip_vision", "controlnet", "upscale_models", "gguf"
                        ).map { DropdownChoice(it, it) },
                        onSelect = { vm.comfyWeightSubfolder = it },
                        modifier = Modifier.weight(1f)
                    )
                    FilledTonalButton(
                        onClick = { vm.startComfyWeightDownload() },
                        enabled = vm.isConnected && vm.comfyWeightSourceInput.isNotBlank() && !vm.comfyDownloadingWeight
                    ) {
                        Icon(Icons.Default.CloudDownload, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(L("云端下载", "Download"), maxLines = 1, softWrap = false)
                    }
                }
            }
        }

        // Preset Video Workflow Packs (only in SDXL workspace, matching macOS)
        if (activeProfileSpec.showPresetPacks) {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = L("一键预置视频工作流包 (自动配齐节点 + 权重 + 模板)", "1-Tap Preset Video Workflow Packs"),
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )

                    vm.comfyPresetPacks.forEach { pack ->
                        Surface(
                            shape = RoundedCornerShape(12.dp),
                            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.42f),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Column(modifier = Modifier.padding(11.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        text = pack.localizedTitle,
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f)
                                    )
                                    Spacer(Modifier.width(6.dp))
                                    Text(
                                        text = "${pack.installedModels}/${pack.totalModels}",
                                        fontSize = 11.sp,
                                        fontFamily = FontFamily.Monospace,
                                        color = if (pack.ready) Color(0xFF10B981) else MaterialTheme.colorScheme.primary
                                    )
                                }
                                Text(
                                    text = pack.localizedScenario,
                                    fontSize = 11.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        text = "${pack.localizedBadge} · ~${String.format(Locale.US, "%.1f", pack.approxSizeGb)} GB",
                                        fontSize = 11.sp,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        maxLines = 1
                                    )
                                    FilledTonalButton(
                                        onClick = { vm.installComfyPresetPack(pack) },
                                        enabled = vm.isConnected && !vm.comfyDownloadingWeight,
                                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                    ) {
                                        Text(
                                            text = if (pack.ready) L("已就绪 · 启动", "Ready · Open")
                                            else L("一键配齐", "Install Pack"),
                                            fontSize = 12.sp,
                                            maxLines = 1,
                                            softWrap = false
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        ComfyQuickFoldersCard(vm = vm, defaultExpandRecentOutputs = true)
        }
    }
}

@Composable
private fun ComfyQuickFoldersCard(
    vm: StudioViewModel,
    defaultExpandRecentOutputs: Boolean
) {
    var showRecentOutputs by remember(defaultExpandRecentOutputs) { mutableStateOf(defaultExpandRecentOutputs) }

    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = L("快速文件夹（云端直达）", "Quick Folders (Cloud Direct)"),
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.Bold
            )
            Text(
                text = L(
                    "直接浏览与下载真实生图原文件、临时预览、模型与工作流，不依赖 Gallery 缓存",
                    "Browse & download real output images, temp previews, inputs, models & workflows directly"
                ),
                fontSize = 11.5.sp,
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
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    rowItems.forEach { (key, zh, en) ->
                        FilledTonalButton(
                            onClick = { vm.openEmbeddedQuickFolder(key, zh, en) },
                            enabled = vm.isConnected && vm.normalizedBaseURL.isNotBlank(),
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp),
                            modifier = Modifier.weight(1f)
                        ) {
                            Text(L(zh, en), fontSize = 11.5.sp, maxLines = 1, softWrap = false)
                        }
                    }
                }
            }

            HorizontalDivider(modifier = Modifier.padding(vertical = 2.dp))

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(8.dp))
                    .clickable { showRecentOutputs = !showRecentOutputs }
                    .padding(vertical = 4.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(Icons.Default.Download, contentDescription = null, modifier = Modifier.size(16.dp), tint = MaterialTheme.colorScheme.primary)
                    Text(
                        text = L("最近成片直拉（一键拉回手机）", "Quick Pull Recent Outputs to Phone"),
                        fontSize = 12.5.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                    Surface(
                        shape = CircleShape,
                        color = MaterialTheme.colorScheme.surfaceVariant
                    ) {
                        Text(
                            text = "${vm.comfyRecentOutputs.size}",
                            fontSize = 10.5.sp,
                            fontFamily = FontFamily.Monospace,
                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 1.dp)
                        )
                    }
                }
                Icon(
                    imageVector = if (showRecentOutputs) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }

            if (showRecentOutputs) {
                if (vm.comfyRecentOutputs.isEmpty()) {
                    Text(
                        text = L(
                            "当前工作区生成的图片与视频会显示在此；也可点上方「输出目录」浏览全部工作区。",
                            "Outputs from the active workspace appear here; tap 'Output' above to browse all workspaces."
                        ),
                        fontSize = 11.5.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    vm.comfyRecentOutputs.take(12).forEach { outItem ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(8.dp))
                                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f))
                                .padding(horizontal = 8.dp, vertical = 5.dp),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = outItem.filename,
                                fontSize = 12.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f)
                            )
                            Spacer(Modifier.width(8.dp))
                            FilledTonalButton(
                                onClick = { vm.pullComfyOutputToPhone(outItem) },
                                enabled = vm.comfyPullingOutputRelPath == null,
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp)
                            ) {
                                if (vm.comfyPullingOutputRelPath == outItem.relPath) {
                                    CircularProgressIndicator(modifier = Modifier.size(14.dp), strokeWidth = 2.dp)
                                } else {
                                    Icon(Icons.Default.Download, contentDescription = null, modifier = Modifier.size(14.dp))
                                    Spacer(Modifier.width(4.dp))
                                    Text(L("存手机", "Pull"), fontSize = 11.sp, maxLines = 1)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

// ============================================================================
// TAB 2: CLOUD GPU & BILLING MANAGEMENT
// ============================================================================

@Composable
fun CloudGpuTabScreen(vm: StudioViewModel) {
    val context = LocalContext.current

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        if (vm.manifestAnnouncements.isNotEmpty()) {
            item {
                ManifestAnnouncementsBanner(announcements = vm.manifestAnnouncements)
            }
        }

        // 1. Native Headless Wake Card
        item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                            Icon(
                                Icons.Default.Cloud,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.primary,
                                modifier = Modifier.size(20.dp)
                            )
                            Spacer(Modifier.width(6.dp))
                            Text(
                                text = L("原生免网页云算力引擎", "Native Headless Colab Engine"),
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                        }
                        IconButton(
                            onClick = { vm.openManualOAuthDialog(context) },
                            modifier = Modifier.size(30.dp)
                        ) {
                            Icon(
                                Icons.Default.Key,
                                contentDescription = "Manual OAuth Code",
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(16.dp)
                            )
                        }
                    }

                    // Google Account Row + Remembered Multi-Account Quick Switch
                    GoogleAccountStatusRow(vm = vm, showRefreshButton = false)

                    // CU Balance & Burn Rate Metrics
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                    ) {
                        MetricTile(
                            label = L("剩余计算单元 (CU)", "Paid CU Balance"),
                            value = if (vm.officialCUBalance != null) String.format(Locale.US, "%.2f CU", vm.displayRemainingCU) else "--",
                            accent = Color(0xFF10B981),
                            modifier = Modifier.weight(1f)
                        )
                        MetricTile(
                            label = L("实时计费速率", "Hourly Burn Rate"),
                            value = String.format(Locale.US, "%.2f CU/h", vm.displayBurnRate),
                            accent = if (vm.displayBurnRate > 0.0) Color(0xFFF59E0B) else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.weight(1f)
                        )
                    }

                    GpuWakeControlsSection(
                        vm = vm,
                        compact = false,
                        controlsEnabled = vm.cliLoggedIn
                    )
                    if (vm.cliLoggedIn && (vm.activeCloudAssignments.isNotEmpty() || vm.activeVMCount > 0)) {
                        ActiveCloudAssignmentsSection(vm = vm, compact = false)
                    }
                }
            }
        }

        // 2. Direct gradio.live Tunnel URL Card
        item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    CloudTunnelFallbackContent(vm = vm, showHeader = true, compact = false)
                }
            }
        }

        // 3. Smooth Bezier Telemetry Chart
        item {
            SmoothTelemetryChartCard(vm = vm)
        }

        // 4. Resident Models in VRAM Card
        if (vm.loadedModelsDetail.isNotEmpty()) {
            item {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(16.dp),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
                ) {
                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = L("当前常驻显存模型 (${vm.loadedModelsDetail.size})", "Resident Models in VRAM (${vm.loadedModelsDetail.size})"),
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1
                        )
                        ResidentVramModelsList(vm = vm)
                    }
                }
            }
        }

        // 5. Auto-Sleep CU Protection & Terminate All Cloud VMs
        item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    IdleAutoSleepControls(vm = vm)
                    TerminateAllVmsButton(vm = vm, compact = false)
                }
            }
        }
    }

    CloudInstanceDialogs(vm = vm)
}

@Composable
internal fun GoogleAccountStatusRow(
    vm: StudioViewModel,
    showRefreshButton: Boolean = false
) {
    val context = LocalContext.current
    var accountMenuExpanded by remember { mutableStateOf(false) }
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
        modifier = Modifier.fillMaxWidth()
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 11.dp, vertical = 9.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = L("Google Colab 账号", "Google Colab Account"),
                    fontSize = 11.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1
                )
                Text(
                    text = vm.displayAccountLabel,
                    fontSize = 12.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = if (vm.cliLoggedIn) Color(0xFF059669) else MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
            Spacer(Modifier.width(6.dp))
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(5.dp)
            ) {
                if (showRefreshButton && vm.cliLoggedIn) {
                    OutlinedButton(
                        onClick = { vm.refreshAccountAndRemoteStatus() },
                        enabled = !vm.isSwitchingGoogleAccount && !vm.isAuthenticatingGoogle,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 5.dp)
                    ) {
                        Icon(Icons.Default.Refresh, contentDescription = L("刷新", "Refresh"), modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(3.dp))
                        Text(L("刷新", "Refresh"), fontSize = 11.sp, maxLines = 1, softWrap = false)
                    }
                }
                Box {
                    if (vm.cliLoggedIn) {
                        OutlinedButton(
                            onClick = { accountMenuExpanded = true },
                            enabled = !vm.isSwitchingGoogleAccount && !vm.isAuthenticatingGoogle,
                            contentPadding = PaddingValues(horizontal = 9.dp, vertical = 5.dp)
                        ) {
                            if (vm.isSwitchingGoogleAccount) {
                                CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                                Spacer(Modifier.width(4.dp))
                            }
                            Text(
                                if (vm.isSwitchingGoogleAccount) L("切换中", "Switching") else L("换号", "Account"),
                                fontSize = 11.5.sp,
                                maxLines = 1,
                                softWrap = false
                            )
                            Spacer(Modifier.width(2.dp))
                            Icon(Icons.Default.ExpandMore, contentDescription = null, modifier = Modifier.size(15.dp))
                        }
                    } else if (vm.savedGoogleAccounts.isNotEmpty()) {
                        Button(
                            onClick = { accountMenuExpanded = true },
                            enabled = !vm.isSwitchingGoogleAccount && !vm.isAuthenticatingGoogle,
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 5.dp)
                        ) {
                            if (vm.isSwitchingGoogleAccount) {
                                CircularProgressIndicator(
                                    color = MaterialTheme.colorScheme.onPrimary,
                                    modifier = Modifier.size(13.dp),
                                    strokeWidth = 2.dp
                                )
                                Spacer(Modifier.width(4.dp))
                            }
                            Text(L("绑定", "Bind"), fontSize = 11.5.sp, maxLines = 1, softWrap = false)
                            Spacer(Modifier.width(2.dp))
                            Icon(Icons.Default.ExpandMore, contentDescription = null, modifier = Modifier.size(15.dp))
                        }
                    } else {
                        Button(
                            onClick = { vm.startGoogleOAuthLogin(context) },
                            enabled = !vm.isAuthenticatingGoogle,
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 5.dp)
                        ) {
                            Text(L("绑定 Google", "Sign in"), fontSize = 11.5.sp, maxLines = 1, softWrap = false)
                        }
                    }

                    DropdownMenu(
                        expanded = accountMenuExpanded,
                        onDismissRequest = { accountMenuExpanded = false }
                    ) {
                        if (vm.savedGoogleAccounts.isNotEmpty()) {
                            vm.savedGoogleAccounts.forEach { acc ->
                                val isCurrent = vm.cliLoggedIn &&
                                    (acc.active || acc.email.equals(vm.accountEmail, ignoreCase = true))
                                DropdownMenuItem(
                                    text = {
                                        Row(
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(6.dp)
                                        ) {
                                            Text(
                                                text = formatSavedAccountLabel(acc.email, acc.lastKnownBalance, vm.maskServerURL),
                                                fontWeight = if (isCurrent) FontWeight.Bold else FontWeight.Normal,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis,
                                                modifier = Modifier.weight(1f, fill = false)
                                            )
                                            if (!isCurrent) {
                                                IconButton(
                                                    onClick = {
                                                        accountMenuExpanded = false
                                                        vm.removeSavedGoogleAccount(acc.email)
                                                    },
                                                    modifier = Modifier.size(22.dp)
                                                ) {
                                                    Icon(
                                                        Icons.Default.Close,
                                                        contentDescription = L("忘记账号", "Forget account"),
                                                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                                        modifier = Modifier.size(14.dp)
                                                    )
                                                }
                                            }
                                        }
                                    },
                                    leadingIcon = {
                                        Icon(
                                            if (isCurrent) Icons.Default.CheckCircle else Icons.Default.Bolt,
                                            contentDescription = null,
                                            tint = if (isCurrent) Color(0xFF10B981) else MaterialTheme.colorScheme.primary,
                                            modifier = Modifier.size(16.dp)
                                        )
                                    },
                                    enabled = !isCurrent && !vm.isSwitchingGoogleAccount,
                                    onClick = {
                                        accountMenuExpanded = false
                                        vm.switchSavedGoogleAccount(context, acc.email)
                                    }
                                )
                            }
                            HorizontalDivider()
                        }

                        DropdownMenuItem(
                            text = {
                                Text(
                                    if (vm.cliLoggedIn) L("添加 / 登录其他账号...", "Add / Sign In Another Account...")
                                    else L("登录新 Google 账号...", "Sign In New Google Account...")
                                )
                            },
                            leadingIcon = {
                                Icon(Icons.Default.Key, contentDescription = null, modifier = Modifier.size(16.dp))
                            },
                            onClick = {
                                accountMenuExpanded = false
                                vm.startGoogleOAuthLogin(context)
                            }
                        )

                        if (vm.cliLoggedIn) {
                            HorizontalDivider()
                            DropdownMenuItem(
                                text = {
                                    Text(
                                        L("退出当前账号", "Sign Out"),
                                        color = MaterialTheme.colorScheme.error
                                    )
                                },
                                leadingIcon = {
                                    Icon(
                                        Icons.Default.PowerSettingsNew,
                                        contentDescription = null,
                                        tint = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.size(16.dp)
                                    )
                                },
                                onClick = {
                                    accountMenuExpanded = false
                                    vm.logoutGoogleAccount()
                                }
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun ActiveCloudAssignmentsSection(
    vm: StudioViewModel,
    compact: Boolean = false
) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        val count = maxOf(vm.activeCloudAssignments.size, vm.activeVMCount)
        Text(
            text = L("运行中显卡 ($count)", "Running GPUs ($count)"),
            fontSize = if (compact) 11.sp else 12.sp,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        if (vm.activeCloudAssignments.isNotEmpty()) {
            vm.activeCloudAssignments.forEach { item ->
                val isReleasing = item.endpoint in vm.releasingAssignmentEndpoints
                Surface(
                    shape = RoundedCornerShape(10.dp),
                    color = if (item.isCurrent) MaterialTheme.colorScheme.primary.copy(alpha = 0.08f)
                    else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f),
                    border = BorderStroke(
                        1.dp,
                        if (item.isCurrent) MaterialTheme.colorScheme.primary.copy(alpha = 0.35f)
                        else MaterialTheme.colorScheme.outlineVariant
                    ),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            modifier = Modifier.weight(1f)
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(7.dp)
                                    .clip(CircleShape)
                                    .background(if (item.isCurrent && vm.isConnected) Color(0xFF10B981) else Color(0xFFF59E0B))
                            )
                            Text(
                                text = "${item.displayName} #${item.shortTag}",
                                fontSize = if (compact) 11.5.sp else 12.sp,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f, fill = false)
                            )
                            if (item.isCurrent) {
                                Text(
                                    text = L("当前", "Active"),
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                    color = MaterialTheme.colorScheme.primary,
                                    modifier = Modifier
                                        .clip(CircleShape)
                                        .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.14f))
                                        .padding(horizontal = 6.dp, vertical = 1.dp)
                                )
                            }
                        }
                        Spacer(Modifier.width(6.dp))
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            val isHotReload = item.isCurrent && vm.isConnected
                            OutlinedButton(
                                onClick = { vm.reloadOrAttachCloudAssignment(item) },
                                enabled = !isReleasing && !vm.isWakingColab && !vm.isDisconnecting,
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 3.dp)
                            ) {
                                Text(
                                    text = if (isHotReload) L("重载", "Reload") else L("接入", "Attach"),
                                    fontSize = 11.sp,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                            OutlinedButton(
                                onClick = { vm.pendingReleaseAssignment = item },
                                enabled = !isReleasing && !vm.isDisconnecting,
                                colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 3.dp)
                            ) {
                                if (isReleasing) {
                                    CircularProgressIndicator(modifier = Modifier.size(12.dp), strokeWidth = 2.dp)
                                } else {
                                    Text(L("释放", "Release"), fontSize = 11.sp, maxLines = 1, softWrap = false)
                                }
                            }
                        }
                    }
                }
            }
        } else if (vm.activeVMCount > 0) {
            Text(
                text = L(
                    "检测到 ${vm.activeVMCount} 台活跃云端实例，点「刷新」同步明细。",
                    "${vm.activeVMCount} active cloud VM(s) detected; tap Refresh for details."
                ),
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
}

@Composable
internal fun CloudTunnelFallbackContent(
    vm: StudioViewModel,
    showHeader: Boolean = true,
    compact: Boolean = false
) {
    val context = LocalContext.current
    if (showHeader) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Default.Link, contentDescription = null, modifier = Modifier.size(17.dp))
            Spacer(Modifier.width(6.dp))
            Text(
                text = L("服务端隧道直连地址 (gradio.live)", "Colab Tunnel Endpoint (gradio.live)"),
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
        }
    }

    OutlinedTextField(
        value = vm.colabServerURL,
        onValueChange = { vm.updateColabServerURL(it) },
        placeholder = { Text("https://xxxx.gradio.live", maxLines = 1) },
        visualTransformation = if (vm.maskServerURL && vm.colabServerURL.isNotEmpty()) {
            PasswordVisualTransformation()
        } else {
            VisualTransformation.None
        },
        singleLine = true,
        modifier = Modifier.fillMaxWidth()
    )

    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        FilledTonalButton(
            onClick = { vm.triggerCheckStatus() },
            contentPadding = PaddingValues(horizontal = if (compact) 10.dp else 12.dp, vertical = 6.dp),
            modifier = Modifier.weight(1f)
        ) {
            Icon(Icons.Default.CheckCircle, contentDescription = null, modifier = Modifier.size(15.dp))
            Spacer(Modifier.width(4.dp))
            Text(
                if (vm.isConnected) L("刷新状态", "Sync") else L("连接同步", "Connect"),
                fontSize = if (compact) 11.5.sp else 12.sp,
                maxLines = 1,
                softWrap = false
            )
        }
        if (vm.normalizedBaseURL.isNotBlank()) {
            FilledTonalButton(
                onClick = { vm.openEmbeddedFullWebPanel() },
                contentPadding = PaddingValues(horizontal = if (compact) 9.dp else 12.dp, vertical = 6.dp)
            ) {
                Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(15.dp))
                Spacer(Modifier.width(3.dp))
                Text(L("完整面板", "Web"), fontSize = if (compact) 11.5.sp else 12.sp, maxLines = 1, softWrap = false)
            }
        }
        OutlinedButton(
            onClick = {
                if (vm.colabServerURL.isNotBlank()) {
                    vm.copyToClipboard(context, "Colab URL", vm.colabServerURL, L("已复制服务地址", "Tunnel URL copied"))
                }
            },
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp)
        ) {
            Icon(Icons.Default.ContentCopy, contentDescription = "Copy", modifier = Modifier.size(15.dp))
        }
    }

    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(
            text = L("管理账号: easycolab (24位密钥)", "Admin: easycolab (24-char pwd)"),
            fontSize = 11.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f)
        )
        TextButton(
            onClick = {
                vm.copyToClipboard(
                    context,
                    "EasyColab Admin Password",
                    vm.adminPassword,
                    L("已复制管理密码", "Admin password copied")
                )
            },
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
        ) {
            Text(L("复制密码", "Copy Pwd"), fontSize = 11.sp, maxLines = 1)
        }
    }
}

@Composable
internal fun ResidentVramModelsList(vm: StudioViewModel) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        vm.loadedModelsDetail.forEach { m ->
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(m.localizedName, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(
                        text = buildString {
                            m.vramGb?.let { append(String.format(Locale.US, "%.1f GB VRAM", it)) }
                            m.contextLength?.takeIf { it > 0 }?.let { append(" · ${it / 1024}K ctx") }
                        },
                        fontSize = 10.5.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1
                    )
                }
                OutlinedButton(
                    onClick = { vm.unloadRemoteModelFromVRAM(m.id) },
                    enabled = !vm.isUnloadingModel,
                    contentPadding = PaddingValues(horizontal = 9.dp, vertical = 4.dp)
                ) {
                    Text(L("卸载", "Unload"), fontSize = 11.sp, maxLines = 1)
                }
            }
        }
    }
}

@Composable
internal fun IdleAutoSleepControls(vm: StudioViewModel) {
    val sleepChoices = listOf(
        DropdownChoice(15, L("闲置 15 分钟自动释放", "15 min Idle Auto-Stop")),
        DropdownChoice(30, L("闲置 30 分钟自动释放 (推荐)", "30 min Idle Auto-Stop")),
        DropdownChoice(60, L("闲置 60 分钟自动释放", "60 min Idle Auto-Stop")),
        DropdownChoice(0, L("关闭自动休眠", "Disable Auto-Sleep"))
    )
    val currentSleepLabel = sleepChoices.firstOrNull { it.value == vm.idleTimeoutMinutes }?.label
        ?: sleepChoices[1].label

    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = L("防忘关机省额度保护", "Idle CU Protection"),
                fontSize = 12.5.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 1
            )
            Text(
                text = vm.formattedIdleRemaining,
                fontSize = 10.5.sp,
                fontFamily = FontFamily.Monospace,
                color = Color(0xFF10B981),
                maxLines = 1
            )
        }

        SingleLineDropdownPill(
            selectedLabel = currentSleepLabel,
            options = sleepChoices,
            onSelect = { vm.setIdleTimeout(it) },
            modifier = Modifier.fillMaxWidth()
        )
    }
}

@Composable
internal fun TerminateAllVmsButton(vm: StudioViewModel, compact: Boolean = false) {
    val totalRunning = maxOf(vm.activeCloudAssignments.size, vm.activeVMCount)
    Button(
        onClick = { vm.showDisconnectConfirm = true },
        enabled = !vm.isDisconnecting,
        colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
        modifier = Modifier
            .fillMaxWidth()
            .height(if (compact) 40.dp else 46.dp),
        shape = RoundedCornerShape(10.dp)
    ) {
        if (vm.isDisconnecting) {
            CircularProgressIndicator(
                color = MaterialTheme.colorScheme.onError,
                strokeWidth = 2.dp,
                modifier = Modifier.size(16.dp)
            )
        } else {
            Icon(Icons.Default.PowerSettingsNew, contentDescription = null, modifier = Modifier.size(16.dp))
        }
        Spacer(Modifier.width(5.dp))
        Text(
            text = when {
                vm.isDisconnecting -> L("正在释放全部实例...", "Terminating All VMs...")
                totalRunning > 0 -> L("释放全部 ($totalRunning 台 · 0 CU/h)", "Terminate All ($totalRunning · 0 CU/h)")
                else -> L("断开并释放全部实例 (0 CU/h)", "Terminate All Cloud VMs (0 CU/h)")
            },
            fontSize = if (compact) 12.sp else 13.sp,
            fontWeight = FontWeight.Bold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis
        )
    }
}

@Composable
internal fun CloudInstanceDialogs(vm: StudioViewModel) {
    val context = LocalContext.current

    if (vm.showDisconnectConfirm) {
        AlertDialog(
            onDismissRequest = { vm.showDisconnectConfirm = false },
            title = { Text(L("确认释放全部云端实例？", "Terminate All Cloud Instances?")) },
            text = {
                Text(
                    L(
                        "将自动把 ComfyUI 新产出同步回 Google Drive，随后彻底销毁账号下所有活跃 Colab GPU 实例，使每小时 CU 扣费立即归零。",
                        "Syncs ComfyUI outputs to Google Drive and unassigns all active Colab GPU runtimes so billing drops to 0.00 CU/h immediately."
                    )
                )
            },
            confirmButton = {
                Button(
                    onClick = {
                        vm.showDisconnectConfirm = false
                        vm.disconnectRemoteColab()
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
                ) {
                    Text(L("确认释放", "Terminate Now"))
                }
            },
            dismissButton = {
                TextButton(onClick = { vm.showDisconnectConfirm = false }) {
                    Text(L("取消", "Cancel"))
                }
            }
        )
    }

    vm.pendingReleaseAssignment?.let { target ->
        AlertDialog(
            onDismissRequest = { vm.pendingReleaseAssignment = null },
            title = { Text(L("仅释放此 Colab 实例？", "Release This Colab Instance?")) },
            text = {
                Text(
                    L(
                        "仅销毁「${target.displayName} (#${target.shortTag})」，其余运行中的云端实例不受影响。",
                        "Only \"${target.displayName} (#${target.shortTag})\" will be terminated. Other running VMs stay unaffected."
                    )
                )
            },
            confirmButton = {
                Button(
                    onClick = {
                        vm.pendingReleaseAssignment = null
                        vm.releaseSingleAssignment(target)
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
                ) {
                    Text(L("仅释放此卡", "Release This GPU"))
                }
            },
            dismissButton = {
                TextButton(onClick = { vm.pendingReleaseAssignment = null }) {
                    Text(L("取消", "Cancel"))
                }
            }
        )
    }

    if (vm.showOAuthCodeDialog) {
        AlertDialog(
            onDismissRequest = { vm.showOAuthCodeDialog = false },
            title = { Text(L("手动授权码绑定 (备用通道)", "Manual Google OAuth Code")) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = L(
                            "若当前浏览器未自动跳回，可复制下方链接在任意浏览器登录 Google，然后将页面显示的 4/0A... 授权码粘贴到此处：",
                            "If your browser cannot redirect automatically, copy the auth link, sign in, and paste the 4/0A... authorization code here:"
                        ),
                        fontSize = 12.sp
                    )
                    OutlinedButton(
                        onClick = { vm.copyManualOAuthLink(context) },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(Icons.Default.ContentCopy, contentDescription = null, modifier = Modifier.size(15.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(L("复制 Google 授权链接", "Copy Google Auth URL"), maxLines = 1)
                    }
                    OutlinedTextField(
                        value = vm.oauthCodeText,
                        onValueChange = { vm.oauthCodeText = it },
                        placeholder = { Text("4/0A...", maxLines = 1) },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth()
                    )
                }
            },
            confirmButton = {
                Button(
                    onClick = { vm.submitManualOAuthCode() },
                    enabled = vm.oauthCodeText.isNotBlank() && !vm.isAuthenticatingGoogle
                ) {
                    Text(L("验证并绑定", "Verify Code"))
                }
            },
            dismissButton = {
                TextButton(onClick = { vm.showOAuthCodeDialog = false }) {
                    Text(L("关闭", "Close"))
                }
            }
        )
    }

    if (vm.showGpuPriorityDialog) {
        GpuPriorityConfigDialog(
            vm = vm,
            onDismiss = { vm.showGpuPriorityDialog = false }
        )
    }
}

@Composable
internal fun GpuWakeControlsSection(
    vm: StudioViewModel,
    compact: Boolean,
    controlsEnabled: Boolean
) {
    val activeInstancesCount = maxOf(vm.activeCloudAssignments.size, vm.activeVMCount)
    val isFirstCard = activeInstancesCount == 0
    val enabledOptions = vm.enabledGpuOptions
    val gpuChoices = enabledOptions.map { DropdownChoice(it.id, it.localizedLabel) }
    val activeGpuLabel = gpuChoices.firstOrNull { it.value == vm.wakeGPUChoice }?.label
        ?: gpuChoices.firstOrNull()?.label
        ?: vm.wakeGPUChoice

    Column(verticalArrangement = Arrangement.spacedBy(if (compact) 8.dp else 10.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            SingleLineDropdownPill(
                selectedLabel = activeGpuLabel,
                options = gpuChoices,
                onSelect = { vm.updateWakeGPUChoice(it) },
                modifier = Modifier.weight(1f)
            )
            Surface(
                shape = RoundedCornerShape(10.dp),
                color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
                border = BorderStroke(0.9.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.28f)),
                modifier = Modifier
                    .size(if (compact) 38.dp else 40.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .clickable { vm.showGpuPriorityDialog = true }
            ) {
                Box(contentAlignment = Alignment.Center) {
                    Icon(
                        imageVector = Icons.Default.Tune,
                        contentDescription = L("显卡范围与排序", "GPU Range & Priority"),
                        tint = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.size(18.dp)
                    )
                }
            }
        }

        if (vm.isWakingColab) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = MaterialTheme.colorScheme.primary.copy(alpha = 0.12f),
                    border = BorderStroke(0.8.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.35f)),
                    modifier = Modifier.weight(1f)
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp)
                        Text(
                            text = if (vm.isAutoFallbackWake) (
                                if (vm.autoWakeRound > 0) L("持续申请中 · 第 ${vm.autoWakeRound} 轮", "Auto-trying · Round ${vm.autoWakeRound}")
                                else L("持续按序申请中...", "Auto-trying...")
                            ) else L("唤醒部署中...", "Deploying..."),
                            fontSize = if (compact) 11.5.sp else 12.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                }
                OutlinedButton(
                    onClick = { vm.cancelActiveWake() },
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp)
                ) {
                    Text(
                        text = if (vm.isAutoFallbackWake) L("停止", "Stop") else L("取消", "Cancel"),
                        fontSize = if (compact) 11.5.sp else 12.sp,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        } else {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                OutlinedButton(
                    onClick = { vm.wakeColabHeadless(autoFallback = false) },
                    enabled = controlsEnabled && !vm.isDisconnecting && gpuChoices.isNotEmpty(),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = if (compact) 7.dp else 10.dp),
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(Icons.Default.Bolt, contentDescription = null, modifier = Modifier.size(14.dp))
                    Spacer(Modifier.width(3.dp))
                    Text(
                        text = if (isFirstCard) L("申请选中卡", "Wake Selected")
                        else L("借选中卡", "Borrow Selected"),
                        fontSize = if (compact) 11.5.sp else 12.5.sp,
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                Button(
                    onClick = { vm.wakeColabAutoByPriority() },
                    enabled = controlsEnabled && !vm.isDisconnecting && gpuChoices.isNotEmpty(),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = if (compact) 7.dp else 10.dp),
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(Icons.Default.AutoAwesome, contentDescription = null, modifier = Modifier.size(14.dp))
                    Spacer(Modifier.width(3.dp))
                    Text(
                        text = if (isFirstCard) L("自动按序申请", "Auto Request")
                        else L("自动再借一张", "Auto Borrow"),
                        fontSize = if (compact) 11.5.sp else 12.5.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis
                    )
                }
            }
        }

        Surface(
            shape = RoundedCornerShape(8.dp),
            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.38f),
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(8.dp))
                .clickable { vm.showGpuPriorityDialog = true }
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 9.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                Icon(
                    imageVector = Icons.Default.Tune,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(13.dp)
                )
                Text(
                    text = L("顺序：${vm.autoGpuQueueSummary}", "Order: ${vm.autoGpuQueueSummary}"),
                    fontSize = 11.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = L("范围设置", "Range"),
                    fontSize = 10.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.primary,
                    maxLines = 1,
                    softWrap = false
                )
            }
        }
    }
}

@Composable
internal fun GpuPriorityConfigDialog(
    vm: StudioViewModel,
    onDismiss: () -> Unit
) {
    val rows = vm.orderedGpuPriorityRows
    val enabledCount = rows.count { it.pref.enabled }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = L("显卡范围与排序", "GPU Range & Priority"),
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    modifier = Modifier.weight(1f)
                )
                TextButton(
                    onClick = { vm.resetGpuPreferences() },
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
                ) {
                    Text(L("恢复默认", "Reset"), fontSize = 12.sp)
                }
            }
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    text = L(
                        "关闭的显卡不会出现在选卡列表中；点击「自动按序申请」时将从上到下持续循环尝试，直到申请到显卡或手动点击「停止」。",
                        "Disabled GPUs are hidden from the dropdown. \"Auto Request\" continuously loops through enabled GPUs from top to bottom until allocated or stopped."
                    ),
                    fontSize = 11.5.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )

                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 360.dp)
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    rows.forEachIndexed { index, row ->
                        val isLastEnabled = row.pref.enabled && enabledCount <= 1
                        Surface(
                            shape = RoundedCornerShape(10.dp),
                            color = if (row.pref.enabled) {
                                MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f)
                            } else {
                                MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.18f)
                            },
                            border = BorderStroke(
                                width = 0.8.dp,
                                color = MaterialTheme.colorScheme.outline.copy(alpha = if (row.pref.enabled) 0.25f else 0.12f)
                            ),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 4.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(4.dp)
                            ) {
                                Checkbox(
                                    checked = row.pref.enabled,
                                    enabled = !isLastEnabled,
                                    onCheckedChange = { checked ->
                                        vm.setGpuPreferenceEnabled(row.pref.id, checked)
                                    }
                                )
                                Surface(
                                    shape = RoundedCornerShape(6.dp),
                                    color = if (row.rank != null) {
                                        MaterialTheme.colorScheme.primary.copy(alpha = 0.14f)
                                    } else {
                                        MaterialTheme.colorScheme.onSurface.copy(alpha = 0.06f)
                                    },
                                    modifier = Modifier.size(22.dp)
                                ) {
                                    Box(contentAlignment = Alignment.Center) {
                                        Text(
                                            text = row.rank?.toString() ?: "—",
                                            fontSize = 11.sp,
                                            fontWeight = FontWeight.Bold,
                                            fontFamily = FontFamily.Monospace,
                                            color = if (row.rank != null) MaterialTheme.colorScheme.primary
                                            else MaterialTheme.colorScheme.onSurfaceVariant
                                        )
                                    }
                                }
                                Spacer(Modifier.width(2.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    val title = buildString {
                                        append(gpuCompactShortName(row.option.id))
                                        if (row.option.vramGb > 0) {
                                            append(" · ${row.option.vramGb}GB")
                                        }
                                    }
                                    Text(
                                        text = title,
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = if (row.pref.enabled) MaterialTheme.colorScheme.onSurface
                                        else MaterialTheme.colorScheme.onSurfaceVariant,
                                        textDecoration = if (row.pref.enabled) null else TextDecoration.LineThrough,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    row.estimatedCuHourly?.let { rate ->
                                        Text(
                                            text = String.format(Locale.US, "~%.1f CU/h", rate),
                                            fontSize = 10.5.sp,
                                            fontFamily = FontFamily.Monospace,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            maxLines = 1
                                        )
                                    }
                                }
                                IconButton(
                                    onClick = { vm.moveGpuPreference(row.pref.id, -1) },
                                    enabled = index > 0,
                                    modifier = Modifier.size(32.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.KeyboardArrowUp,
                                        contentDescription = L("上移一位", "Move up"),
                                        modifier = Modifier.size(18.dp)
                                    )
                                }
                                IconButton(
                                    onClick = { vm.moveGpuPreference(row.pref.id, 1) },
                                    enabled = index < rows.lastIndex,
                                    modifier = Modifier.size(32.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.KeyboardArrowDown,
                                        contentDescription = L("下移一位", "Move down"),
                                        modifier = Modifier.size(18.dp)
                                    )
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            Button(onClick = onDismiss) {
                Text(L("完成", "Done"))
            }
        }
    )
}

@Composable
internal fun MetricTile(
    label: String,
    value: String,
    accent: Color,
    modifier: Modifier = Modifier
) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
        modifier = modifier
    ) {
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp)) {
            Text(
                text = label,
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Spacer(Modifier.height(2.dp))
            Text(
                text = value,
                fontSize = 16.sp,
                fontWeight = FontWeight.Bold,
                fontFamily = FontFamily.Monospace,
                color = accent,
                maxLines = 1
            )
        }
    }
}

// ============================================================================
// TAB 4: LIVE CONSOLE & SETTINGS
// ============================================================================

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ConsoleAndSettingsTabScreen(
    vm: StudioViewModel,
    includeConsoleCard: Boolean = true
) {
    val context = LocalContext.current
    var showCustomOAuthDialog by remember { mutableStateOf(false) }
    var customOAuthText by remember { mutableStateOf("") }
    var showPortableConfigPasteDialog by remember { mutableStateOf(false) }
    var showAdminPasswordPlain by remember { mutableStateOf(false) }

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
        contentPadding = PaddingValues(start = 14.dp, top = 12.dp, end = 14.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        // 1. Live Server Terminal Console (optional on desktop/tablet when right log panel is shown)
        if (includeConsoleCard) {
            item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = Color(0xFF0F172A))
            ) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = L("云端实时终端日志 (${vm.formattedUptime})", "Live Cloud Console (${vm.formattedUptime})"),
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            color = Color(0xFF38BDF8),
                            maxLines = 1
                        )
                        IconButton(
                            onClick = {
                                vm.copyToClipboard(
                                    context,
                                    "EasyColab Logs",
                                    vm.liveConsoleLines.joinToString("\n"),
                                    L("已复制终端日志", "Console logs copied")
                                )
                            },
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(
                                Icons.Default.ContentCopy,
                                contentDescription = "Copy Logs",
                                tint = Color(0xFF94A3B8),
                                modifier = Modifier.size(15.dp)
                            )
                        }
                    }

                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 150.dp, max = 230.dp)
                            .verticalScroll(rememberScrollState()),
                        verticalArrangement = Arrangement.spacedBy(3.dp)
                    ) {
                        vm.liveConsoleLines.takeLast(60).forEach { line ->
                            Text(
                                text = localizeServerText(line),
                                fontSize = 11.sp,
                                fontFamily = FontFamily.Monospace,
                                color = Color(0xFFE2E8F0)
                            )
                        }
                    }
                }
            }
        }
        }

        // 2. 1-Tap Portable Config Import & Cloud Hot-Update Card
        item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = L("便携配置导入与云端热更新", "Portable Config Import & Cloud Hot-Update"),
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold
                    )

                    Text(
                        text = L(
                            "导入电脑端导出的 easycolab_android_config.json，即可一键配置 Google Drive 独立通道（自动跳过公共失效凭据）与 HF 镜像加速，并支持后续工作流/服务端热更新。",
                            "Import easycolab_android_config.json to configure dedicated Google Drive channel, HF mirror, and Cloud Hot-Update without rebuilding APK."
                        ),
                        fontSize = 11.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )

                    PortableConfigSectionContent(
                        vm = vm,
                        compact = false,
                        onOpenPasteDialog = { showPortableConfigPasteDialog = true }
                    )
                }
            }
        }

        // 3. Preferences & Basic Auth Security Card
        item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(
                        text = L("偏好与安全设置", "Preferences & Security"),
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold
                    )

                    // Management Password (Basic Auth: easycolab:<adminPassword>)
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            OutlinedTextField(
                                value = vm.adminPassword,
                                onValueChange = { vm.updateAdminPassword(it) },
                                label = { Text(L("管理密码 (Basic Auth · 账号 easycolab)", "Admin Password (User: easycolab)"), maxLines = 1) },
                                visualTransformation = if (showAdminPasswordPlain) VisualTransformation.None else PasswordVisualTransformation(),
                                singleLine = true,
                                modifier = Modifier.weight(1f)
                            )
                            IconButton(onClick = { showAdminPasswordPlain = !showAdminPasswordPlain }) {
                                Icon(
                                    imageVector = if (showAdminPasswordPlain) Icons.Default.VisibilityOff else Icons.Default.Visibility,
                                    contentDescription = "Toggle Password Visibility"
                                )
                            }
                            IconButton(onClick = {
                                vm.copyToClipboard(context, "Admin Password", vm.adminPassword, L("已复制管理密码", "Admin password copied"))
                            }) {
                                Icon(Icons.Default.ContentCopy, contentDescription = "Copy Password")
                            }
                            IconButton(onClick = {
                                vm.regenerateAdminPassword()
                                vm.showToast(L("已重新生成 24 位安全管理密码", "Generated new 24-char admin password"))
                            }) {
                                Icon(Icons.Default.Refresh, contentDescription = "Regenerate Password")
                            }
                        }
                        if (!isValidAdminPassword(vm.adminPassword)) {
                            Text(
                                text = L("提示：管理密码需至少 24 位字母/数字/_/-，唤醒时会自动校验补齐。", "Note: Requires 24+ URL-safe chars (A-Za-z0-9_-)."),
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.error
                            )
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(L("出片自动存入系统相册", "Auto-Save to Android Gallery"), fontSize = 13.sp, fontWeight = FontWeight.Medium)
                            Text(
                                L("视频存入 Movies/EasyColab，图片存入 Pictures/EasyColab", "Videos -> Movies/EasyColab, Images -> Pictures/EasyColab"),
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        Switch(checked = vm.autoSaveToGallery, onCheckedChange = { vm.updateAutoSaveToGallery(it) })
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(L("直播 / 录屏隐私打码模式", "Streamer Privacy Mask"), fontSize = 13.sp, fontWeight = FontWeight.Medium)
                            Text(
                                L("自动隐藏 gradio.live 地址、邮箱与 API Key", "Masks tunnel URL, account email & API key"),
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        Switch(checked = vm.maskServerURL, onCheckedChange = { vm.updateMaskServerURL(it) })
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(L("界面语言 (Language)", "Interface Language"), fontSize = 13.sp, fontWeight = FontWeight.Medium)
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            FilterChip(
                                selected = !LanguageManager.isEN,
                                onClick = { LanguageManager.setLanguage(AppLanguage.ZH, context) },
                                label = { Text("中文") }
                            )
                            FilterChip(
                                selected = LanguageManager.isEN,
                                onClick = { LanguageManager.setLanguage(AppLanguage.EN, context) },
                                label = { Text("English") }
                            )
                        }
                    }

                    OutlinedTextField(
                        value = vm.comfyHFModelRepo,
                        onValueChange = { vm.updateComfyHFModelRepo(it) },
                        label = { Text(L("HF 高速底模仓库 (可选)", "HF Model Mirror Repo (Optional)"), maxLines = 1) },
                        placeholder = { Text("username/easycolab-models") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth()
                    )

                    OutlinedTextField(
                        value = vm.hfToken,
                        onValueChange = { vm.updateHfToken(it) },
                        label = { Text(L("HuggingFace Token (受限仓库可选)", "HuggingFace Token (Optional)"), maxLines = 1) },
                        placeholder = { Text("hf_...") },
                        visualTransformation = PasswordVisualTransformation(),
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth()
                    )
                }
            }
        }

        // 4. Tools & Open-Source Export
        item {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = L("高级配置与便携工具", "Advanced & Portable Tools"),
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold
                    )

                    if (vm.normalizedBaseURL.isNotBlank()) {
                        FilledTonalButton(
                            onClick = { vm.openEmbeddedFullWebPanel() },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Icon(Icons.Default.Web, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(L("打开云端完整面板 (WebView)", "Open Full Cloud Web UI"), maxLines = 1)
                        }
                    }

                    FilledTonalButton(
                        onClick = { vm.shareBundledNotebook(context) },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(Icons.Default.Share, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(L("导出离线 EasyColab_Server.ipynb 脚本", "Export EasyColab_Server.ipynb"), maxLines = 1)
                    }

                    OutlinedButton(
                        onClick = { showCustomOAuthDialog = true },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(Icons.Default.Key, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(
                            text = if (vm.hasCustomOAuth) L("管理自定义 Google OAuth JSON (已启用)", "Custom Google OAuth JSON (Active)")
                            else L("导入自定义 Google OAuth JSON (可选)", "Custom Google OAuth JSON (Optional)"),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }

                    OutlinedButton(
                        onClick = { vm.setOnboardingVisible(true) },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(Icons.AutoMirrored.Filled.HelpOutline, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(L("重新查看 4 步新手引导", "Reopen 4-Step Quick Guide"), maxLines = 1)
                    }
                }
            }
        }
    }

    if (showPortableConfigPasteDialog) {
        PortableConfigPasteDialog(
            vm = vm,
            onDismiss = { showPortableConfigPasteDialog = false }
        )
    }

    if (showCustomOAuthDialog) {
        AlertDialog(
            onDismissRequest = { showCustomOAuthDialog = false },
            title = { Text(L("自定义 Google OAuth 客户端 JSON", "Custom Google OAuth Client JSON")) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = L(
                            "默认无需配置即可直接使用。如需使用自己在 Google Cloud Console 创建的桌面端 client_secret.json，可粘贴于此（留空保存即恢复默认）：",
                            "Built-in OAuth works out of the box. Paste your own Desktop client_secret.json to override, or save empty to restore default:"
                        ),
                        fontSize = 12.sp
                    )
                    OutlinedTextField(
                        value = customOAuthText,
                        onValueChange = { customOAuthText = it },
                        placeholder = { Text("{\"installed\":{\"client_id\":\"...\"}}") },
                        minLines = 4,
                        maxLines = 8,
                        modifier = Modifier.fillMaxWidth()
                    )
                }
            },
            confirmButton = {
                Button(onClick = {
                    vm.saveCustomOAuthConfig(customOAuthText)
                    showCustomOAuthDialog = false
                }) {
                    Text(L("保存", "Save"))
                }
            },
            dismissButton = {
                TextButton(onClick = { showCustomOAuthDialog = false }) {
                    Text(L("取消", "Cancel"))
                }
            }
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun PortableConfigSectionContent(
    vm: StudioViewModel,
    compact: Boolean = false,
    onOpenPasteDialog: () -> Unit
) {
    val context = LocalContext.current
    val openPortableConfigLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        vm.importPortableConfigFromUri(context, uri)
    }

    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        StatusBadgePill(
            label = if (vm.hasDriveDirectChannel) L("Google Drive 独立通道 · 已就绪", "Google Drive · Ready")
            else L("Google Drive 独立通道 · 未配置", "Google Drive · Unset"),
            active = vm.hasDriveDirectChannel
        )
        StatusBadgePill(
            label = if (vm.hasHfMirrorChannel) {
                val repoSuffix = vm.hfMirrorRepoDisplay.takeIf { it.isNotEmpty() }?.let { " ($it)" }.orEmpty()
                L("HF 镜像 · 已就绪$repoSuffix", "HF Mirror · Ready$repoSuffix")
            } else {
                L("HF 镜像 · 未配置", "HF Mirror · Unset")
            },
            active = vm.hasHfMirrorChannel
        )
        if (!compact && vm.effectiveRuntimeVersion.isNotEmpty()) {
            StatusBadgePill(
                label = "Runtime v${vm.effectiveRuntimeVersion}",
                active = vm.effectiveRuntimeSource == "drive_hot_update"
            )
        }
    }

    if (!compact) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(L("开机优先应用 Drive 云端热更新", "Enable Drive Cloud Hot-Update"), fontSize = 13.sp, fontWeight = FontWeight.Medium)
                Text(
                    L("挂载 Drive 后自动校验 SHA-256 并热载新版服务端与工作流清单", "Verifies SHA-256 on boot & loads updated server/manifest"),
                    fontSize = 11.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            Switch(checked = vm.enableDriveHotUpdate, onCheckedChange = { vm.updateEnableDriveHotUpdate(it) })
        }
    }

    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        Button(
            onClick = {
                openPortableConfigLauncher.launch(arrayOf("application/json", "text/plain", "*/*"))
            },
            contentPadding = PaddingValues(horizontal = if (compact) 10.dp else 12.dp, vertical = if (compact) 6.dp else 8.dp)
        ) {
            Icon(Icons.Default.UploadFile, contentDescription = null, modifier = Modifier.size(15.dp))
            Spacer(Modifier.width(4.dp))
            Text(
                if (compact) L("导入 (.json)", "Import (.json)") else L("导入配置文件 (.json)", "Import Config File"),
                fontSize = if (compact) 11.5.sp else 12.sp,
                maxLines = 1,
                softWrap = false
            )
        }
        FilledTonalButton(
            onClick = onOpenPasteDialog,
            contentPadding = PaddingValues(horizontal = if (compact) 10.dp else 12.dp, vertical = if (compact) 6.dp else 8.dp)
        ) {
            Text(
                if (compact) L("粘贴 JSON", "Paste JSON") else L("粘贴配置 JSON", "Paste Config JSON"),
                fontSize = if (compact) 11.5.sp else 12.sp,
                maxLines = 1,
                softWrap = false
            )
        }
        OutlinedButton(
            onClick = { vm.refreshDriveClientManifest(silent = false) },
            enabled = !vm.isRefreshingManifest,
            contentPadding = PaddingValues(horizontal = if (compact) 9.dp else 12.dp, vertical = if (compact) 6.dp else 8.dp)
        ) {
            Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(14.dp))
            Spacer(Modifier.width(3.dp))
            Text(
                if (vm.isRefreshingManifest) L("同步中...", "Syncing...") else L("同步清单", "Sync Manifest"),
                fontSize = if (compact) 11.5.sp else 12.sp,
                maxLines = 1,
                softWrap = false
            )
        }
        if (!compact && (vm.hasDriveDirectChannel || vm.hasHfMirrorChannel)) {
            OutlinedButton(
                onClick = { vm.clearPortableDriveAndHfConfig() },
                colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)
            ) {
                Text(L("清除配置", "Clear"), fontSize = 12.sp, maxLines = 1, softWrap = false)
            }
        }
    }
}

@Composable
internal fun PortableConfigPasteDialog(
    vm: StudioViewModel,
    onDismiss: () -> Unit
) {
    var portableConfigPasteText by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(L("粘贴 easycolab_android_config.json", "Paste Portable Config JSON")) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = L(
                        "粘贴由 scripts/export_android_config.py 生成的 JSON 内容：",
                        "Paste the JSON generated by scripts/export_android_config.py:"
                    ),
                    fontSize = 12.sp
                )
                OutlinedTextField(
                    value = portableConfigPasteText,
                    onValueChange = { portableConfigPasteText = it },
                    placeholder = { Text("{\"schema_version\":1,\"rclone_conf\":\"...\"}") },
                    minLines = 5,
                    maxLines = 10,
                    modifier = Modifier.fillMaxWidth()
                )
            }
        },
        confirmButton = {
            Button(
                onClick = {
                    vm.importPortableConfigText(portableConfigPasteText)
                    onDismiss()
                },
                enabled = portableConfigPasteText.isNotBlank()
            ) {
                Text(L("导入并生效", "Import"))
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text(L("取消", "Cancel"))
            }
        }
    )
}

@Composable
internal fun StatusBadgePill(
    label: String,
    active: Boolean
) {
    Surface(
        shape = CircleShape,
        color = if (active) Color(0xFF10B981).copy(alpha = 0.14f) else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.7f)
    ) {
        Text(
            text = label,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            color = if (active) Color(0xFF059669) else MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp)
        )
    }
}
