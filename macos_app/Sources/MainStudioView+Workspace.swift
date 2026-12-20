import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - MainStudioView 扩展：主工作区、ComfyUI 节点工作台、API 协议网关与流式对话/媒体预览

extension MainStudioView {
    // MARK: - 右侧主工作区

    func workspacePanel(palette: StudioPalette) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                // 1. 顶部模型概览与醒目卡片模式切换栏
                modeSwitcherHeader(palette: palette)

                if vm.activeModelSpec.modality == .comfyUI {
                    comfyUIWorkspaceSection(palette: palette)
                } else if vm.taskModeId == "api" {
                    // API 协议网关专属面板（OpenAI + Anthropic 双协议配置与一键复制）
                    apiGatewaySection(palette: palette)
                } else {
                    // 2. 参考图上传区（在首尾帧、图生视频、指令修图、视觉理解模式下自动展开）
                    if ["fl2va", "i2v", "i2i_edit", "vlm"].contains(vm.taskModeId) {
                        referenceImageSection
                    }

                    // 3. 提示词与输入工作台
                    promptComposerSection(palette: palette)

                    // 4. 生成主按钮与状态条
                    generateActionSection

                    // 5. 自适应预览区（大模型流式对话区 或 视频/图像播放器 + 历史库）
                    if vm.activeModelSpec.modality == .llmVLM {
                        llmConversationCard(palette: palette)
                    } else {
                        HStack(alignment: .top, spacing: 14) {
                            mediaPreviewCard
                            mediaHistoryCard.frame(width: 242)
                        }
                    }
                }
            }
            .padding(20)
            .frame(maxWidth: 1180)
            .frame(maxWidth: .infinity)
        }
        .compatScrollIndicatorMargins(.vertical, 6)
    }

    // MARK: - ComfyUI 云端节点视频工作台与 Google Drive 软链持久化面板

    func comfyAllInOnePrewarmSelectorSection(palette: StudioPalette) -> some View {
        let groupSpecs: [(id: String, label: String)] = [
            ("qwen21", "Qwen 2.1"),
            ("sdxl", "SDXL"),
            ("h3_image", L("H3 图像", "H3 Image")),
            ("h3_video", L("H3 视频", "H3 Video"))
        ]
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 7) {
                Text(L("预热模型", "Prewarm"))
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(.secondary)
                    .fixedSize()

                ForEach(groupSpecs, id: \.id) { item in
                    let isSelected = vm.allInOnePrewarmGroups.contains(item.id)
                    Button {
                        vm.toggleAllInOnePrewarmGroup(item.id)
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                                .font(.system(size: 10.5, weight: .semibold))
                            Text(item.label)
                                .font(.system(size: 11.5, weight: isSelected ? .semibold : .medium))
                        }
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .foregroundStyle(isSelected ? Color.accentColor : Color.secondary)
                        .background(
                            Capsule().fill(isSelected ? Color.accentColor.opacity(0.14) : palette.inputFill)
                        )
                        .overlay(
                            Capsule().strokeBorder(isSelected ? Color.accentColor.opacity(0.55) : palette.cardBorder, lineWidth: 0.8)
                        )
                    }
                    .buttonStyle(.plain)
                    .fixedSize()
                }

                Spacer(minLength: 6)

                if vm.isConnected && !vm.isComfyWorkspaceSwitching && (vm.comfyRunning || vm.comfyStarting) {
                    Button {
                        Task { await vm.triggerRemoteComfyPrewarmNow() }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.isTriggeringComfyPrewarm {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "bolt.fill")
                            }
                            Text(L("立即预热所选", "Prewarm Selected"))
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .fixedSize()
                    .disabled(vm.isTriggeringComfyPrewarm || vm.comfyPrewarmState == "warming" || vm.isComfyWorkspaceSwitching)

                    Button {
                        Task { await vm.freeRemoteComfyUIVRAM() }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.isFreeingComfyVRAM {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "memorychip")
                            }
                            Text(L("释放显存", "Free VRAM"))
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .fixedSize()
                    .disabled(!vm.comfyRunning || vm.isFreeingComfyVRAM || vm.isComfyWorkspaceSwitching)
                }
            }

            Text(L("首次默认画布：", "Default Canvas: ") + vm.allInOneDefaultWorkflowPreview)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(palette.inputFill.opacity(0.65)))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(palette.cardBorder, lineWidth: 0.7))
    }

    @ViewBuilder
    func comfyProfileWorkspaceCard(palette: StudioPalette) -> some View {
        let normalized = StudioViewModel.normalizeComfyWorkspaceProfile(vm.comfyWorkspaceProfile)
        switch normalized {
        case "simpai":
            comfySimpAIWorkspaceNoteCard(palette: palette)
        case "allinone":
            comfyAllInOneWorkspaceNoteCard(palette: palette)
        case "h3":
            comfyH3WorkspaceNoteCard(palette: palette)
        case "qwen21":
            comfyQwen21WorkspaceNoteCard(palette: palette)
        case "sdxl":
            comfySDXLWorkspaceNoteCard(palette: palette)
        default:
            comfyDedicatedWorkspaceNoteCard(
                title: L("自定义工作区 · \(normalized)", "Custom Workspace · \(normalized)"),
                subtitle: L("来自云端配置清单的独立工作区，使用专属持久化目录与节点环境", "Dynamic workspace profile from cloud manifest with isolated persistence root"),
                badge: normalized,
                primaryText: L("持久化目录：\(vm.comfyPersistRoot)", "Persistence root: \(vm.comfyPersistRoot)"),
                secondaryText: L("切换其他内置工作区不会影响此工作区的模型与自定义节点。", "Switching to built-in workspaces will not overwrite this profile's models or nodes."),
                palette: palette
            )
        }
    }

    func comfyWorkspaceProfileDisplayName(_ profile: String) -> String {
        let normalized = StudioViewModel.normalizeComfyWorkspaceProfile(profile)
        switch normalized {
        case "simpai":
            return L("SimpAI 全能工作台", "SimpAI Studio")
        case "allinone":
            return L("全能整合", "All-in-One")
        case "h3":
            return "MiniMax H3"
        case "qwen21":
            return "Qwen 2.1"
        case "sdxl":
            return L("SDXL 工作区", "SDXL Workspace")
        default:
            return normalized
        }
    }

    @ViewBuilder
    func comfyUIWorkspaceSection(palette: StudioPalette) -> some View {
        if vm.taskModeId == "comfy_assets" {
            comfyWeightDownloaderCard(palette: palette)
            comfyQuickFoldersCard(palette: palette, defaultExpandRecentOutputs: true)
        } else {
            comfyCanvasHeroCard(palette: palette)
            comfyQuickFoldersCard(palette: palette, defaultExpandRecentOutputs: false)
        }
    }

    func comfyQuickFoldersCard(palette: StudioPalette, defaultExpandRecentOutputs: Bool = false) -> some View {
        let ready = vm.isConnected && !vm.normalizedBaseURL.isEmpty
        let tiles: [(id: String, zh: String, en: String, subZh: String, subEn: String, icon: String, color: Color)] = [
            ("output", "输出目录", "Output", "已生成原图/视频直看直下", "Generated outputs direct view", "photo.on.rectangle.angled", .blue),
            ("temp", "临时预览", "Temp", "预览草图与中间结果", "Temp preview images", "bolt.horizontal.circle", .orange),
            ("input", "输入目录", "Input", "拖入上传参考图/垫图", "Drag & upload input images", "square.and.arrow.down", .teal),
            ("checkpoints", "checkpoints 模型", "Checkpoints", "底模与大模型文件", "Base model weights", "shippingbox", .yellow),
            ("loras", "lora 模型目录", "LoRAs", "LoRA 与微调权重", "LoRA weights", "sparkles", .purple),
            ("comfy_root", "ComfyUI 主目录", "ComfyUI Root", "节点、配置与完整工作目录", "Full ComfyUI workspace", "folder.fill", .indigo)
        ]
        let extraPills: [(id: String, zh: String, en: String, icon: String)] = [
            ("workflows", "工作流目录", "Workflows", "point.3.connected.trianglepath.dotted"),
            ("diffusion_models", "diffusion_models", "Diffusion Models", "cpu"),
            ("drive", "云盘持久化", "Drive Storage", "externaldrive.badge.icloud")
        ]

        return WorkspaceCard(
            title: L("快速文件夹（云端直达）", "Quick Folders (Cloud Direct)"),
            subtitle: L(
                "直接读取云端磁盘里的真实文件，不经过 Image Gallery 缓存；点击任意目录即可在浏览器免密打开缩略图、预览大图、单张/打包下载或拖拽上传",
                "Reads real cloud disk files directly (bypassing Image Gallery cache) with auto-auth preview, original download & drag-upload"
            ),
            icon: "folder.badge.gearshape",
            trailing: AnyView(
                HStack(spacing: 6) {
                    StatusDot(color: ready ? .green : .secondary.opacity(0.45))
                    Text(ready ? L("随时可用", "Ready") : L("等待连接实例", "Connect GPU First"))
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(ready ? Color.green : .secondary)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(Capsule().fill(Color.primary.opacity(0.06)))
            )
        ) {
            VStack(alignment: .leading, spacing: 10) {
                LazyVGrid(
                    columns: Array(repeating: GridItem(.flexible(), spacing: 10), count: 3),
                    spacing: 10
                ) {
                    ForEach(tiles, id: \.id) { tile in
                        Button {
                            vm.openQuickFolderInBrowser(tile.id)
                        } label: {
                            HStack(spacing: 10) {
                                RoundedRectangle(cornerRadius: 8)
                                    .fill(tile.color.opacity(0.14))
                                    .frame(width: 34, height: 34)
                                    .overlay(
                                        Image(systemName: tile.icon)
                                            .font(.system(size: 15, weight: .semibold))
                                            .foregroundStyle(tile.color)
                                    )
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(L(tile.zh, tile.en))
                                        .font(.system(size: 12.5, weight: .semibold))
                                        .foregroundStyle(.primary)
                                        .lineLimit(1)
                                    Text(L(tile.subZh, tile.subEn))
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer(minLength: 0)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 9)
                            .background(
                                RoundedRectangle(cornerRadius: 10)
                                    .fill(Color.primary.opacity(0.035))
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 10)
                                    .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                            )
                        }
                        .buttonStyle(.plain)
                        .disabled(!ready)
                        .opacity(ready ? 1.0 : 0.55)
                    }
                }

                HStack(spacing: 8) {
                    Text(L("更多目录：", "More:"))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                    ForEach(extraPills, id: \.id) { pill in
                        Button {
                            vm.openQuickFolderInBrowser(pill.id)
                        } label: {
                            Label(L(pill.zh, pill.en), systemImage: pill.icon)
                                .font(.system(size: 11, weight: .medium))
                                .padding(.horizontal, 9)
                                .padding(.vertical, 4)
                                .background(Capsule().fill(Color.primary.opacity(0.05)))
                        }
                        .buttonStyle(.plain)
                        .disabled(!ready)
                    }
                    Spacer()
                }

                Divider()
                    .opacity(0.6)

                QuickFoldersRecentOutputsDrawer(
                    vm: vm,
                    palette: palette,
                    defaultExpanded: defaultExpandRecentOutputs
                )
            }
        }
    }

    func comfyCanvasHeroCard(palette: StudioPalette) -> some View {
        let comfyStatusLower = vm.displayComfyStatusMessage.lowercased()
        let comfyStatusHasError = comfyStatusLower.contains("失败") || comfyStatusLower.contains("错误")
            || comfyStatusLower.contains("failed") || comfyStatusLower.contains("error")
            || comfyStatusLower.contains("无效") || comfyStatusLower.contains("invalid")
        let tunnelWaiting = vm.comfyRunning && vm.comfyPublicURL.isEmpty && !vm.sshForwardActive

        return WorkspaceCard(
            title: L("云端 ComfyUI 全屏节点画布", "Cloud ComfyUI Fullscreen Node Canvas"),
            subtitle: L(
                "预装 ComfyUI + ComfyUI-Manager + VideoHelperSuite，自动复用 EasyColab 的多卡保活、显存/内存/磁盘折线监控与自动休眠",
                "Preinstalled with ComfyUI + ComfyUI-Manager + VideoHelperSuite, sharing EasyColab's multi-GPU keep-alive, live VRAM/RAM/Disk telemetry & idle auto-sleep"
            ),
            icon: "point.3.connected.trianglepath.dotted",
            trailing: AnyView(
                HStack(spacing: 6) {
                    StatusDot(color: vm.isComfyWorkspaceSwitching
                              ? .orange
                              : (vm.comfyRunning
                                 ? (tunnelWaiting ? .orange : .green)
                                 : (vm.comfyStarting ? .orange : .secondary.opacity(0.45))))
                    Text(vm.isComfyWorkspaceSwitching
                         ? L("正在切换工作区...", "Switching Workspace...")
                         : (vm.comfyRunning
                            ? (tunnelWaiting
                               ? L("在线 · 等待隧道", "Running · Tunnel Waiting")
                               : (vm.comfyQueueRunning > 0
                                  ? L("队列渲染中 (\(vm.comfyQueueRunning) 运行 / \(vm.comfyQueuePending) 排队)",
                                      "Rendering (\(vm.comfyQueueRunning) active / \(vm.comfyQueuePending) queued)")
                                  : L("画布在线待命", "Canvas Ready")))
                            : (vm.comfyStarting ? L("正在部署启动...", "Starting...") : L("未启动", "Stopped"))))
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(
                            !vm.isComfyWorkspaceSwitching && vm.comfyRunning && !tunnelWaiting
                                ? Color.green
                                : ((vm.isComfyWorkspaceSwitching || tunnelWaiting || vm.comfyStarting) ? Color.orange : .secondary)
                        )
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(Capsule().fill(Color.primary.opacity(0.06)))
            )
        ) {
            VStack(alignment: .leading, spacing: 12) {
                if vm.activeSelectedSession != nil || vm.localCanvasProxyPort != nil {
                    HStack(spacing: 8) {
                        if let session = vm.activeSelectedSession {
                            HStack(spacing: 5) {
                                Image(systemName: "cpu")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(Color.accentColor)
                                Text(L("当前操作实例：", "Active Instance:"))
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(.secondary)
                                Text("\(session.resolvedDisplayName) (#\(session.shortTag))")
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(.primary)
                                    .lineLimit(1)
                            }
                        }

                        Spacer(minLength: 4)

                        if vm.isSimpAIProfileSelected {
                            HStack(spacing: 5) {
                                Image(systemName: vm.sshForwardActive ? "bolt.shield.fill" : "lock.shield.fill")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(Color.green)
                                if vm.sshForwardActive {
                                    Text(L("私密 SSH 直连 · 127.0.0.1:\(vm.sshMainDisplayPort) / \(vm.sshComfyDisplayPort)", "Private SSH Direct · 127.0.0.1:\(vm.sshMainDisplayPort) / \(vm.sshComfyDisplayPort)"))
                                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(.primary)
                                        .lineLimit(1)
                                        .textSelection(.enabled)
                                } else if let mainPort = vm.simpaiMainProxyPort {
                                    let comfyStr = vm.simpaiComfyProxyPort.map { " / :\($0)" } ?? ""
                                    Text(L("本地加密反代 · 127.0.0.1:\(mainPort)\(comfyStr)", "Encrypted Local Proxy · 127.0.0.1:\(mainPort)\(comfyStr)"))
                                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(.primary)
                                        .lineLimit(1)
                                        .textSelection(.enabled)
                                } else {
                                    Text(L("本地加密反代待命", "Encrypted Local Proxy Standby"))
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundStyle(.secondary)
                                }
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Capsule().fill(Color.green.opacity(0.10)))
                            .help(vm.sshForwardActive
                                  ? L("当前通过本机到 Colab 的私密 SSH 加密通道直连（无密码弹窗、不经公网隧道限速）",
                                      "Connected directly over private SSH port forwarding (no password prompt, no public tunnel limits)")
                                  : L("当前通过本机 127.0.0.1 加密反代访问公网隧道，已自动注入密码与防跨站保护",
                                      "Accessing via 127.0.0.1 encrypted local proxy with auto-auth and origin protection"))
                        } else if let port = vm.localCanvasProxyPort {
                            HStack(spacing: 5) {
                                Image(systemName: "network")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(Color.green)
                                Text(L("本机画布代理 127.0.0.1:\(port)", "Local Canvas Proxy 127.0.0.1:\(port)"))
                                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                    .foregroundStyle(.primary)
                                    .lineLimit(1)
                                    .textSelection(.enabled)
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Capsule().fill(Color.green.opacity(0.10)))
                            .help(L(
                                "与浏览器标签页地址栏 http://127.0.0.1:\(port)/ 一一对应，多卡并发时可一眼区分",
                                "Matches browser tab http://127.0.0.1:\(port)/ so you can distinguish multi-GPU tabs at a glance"
                            ))
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 8).fill(palette.inputFill))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(palette.cardBorder, lineWidth: 0.6))
                }
                HStack(spacing: 10) {
                    Text(L("独立工作区", "Workspace"))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(.secondary)
                    let activeWorkspaceTag = StudioViewModel.normalizeComfyWorkspaceProfile(vm.comfyWorkspaceProfile)
                    Picker(
                        "",
                        selection: Binding(
                            get: { activeWorkspaceTag },
                            set: { newProf in
                                guard !vm.isComfyWorkspaceSwitching else { return }
                                let normalized = StudioViewModel.normalizeComfyWorkspaceProfile(newProf)
                                guard normalized != StudioViewModel.normalizeComfyWorkspaceProfile(vm.comfyWorkspaceProfile) else { return }
                                if vm.comfyRunning || vm.comfyStarting {
                                    pendingProfileSwitchTarget = normalized
                                    showProfileSwitchConfirm = true
                                } else {
                                    Task { await vm.switchComfyWorkspaceProfile(normalized) }
                                }
                            }
                        )
                    ) {
                        Text(L("SimpAI 全能工作台", "SimpAI Studio")).tag("simpai")
                        Text(L("全能整合", "All-in-One")).tag("allinone")
                        Text(L("SDXL 工作区", "SDXL Workspace")).tag("sdxl")
                        Text("MiniMax H3").tag("h3")
                        Text("Qwen 2.1").tag("qwen21")
                        if !StudioViewModel.builtInComfyWorkspaceProfiles.contains(activeWorkspaceTag) {
                            Text(comfyWorkspaceProfileDisplayName(activeWorkspaceTag)).tag(activeWorkspaceTag)
                        }
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(maxWidth: 680)
                    .disabled(vm.isComfyWorkspaceSwitching)
                    if vm.isComfyWorkspaceSwitching {
                        ProgressView()
                            .controlSize(.mini)
                    }
                    Spacer()
                }

                HStack(spacing: 16) {
                    Toggle(isOn: $vm.autoStartComfyOnWake) {
                        Text(vm.isSimpAIProfileSelected
                             ? L("开机自动启动 SimpAI 工作台", "Auto-start SimpAI Studio on wake")
                             : L("开机自动启动 ComfyUI", "Auto-start ComfyUI on wake"))
                            .font(.system(size: 12))
                    }
                    .toggleStyle(.checkbox)
                    .help(L(
                        "开启后：仅在选中 ComfyUI 工作台时，点击唤醒实例会在后台自动启动所选工作区（选中其他大模型时不会抢占）",
                        "When enabled: waking an instance auto-starts the selected studio workspace only when ComfyUI Studio is active"
                    ))

                    Toggle(isOn: $vm.prewarmComfyModelsOnStart) {
                        Text(L("启动时预热主模型", "Prewarm primary models on start"))
                            .font(.system(size: 12))
                    }
                    .toggleStyle(.checkbox)
                    .help(L(
                        "开启后：无论是开机自启还是手动启动 ComfyUI，都会同步将当前工作区主模型预读到 RAMDisk / 本地高速盘，首图秒进显存",
                        "When enabled: prewarms primary models into RAMDisk / local SSD whenever ComfyUI starts (on wake or manually)"
                    ))
                    Spacer(minLength: 0)
                }

                if StudioViewModel.normalizeComfyWorkspaceProfile(vm.comfyWorkspaceProfile) == "allinone" {
                    comfyAllInOnePrewarmSelectorSection(palette: palette)
                }

                if !vm.comfyPrewarmMessage.isEmpty {
                    HStack(spacing: 6) {
                        if vm.comfyPrewarmState == "warming" {
                            ProgressView()
                                .controlSize(.mini)
                        }
                        Text(stripEmoji(localizeServerText(vm.comfyPrewarmMessage)))
                            .font(.system(size: 11.5))
                            .foregroundStyle(
                                vm.comfyPrewarmState == "done"
                                    ? Color.green
                                    : (vm.comfyPrewarmState == "warming" || vm.comfyPrewarmState == "error" ? Color.orange : .secondary)
                            )
                    }
                }

                HStack(spacing: 8) {
                    Text(L("HF 高速底模仓库", "HF Fast Repo"))
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                    TextField("username/easycolab-models", text: $vm.comfyHFModelRepo)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.small)
                        .font(.system(size: 11, design: .monospaced))
                        .frame(maxWidth: 220)

                    Text("HF Token")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                    SecureField(
                        vm.localConfigHasHFToken
                            ? L("已读取本机配置（可覆盖）", "Local config loaded (override)")
                            : L("可选 hf_... (自动保存)", "Optional hf_..."),
                        text: $vm.hfToken
                    )
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
                    .font(.system(size: 11, design: .monospaced))
                    .frame(maxWidth: 165)

                    Text(vm.hfTokenPillTitle)
                        .font(.system(size: 10.5, weight: .medium))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(
                            vm.hasEffectiveHFToken
                                ? Color.green.opacity(0.15)
                                : Color.secondary.opacity(0.12)
                        )
                        .foregroundStyle(
                            vm.hasEffectiveHFToken
                                ? Color.green
                                : Color.secondary
                        )
                        .clipShape(Capsule())
                        .help(L(
                            "支持在此处直接输入 HF Token，或由 ~/.config/easycolab/hf_mirror.json / ~/.cache/huggingface/token 自动读取",
                            "Enter your HF Token right here, or load automatically from ~/.config/easycolab/hf_mirror.json or ~/.cache/huggingface/token"
                        ))
                    Spacer(minLength: 0)
                }
                .onAppear {
                    vm.refreshLocalHFTokenDetection()
                }

                if vm.isSimpAIProfileSelected {
                    VStack(alignment: .leading, spacing: 8) {
                        if !vm.isComfyWorkspaceSwitching && vm.comfyRunning && (!vm.comfyPublicURL.isEmpty || vm.sshForwardActive) {
                            HStack(spacing: 10) {
                                Button {
                                    vm.openSimpAIMainInBrowser()
                                } label: {
                                    HStack(spacing: 6) {
                                        if vm.openingBrowserServiceKey == "simpai_main" {
                                            ProgressView().controlSize(.small)
                                        } else {
                                            Image(systemName: "sparkles.rectangle.stack.fill")
                                        }
                                        Text(L("打开 SimpAI 主界面", "Open SimpAI Main UI"))
                                            .font(.headline)
                                    }
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 8)
                                }
                                .buttonStyle(.borderedProminent)
                                .controlSize(.large)
                                .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching || vm.openingBrowserServiceKey == "simpai_main")

                                Button {
                                    vm.openSimpAICanvasInBrowser()
                                } label: {
                                    HStack(spacing: 6) {
                                        if vm.openingBrowserServiceKey == "simpai_canvas" {
                                            ProgressView().controlSize(.small)
                                        } else {
                                            Image(systemName: "rectangle.3.group.fill")
                                        }
                                        Text(L("打开无限画布", "Open Infinite Canvas"))
                                            .font(.headline)
                                    }
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 8)
                                }
                                .buttonStyle(.borderedProminent)
                                .tint(.indigo)
                                .controlSize(.large)
                                .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching || vm.openingBrowserServiceKey == "simpai_canvas")

                                Button {
                                    vm.openSimpAIEmbeddedComfyInBrowser()
                                } label: {
                                    HStack(spacing: 6) {
                                        if vm.openingBrowserServiceKey == "simpai_comfy" {
                                            ProgressView().controlSize(.small)
                                        } else {
                                            Image(systemName: "point.3.connected.trianglepath.dotted")
                                        }
                                        Text(L("打开内置 ComfyUI", "Open Embedded ComfyUI"))
                                            .font(.headline)
                                    }
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 8)
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.large)
                                .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching || !vm.isSimpAIEmbeddedComfyReady || vm.openingBrowserServiceKey == "simpai_comfy")
                                .help(L(
                                    "与 SimpAI 主界面同时运行在同一实例上，已融合 All-in-One 全套节点与 89 份工作流",
                                    "Runs simultaneously alongside SimpAI Main UI with merged All-in-One nodes & 89 workflows"
                                ))
                            }

                            HStack(spacing: 8) {
                                Button {
                                    Task { await vm.toggleForgeNeo() }
                                } label: {
                                    HStack(spacing: 5) {
                                        if vm.forgeNeoStarting || vm.isTogglingForgeNeo {
                                            ProgressView().controlSize(.mini)
                                        } else {
                                            Image(systemName: vm.forgeNeoRunning ? "stop.circle.fill" : "flame.fill")
                                        }
                                        Text(
                                            vm.forgeNeoStarting
                                            ? L("正在启动 Forge Neo...", "Starting Forge Neo...")
                                            : (vm.forgeNeoRunning
                                               ? L("停止 Forge Neo", "Stop Forge Neo")
                                               : L("启动 Forge Neo", "Start Forge Neo"))
                                        )
                                    }
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                                .disabled(!vm.isConnected || vm.isTogglingForgeNeo || vm.isComfyWorkspaceSwitching)

                                if vm.forgeNeoRunning && !vm.isComfyWorkspaceSwitching && (!vm.forgeNeoURL.isEmpty || (vm.sshForwardActive && vm.sshForwardPorts["forge_neo"] != nil)) {
                                    Button {
                                        vm.openForgeNeoInBrowser()
                                    } label: {
                                        HStack(spacing: 4) {
                                            if vm.openingBrowserServiceKey == "forge_neo" {
                                                ProgressView().controlSize(.mini)
                                            } else {
                                                Image(systemName: "safari.fill")
                                            }
                                            Text(L("打开 Forge Neo", "Open Forge Neo"))
                                        }
                                    }
                                    .buttonStyle(.borderedProminent)
                                    .tint(.teal)
                                    .controlSize(.small)
                                    .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching || vm.openingBrowserServiceKey == "forge_neo")
                                }

                                Button {
                                    Task { await vm.freeRemoteComfyUIVRAM() }
                                } label: {
                                    HStack(spacing: 4) {
                                        if vm.isFreeingComfyVRAM {
                                            ProgressView().controlSize(.mini)
                                        } else {
                                            Image(systemName: "memorychip")
                                        }
                                        Text(L("释放显存", "Free VRAM"))
                                    }
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                                .disabled(!vm.isConnected || !vm.comfyRunning || vm.isFreeingComfyVRAM || vm.isComfyWorkspaceSwitching)

                                Button {
                                    Task { await vm.syncSimpAIStateNow() }
                                } label: {
                                    HStack(spacing: 4) {
                                        if vm.isSyncingSimpAIState {
                                            ProgressView().controlSize(.mini)
                                        } else {
                                            Image(systemName: "icloud.and.arrow.up")
                                        }
                                        Text(L("立即同步云盘状态", "Sync Drive State"))
                                    }
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                                .disabled(!vm.isConnected || vm.isSyncingSimpAIState || vm.isComfyWorkspaceSwitching)

                                Spacer(minLength: 4)

                                Button {
                                    Task { await vm.startRemoteComfyUI(forceRestart: true, autoOpenBrowser: false) }
                                } label: {
                                    Label(L("重启生效", "Restart"), systemImage: "arrow.clockwise")
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                                .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)

                                Button {
                                    Task { await vm.stopRemoteComfyUI() }
                                } label: {
                                    Label(L("停止", "Stop"), systemImage: "stop.fill")
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                                .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                            }

                            if vm.forgeNeoRunning || vm.forgeNeoStarting || !vm.forgeNeoStatus.isEmpty {
                                HStack(spacing: 6) {
                                    StatusDot(color: vm.forgeNeoRunning ? .green : (vm.forgeNeoStarting ? .orange : .secondary.opacity(0.5)))
                                    Text(
                                        !vm.forgeNeoStatus.isEmpty
                                        ? stripEmoji(localizeServerText(vm.forgeNeoStatus))
                                        : (vm.forgeNeoRunning
                                           ? L("Forge Neo 已在线（共享 SDXL 与 LoRA 模型库）", "Forge Neo online (sharing SDXL & LoRA library)")
                                           : L("正在启动 Forge Neo...", "Starting Forge Neo..."))
                                    )
                                    .font(.system(size: 11))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                                    Spacer(minLength: 0)
                                }
                            }
                        } else if !vm.isComfyWorkspaceSwitching && vm.comfyRunning && vm.comfyPublicURL.isEmpty {
                            HStack(spacing: 10) {
                                Button {
                                    Task { await vm.startRemoteComfyUI(forceRestart: true, autoOpenBrowser: true) }
                                } label: {
                                    HStack(spacing: 8) {
                                        Image(systemName: "arrow.triangle.2.circlepath")
                                        Text(L("隧道重连中 · 点击重建 SimpAI 访问通道", "Tunnel Reconnecting · Click to Rebuild SimpAI Links"))
                                            .font(.headline)
                                    }
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 8)
                                }
                                .buttonStyle(.borderedProminent)
                                .controlSize(.large)
                                .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)

                                Button {
                                    Task { await vm.stopRemoteComfyUI() }
                                } label: {
                                    Label(L("停止", "Stop"), systemImage: "stop.fill")
                                        .padding(.vertical, 8)
                                }
                                .controlSize(.large)
                                .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                            }
                        } else {
                            Button {
                                Task { await vm.startRemoteComfyUI(forceRestart: false, autoOpenBrowser: true) }
                            } label: {
                                HStack(spacing: 8) {
                                    if vm.comfyStarting || vm.isComfyWorkspaceSwitching {
                                        ProgressView().controlSize(.small)
                                    } else {
                                        Image(systemName: "bolt.circle.fill")
                                    }
                                    Text(vm.isComfyWorkspaceSwitching
                                         ? L("正在安全停止旧工作区并切换至 SimpAI 工作台...",
                                             "Safely stopping previous workspace & switching to SimpAI Studio...")
                                         : (vm.comfyStarting
                                            ? L("正在部署 SimpAI 全能工作台并恢复云盘状态与模型...",
                                                "Deploying SimpAI Studio & restoring Drive state and shared models...")
                                            : (vm.isConnected
                                               ? L("一键拉起 SimpAI 全能工作台（主界面 + 无限画布 + 内置 ComfyUI）",
                                                   "Deploy & Start SimpAI Studio (Main UI + Infinite Canvas + Embedded ComfyUI)")
                                               : L("请先在左侧唤醒或连接 GPU 实例", "Wake or connect a GPU instance on the left first"))))
                                        .font(.headline)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.large)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                        }
                    }
                } else {
                    HStack(spacing: 10) {
                        if !vm.isComfyWorkspaceSwitching && vm.comfyRunning && !vm.comfyPublicURL.isEmpty {
                            Button {
                                vm.openComfyUIInBrowser()
                            } label: {
                                HStack(spacing: 7) {
                                    if vm.openingBrowserServiceKey == "comfy_main" {
                                        ProgressView().controlSize(.small)
                                    } else {
                                        Image(systemName: "safari.fill")
                                    }
                                    Text(L("在浏览器打开全屏节点画布", "Open Fullscreen Canvas in Browser"))
                                        .font(.headline)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.large)
                            .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching || vm.openingBrowserServiceKey == "comfy_main")

                            Button {
                                copyToPasteboard(
                                    vm.comfyPublicURL,
                                    tip: L("已复制 ComfyUI 公网画布地址到剪贴板", "Copied ComfyUI public canvas URL to clipboard")
                                )
                            } label: {
                                Label(L("复制画布链接", "Copy Canvas URL"), systemImage: "doc.on.doc")
                                    .padding(.vertical, 8)
                            }
                            .controlSize(.large)
                            .disabled(vm.isComfyWorkspaceSwitching)

                            Button {
                                Task { await vm.startRemoteComfyUI(forceRestart: true, autoOpenBrowser: false) }
                            } label: {
                                Label(L("重启生效", "Restart"), systemImage: "arrow.clockwise")
                                    .padding(.vertical, 8)
                            }
                            .controlSize(.large)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                            .help(L(
                                "在 Manager 安装新自定义节点后可点击一键重启并自动持久化至云盘",
                                "Restart ComfyUI after installing custom nodes in Manager and auto-sync to Google Drive"
                            ))
                        } else if !vm.isComfyWorkspaceSwitching && vm.comfyRunning && vm.comfyPublicURL.isEmpty {
                            Button {
                                Task { await vm.startRemoteComfyUI(forceRestart: true, autoOpenBrowser: true) }
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: "arrow.triangle.2.circlepath")
                                    Text(L("隧道重连中 · 点击重建公网画布链接", "Tunnel Reconnecting · Click to Rebuild Canvas URL"))
                                        .font(.headline)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.large)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)

                            Button {
                                Task { await vm.stopRemoteComfyUI() }
                            } label: {
                                Label(L("停止画布", "Stop"), systemImage: "stop.fill")
                                    .padding(.vertical, 8)
                            }
                            .controlSize(.large)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                        } else {
                            Button {
                                Task { await vm.startRemoteComfyUI(forceRestart: false, autoOpenBrowser: true) }
                            } label: {
                                HStack(spacing: 8) {
                                    if vm.comfyStarting || vm.isComfyWorkspaceSwitching {
                                        ProgressView().controlSize(.small)
                                    } else {
                                        Image(systemName: "bolt.circle.fill")
                                    }
                                    Text(vm.isComfyWorkspaceSwitching
                                         ? L("正在安全停止旧工作区并切换工作区...",
                                             "Safely stopping previous workspace & switching...")
                                         : (vm.comfyStarting
                                            ? L("正在部署云端 ComfyUI 并恢复 Google Drive 软链与节点...",
                                                "Deploying Cloud ComfyUI & restoring Google Drive symlinks and custom nodes...")
                                            : (vm.isConnected
                                               ? L("一键拉起云端 ComfyUI 并在浏览器打开全屏画布", "Deploy & Open Fullscreen Cloud ComfyUI Canvas")
                                               : L("请先在左侧唤醒或连接 GPU 实例", "Wake or connect a GPU instance on the left first"))))
                                        .font(.headline)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.large)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                        }
                    }
                }

                if vm.isConnected {
                    HStack(spacing: 8) {
                        Label(L("画布登录凭据", "Canvas Login"), systemImage: "lock.shield")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(.secondary)

                        Text(L("账号: easycolab", "User: easycolab"))
                            .font(.system(size: 11, weight: .medium, design: .monospaced))
                            .foregroundStyle(.primary.opacity(0.88))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Capsule().fill(Color.primary.opacity(0.06)))
                            .textSelection(.enabled)

                        Button {
                            guard !vm.adminPassword.isEmpty else { return }
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(vm.adminPassword, forType: .string)
                            copiedWorkspacePasswordFeedback = true
                            Task { @MainActor in
                                try? await Task.sleep(nanoseconds: 2_000_000_000)
                                copiedWorkspacePasswordFeedback = false
                            }
                        } label: {
                            if copiedWorkspacePasswordFeedback {
                                Label(L("已复制", "Copied"), systemImage: "checkmark")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(.green)
                            } else {
                                Label(L("复制密码", "Copy Password"), systemImage: "key.fill")
                                    .font(.system(size: 11, weight: .medium))
                            }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(vm.adminPassword.isEmpty)
                        .help(L(
                            "复制管理密码到剪贴板（在其他设备打开公网画布链接时使用；本机点「打开画布」已自动免密）",
                            "Copy management password to clipboard for other devices (not needed when opening from this Mac)"
                        ))

                        if !vm.adminPassword.isEmpty {
                            let modeBadge = vm.isSimpAIProfileSelected
                                ? (vm.sshForwardActive
                                   ? L("私密 SSH 直连", "Private SSH Direct")
                                   : (vm.simpaiMainProxyPort.map {
                                       L("本地加密反代 :\($0)", "Encrypted Proxy :\($0)")
                                   } ?? L("本地加密反代", "Encrypted Local Proxy")))
                                : (vm.localCanvasProxyPort.map {
                                    L("本机免密 :\($0)", "Auto-auth :\($0)")
                                } ?? L("本机点开自动免密", "Auto-auth on this Mac"))
                            HStack(spacing: 4) {
                                Image(systemName: vm.sshForwardActive ? "bolt.shield.fill" : "checkmark.shield.fill")
                                    .font(.system(size: 10.5))
                                Text(modeBadge)
                                    .font(.system(size: 10.5, weight: .semibold))
                            }
                            .foregroundStyle(.green)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Capsule().fill(Color.green.opacity(0.12)))
                            .help(vm.sshForwardActive
                                  ? L("已开启私密 SSH 端口转发，本地浏览器直连云端端口，免密码且不走公网隧道",
                                      "Private SSH port forwarding active — direct encrypted access without public tunnel overhead")
                                  : L("本机打开画布会通过 127.0.0.1 本地加密反代自动注入登录凭据；公网链接在外部仍受密码保护",
                                      "Opening from this Mac injects credentials via a 127.0.0.1 encrypted proxy while keeping the public tunnel protected"))
                        }

                        Spacer(minLength: 0)
                    }
                }

                if vm.comfyStarting || vm.comfyDownloadingWeight {
                    ProgressView(value: vm.comfyProgress, total: 1.0)
                }

                HStack(spacing: 8) {
                    Image(systemName: comfyStatusHasError
                          ? "exclamationmark.triangle.fill"
                          : (vm.comfyRunning ? "checkmark.shield.fill" : "info.circle"))
                        .font(.system(size: 12))
                        .foregroundStyle(comfyStatusHasError
                                         ? Color.orange
                                         : (vm.comfyRunning ? Color.green : Color.accentColor))
                    Text(vm.displayComfyStatusMessage)
                        .font(.system(size: 12))
                        .foregroundStyle(comfyStatusHasError ? Color.orange : .secondary)
                        .lineLimit(2)
                    Spacer()
                    if vm.comfyRunning && !vm.comfyPublicURL.isEmpty {
                        Text(vm.maskedURLDisplay(vm.comfyPublicURL))
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(Color.accentColor)
                            .textSelection(.enabled)
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(RoundedRectangle(cornerRadius: 8).fill(palette.inputFill))
            }
        }
        .alert(
            L("切换独立工作区并停止当前画布？", "Switch Workspace & Stop Active Canvas?"),
            isPresented: $showProfileSwitchConfirm,
            presenting: pendingProfileSwitchTarget
        ) { targetProf in
            Button(L("取消", "Cancel"), role: .cancel) {
                pendingProfileSwitchTarget = nil
            }
            Button(L("停止并切换", "Stop & Switch"), role: .destructive) {
                pendingProfileSwitchTarget = nil
                Task { await vm.switchComfyWorkspaceProfile(targetProf) }
            }
        } message: { targetProf in
            let targetLabel = comfyWorkspaceProfileDisplayName(targetProf)
            Text(L(
                "当前 ComfyUI 服务正在运行或启动中，切换至「\(targetLabel)」将同步数据、停止当前 ComfyUI 服务并关闭已有画布。",
                "ComfyUI is currently running or starting. Switching to \(targetLabel) will sync data, stop the active ComfyUI server, and close the active canvas."
            ))
        }
    }

    func comfyDedicatedWorkspaceNoteCard(
        title: String,
        subtitle: String,
        icon: String = "sparkles.rectangle.stack",
        badge: String,
        primaryText: String,
        secondaryText: String,
        palette: StudioPalette
    ) -> some View {
        WorkspaceCard(
            title: title,
            subtitle: subtitle,
            icon: icon,
            trailing: AnyView(
                Text(badge)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3.5)
                    .background(Capsule().fill(Color.accentColor.opacity(0.12)))
            )
        ) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "info.circle.fill")
                        .font(.system(size: 13))
                        .foregroundStyle(Color.accentColor)
                        .padding(.top, 1)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(primaryText)
                            .font(.system(size: 12))
                            .foregroundStyle(.primary)
                            .fixedSize(horizontal: false, vertical: true)

                        Text(secondaryText)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(11)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 9).fill(palette.inputFill))
                .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(palette.cardBorder, lineWidth: 0.7))
            }
        }
    }

    func comfySimpAIWorkspaceNoteCard(palette: StudioPalette) -> some View {
        comfyDedicatedWorkspaceNoteCard(
            title: L(
                "SimpAI 全能工作台（105+ 预设 + 无限画布 + 内置 ComfyUI + Forge Neo）",
                "SimpAI Studio (105+ Presets + Infinite Canvas + Embedded ComfyUI + Forge Neo)"
            ),
            subtitle: L(
                "绑定 EasyColab_SimpAI 目录：主界面、无限画布与内置 ComfyUI 同时在线，直接共享已有云盘大模型",
                "Mapped to EasyColab_SimpAI — Main UI, Infinite Canvas & Embedded ComfyUI run together sharing existing Drive models"
            ),
            badge: L("SimpAI 全能台", "SimpAI Studio"),
            primaryText: L(
                "当前处于 SimpAI 全能工作台：包含 105+ 开箱即用预设与无限画布、与主界面同时在线的内置 ComfyUI（已融合 All-in-One 全套 15 个独家节点与 89 份工作流），以及可随时按需开关的 Forge Neo 界面。",
                "You are in SimpAI Studio: 105+ turnkey presets and Infinite Canvas, simultaneous Embedded ComfyUI (merged with all 15 All-in-One nodes & 89 workflows), plus on-demand Forge Neo."
            ),
            secondaryText: L(
                "已有 Qwen 2.1、SDXL 与 MiniMax H3 云盘大模型直接共享挂载不占双倍空间；新下载模型、成片、图库与设置自动持久化到 /content/drive/MyDrive/EasyColab_SimpAI，原有独立工作区保持完整隔离。",
                "Existing Qwen 2.1, SDXL & MiniMax H3 Drive weights are shared directly with zero double storage; new downloads, renders, gallery DB & settings persist to /content/drive/MyDrive/EasyColab_SimpAI while keeping original workspaces intact."
            ),
            palette: palette
        )
    }

    func comfyAllInOneWorkspaceNoteCard(palette: StudioPalette) -> some View {
        comfyDedicatedWorkspaceNoteCard(
            title: L(
                "全能整合工作区（Qwen 2.1 + SDXL + MiniMax H3 一体化）",
                "All-in-One Unified Workspace (Qwen 2.1 + SDXL + MiniMax H3)"
            ),
            subtitle: L(
                "绑定 EasyColab_AllInOne 目录，合并全部常用插件与工作流，直接共享原有三个目录的模型不占双倍空间",
                "Mapped to EasyColab_AllInOne — unifies plugins & workflows while sharing existing Drive models with zero duplication"
            ),
            badge: L("全能整合", "All-in-One"),
            primaryText: L(
                "当前处于全能整合工作区：已自动绑定 /content/drive/MyDrive/EasyColab_AllInOne 目录，合并了 Qwen 2.1、SDXL 与 MiniMax H3 的自定义节点和工作流；所有大模型权重均直接共享挂载原有三个工作区云盘目录，不额外占用双倍存储空间。",
                "You are in the All-in-One Unified Workspace: mapped to /content/drive/MyDrive/EasyColab_AllInOne, combining custom nodes and workflows from Qwen 2.1, SDXL, and MiniMax H3 while mounting existing Drive model folders directly with zero double storage."
            ),
            secondaryText: L(
                "原有的「Qwen 2.1」「MiniMax H3」与「SDXL 工作区」三个独立工作区仍完整保留、互不影响，你可随时在上方切回任意单一工作区。",
                "Your original 'Qwen 2.1', 'MiniMax H3', and 'SDXL Workspace' directories remain completely intact and isolated — switch back anytime above."
            ),
            palette: palette
        )
    }

    func comfySDXLWorkspaceNoteCard(palette: StudioPalette) -> some View {
        comfyDedicatedWorkspaceNoteCard(
            title: L(
                "SDXL 主力工作区（云盘自动持久化）",
                "SDXL Main Workspace (Drive Persistent)"
            ),
            subtitle: L(
                "绑定 Google Drive EasyColab_ComfyUI 独立目录，仅加载你自己的与收集导入的工作流",
                "Mapped to EasyColab_ComfyUI on Google Drive — keeps only your own and imported workflows"
            ),
            badge: "SDXL",
            primaryText: L(
                "当前处于 SDXL 主力工作区：已自动绑定 /content/drive/MyDrive/EasyColab_ComfyUI 目录，所有个人工作流、自定义节点、Lora 与模型权重均跨实例持久化保存。",
                "You are in the SDXL Main Workspace: mapped to /content/drive/MyDrive/EasyColab_ComfyUI with automatic cross-session persistence for your workflows, custom nodes, LoRAs & checkpoints."
            ),
            secondaryText: L(
                "可在上方随时切换「全能整合」「Qwen 2.1」「MiniMax H3」或「SDXL 工作区」，各独立工作区的模型、工作流与输出互不干扰。",
                "Switch between 'All-in-One', 'Qwen 2.1', 'MiniMax H3', and 'SDXL Workspace' above anytime — individual workspaces remain cleanly isolated."
            ),
            palette: palette
        )
    }

    func comfyH3WorkspaceNoteCard(palette: StudioPalette) -> some View {
        comfyDedicatedWorkspaceNoteCard(
            title: L(
                "MiniMax H3 独立工作区（图像 + 有声视频）",
                "MiniMax H3 Dedicated Workspace (Image + Audio-Video)"
            ),
            subtitle: L(
                "使用隔离的 EasyColab_H3 目录，按当前显卡自动匹配模型精度与默认工作流",
                "Uses an isolated EasyColab_H3 directory with automatic GPU precision & workflow selection"
            ),
            badge: L("H3 专属", "H3 Direct"),
            primaryText: L(
                "当前处于 MiniMax H3 独立工作区：已自动绑定 /content/drive/MyDrive/EasyColab_H3 目录，会根据显卡显存自动适配精度（24G L4 用 GGUF 量化，40G+ 用 INT8，80G/96G G4 自动启用原版 BF16 满血画质），并内置图像与有声视频工作流。",
                "You are in the MiniMax H3 dedicated workspace: mapped to /content/drive/MyDrive/EasyColab_H3 with automatic GPU precision selection (GGUF on 24G L4, INT8 on 40G+, native BF16 on 80G/96G G4) and built-in image & audio-video workflows."
            ),
            secondaryText: L(
                "可在上方随时切换「全能整合」「Qwen 2.1」或「SDXL 工作区」，各独立工作区模型与工作流完全隔离。",
                "Switch between 'All-in-One', 'Qwen 2.1', and 'SDXL Workspace' above anytime; individual models and workflows stay isolated."
            ),
            palette: palette
        )
    }

    func comfyQwen21WorkspaceNoteCard(palette: StudioPalette) -> some View {
        comfyDedicatedWorkspaceNoteCard(
            title: L(
                "Qwen 2.1 独立工作区（个人与精选工作流）",
                "Qwen 2.1 Dedicated Workspace (Custom Image Workflows)"
            ),
            subtitle: L(
                "使用隔离的 EasyColab_Qwen21 目录，按当前显卡自动匹配量化精度",
                "Uses an isolated EasyColab_Qwen21 directory with automatic GPU precision selection"
            ),
            badge: L("Qwen 2.1 专属", "Qwen 2.1"),
            primaryText: L(
                "当前处于 Qwen 2.1 独立工作区：已自动绑定 /content/drive/MyDrive/EasyColab_Qwen21 目录，会根据显卡自动适配模型精度（24G L4 使用 int8_convrot 高速出图，A100 40G/80G 及 G4 96G 启用原生 bf16 高精度）。",
                "You are in the Qwen 2.1 dedicated workspace: mapped to /content/drive/MyDrive/EasyColab_Qwen21 with automatic GPU precision selection (int8_convrot on 24G L4 vs native bf16 on A100 40G/80G & 96G G4)."
            ),
            secondaryText: L(
                "可在上方随时切换「全能整合」「MiniMax H3」或「SDXL 工作区」，仅保留你自己的和外部导入的工作流。",
                "Switch between 'All-in-One', 'MiniMax H3', and 'SDXL Workspace' above anytime — keeping only your own and imported workflows."
            ),
            palette: palette
        )
    }

    func comfyPresetPacksCard(palette: StudioPalette) -> some View {
        WorkspaceCard(
            title: L(
                "预置图生视频 / 首尾帧运镜工作流包（一键配齐模型与中文画布）",
                "Preset Image-to-Video & First/Last Frame Workflow Packs (1-Click Setup)"
            ),
            subtitle: L(
                "专为零基础设计：一键 8 线程下齐配套权重、自动生成全中文三步注释工作流并将 ComfyUI 设为简体中文，零红框报错直接出片",
                "Turnkey setup: 8-thread download of all required weights plus annotated 3-step workflow templates — zero missing-node errors"
            ),
            icon: "wand.and.stars",
            trailing: AnyView(
                Text(L(
                    "已就绪 \(vm.comfyPresetPacks.filter(\.ready).count) / \(vm.comfyPresetPacks.count) 套",
                    "Ready \(vm.comfyPresetPacks.filter(\.ready).count) / \(vm.comfyPresetPacks.count)"
                ))
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(vm.comfyPresetPacks.contains(where: \.ready) ? Color.green : .secondary)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3.5)
                    .background(Capsule().fill(Color.primary.opacity(0.06)))
            )
        ) {
            VStack(alignment: .leading, spacing: 12) {
                // 三步傻瓜引导条
                HStack(spacing: 8) {
                    comfyStepChip(
                        num: "1",
                        title: L("点击下方「一键配齐模型与工作流」", "Click '1-Click Install Pack' below"),
                        icon: "arrow.down.circle.fill",
                        palette: palette
                    )
                    Image(systemName: "chevron.right")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(.secondary.opacity(0.6))
                    comfyStepChip(
                        num: "2",
                        title: L("在画布最左侧点「工作流」选中文模板", "Open 'Workflows' sidebar & pick template"),
                        icon: "sidebar.left",
                        palette: palette
                    )
                    Image(systemName: "chevron.right")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(.secondary.opacity(0.6))
                    comfyStepChip(
                        num: "3",
                        title: L("上传 1~2 张图片点右上角「运行」出片", "Upload 1–2 images & click 'Run'"),
                        icon: "play.circle.fill",
                        palette: palette
                    )
                }

                VStack(spacing: 10) {
                    ForEach(vm.comfyPresetPacks) { pack in
                        comfyPresetPackRow(pack, palette: palette)
                    }
                }
            }
        }
    }

    func comfyDrivePersistenceCard(palette: StudioPalette) -> some View {
        let lastSyncText: String? = {
            guard vm.comfyLastSyncTS > 0 else { return nil }
            let d = Date(timeIntervalSince1970: TimeInterval(vm.comfyLastSyncTS))
            let df = DateFormatter()
            df.dateFormat = "HH:mm:ss"
            return df.string(from: d)
        }()

        return WorkspaceCard(
            title: L("Google Drive 自动软链与跨实例持久化", "Google Drive Auto-Symlink Persistence Across Instances"),
            subtitle: L(
                "新开 G4 实例自动挂载恢复自定义节点（含自动补齐 Python requirements.txt 依赖）、模型权重与工作流，免重复安装",
                "Fresh G4 runtimes automatically restore custom nodes (including Python requirements.txt), model weights, and saved workflows"
            ),
            icon: "externaldrive.badge.icloud",
            trailing: AnyView(
                Button {
                    Task {
                        if vm.isSimpAIProfileSelected {
                            await vm.syncSimpAIStateNow()
                        } else {
                            await vm.syncRemoteComfyUIToDrive()
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        if vm.comfySyncingDrive || vm.isSyncingSimpAIState {
                            ProgressView().controlSize(.mini)
                        } else {
                            Image(systemName: "arrow.triangle.2.circlepath")
                        }
                        Text((vm.comfySyncingDrive || vm.isSyncingSimpAIState)
                             ? L("正在同步...", "Syncing...")
                             : L("立即同步至云盘", "Sync to Drive Now"))
                    }
                }
                .controlSize(.small)
                .disabled(!vm.isConnected || vm.comfySyncingDrive || vm.isSyncingSimpAIState || vm.isComfyWorkspaceSwitching)
            )
        ) {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) {
                    comfyPersistMetricTile(
                        title: L("models/* 模型权重库", "models/* Weight Library"),
                        value: L("\(vm.comfyModelsCount) 个权重文件", "\(vm.comfyModelsCount) weight files"),
                        detail: L("各子目录自动软链至云盘，新节点自建目录自动接管", "Subfolders symlinked to Drive; new node folders auto-adopted"),
                        icon: "cube.box.fill",
                        palette: palette
                    )
                    comfyPersistMetricTile(
                        title: L("custom_nodes 自定义节点", "custom_nodes Extensions"),
                        value: L("\(vm.comfyCustomNodesCount) 个节点插件", "\(vm.comfyCustomNodesCount) custom nodes"),
                        detail: L("NVMe 高速运行 + 云盘双向镜像 + 自动重装依赖", "Local NVMe speed + two-way Drive mirror + auto pip deps"),
                        icon: "puzzlepiece.extension.fill",
                        palette: palette
                    )
                    comfyPersistMetricTile(
                        title: L("workflows 工作流存档", "workflows Saved Graphs"),
                        value: L("\(vm.comfyWorkflowsCount) 份工作流", "\(vm.comfyWorkflowsCount) workflows"),
                        detail: L("画布 Ctrl+S 保存即自动持久化至 Google Drive", "Saving with Ctrl+S in canvas persists directly to Google Drive"),
                        icon: "flowchart.fill",
                        palette: palette
                    )
                }

                HStack(spacing: 6) {
                    Text(L("云端持久化根路径:", "Drive Persistence Root:"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Text(vm.comfyPersistRoot)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(.primary)
                        .textSelection(.enabled)
                    Spacer()
                    if let syncStr = lastSyncText {
                        Text(L("上次同步 \(syncStr)", "Last sync \(syncStr)"))
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(.secondary)
                        Text("·")
                            .foregroundStyle(.secondary)
                    }
                    Text(vm.displayComfyPersistenceLabel)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(vm.comfyDrivePersisted ? Color.green : .secondary)
                }
            }
        }
    }

    func comfyWeightDownloaderCard(palette: StudioPalette) -> some View {
        let modelSubfolders = [
            ("diffusion_models", L("diffusion_models (DiT / 视频主干模型)", "diffusion_models (DiT / Video Backbones)")),
            ("checkpoints", L("checkpoints (完整大模型)", "checkpoints (Full Checkpoints)")),
            ("loras", L("loras (LoRA 风格/运镜微调)", "loras (Style & Camera LoRAs)")),
            ("vae", L("vae (3D 视频 / 图像 VAE)", "vae (3D Video / Image VAE)")),
            ("text_encoders", L("text_encoders (UMT5 / Qwen / CLIP 编码器)", "text_encoders (UMT5 / Qwen / CLIP)")),
            ("clip_vision", L("clip_vision (首尾帧 / 图生视频视觉编码器)", "clip_vision (I2V / FLF2V Vision Encoders)")),
            ("controlnet", L("controlnet (姿态 / 深度 / VACE 控制)", "controlnet (Pose / Depth / VACE)")),
            ("upscale_models", L("upscale_models (高清超分放大)", "upscale_models (Super-Resolution Upscalers)")),
            ("audio_encoders", L("audio_encoders (音频驱动 / 配音节点)", "audio_encoders (Audio-Driven / Foley Nodes)")),
            ("gguf", L("gguf (量化视频/图像主干)", "gguf (Quantized Video / Image Backbones)"))
        ]

        return WorkspaceCard(
            title: L("8 线程极速下载权重至 ComfyUI 云盘目录", "8-Thread High-Speed Weight Downloader to ComfyUI Drive"),
            subtitle: L(
                "比浏览器单线程快 5~10 倍，下载完成后自动软链落盘至 Google Drive；在 ComfyUI 画布按 R 键即可刷新选用",
                "5–10× faster than single-thread browser downloads, persisted to Google Drive via symlinks; press R in ComfyUI to refresh node dropdowns"
            ),
            icon: "arrow.down.circle.dotted"
        ) {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(L("目标模型目录 (ComfyUI/models/...)", "Target Subfolder (ComfyUI/models/...)"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Picker(L("目标目录", "Target Folder"), selection: $vm.comfyWeightSubfolder) {
                            ForEach(modelSubfolders, id: \.0) { item in
                                Text(item.1).tag(item.0)
                            }
                        }
                        .labelsHidden()
                        .frame(width: 285)
                    }

                    VStack(alignment: .leading, spacing: 4) {
                        Text(L("HuggingFace 直链 / 下载 URL / 仓库 ID", "HuggingFace Direct URL / Download Link / Repo ID"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField(
                            L("URL 或 org/repo", "URL or org/repo"),
                            text: $vm.comfyWeightSourceInput,
                            prompt: Text(L(
                                "如 https://huggingface.co/.../resolve/main/xxx.safetensors",
                                "e.g. https://huggingface.co/.../resolve/main/xxx.safetensors"
                            ))
                        )
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                    }
                }

                HStack(spacing: 10) {
                    TextField(
                        L("可选文件名或仓库内子路径", "Optional filename or repo subpath"),
                        text: $vm.comfyWeightFilenameInput,
                        prompt: Text(L(
                            "直链可留空；填仓库 ID 时填仓库内文件路径（如 split_files/vae/xxx.safetensors）",
                            "Leave blank for direct URLs; when entering a Repo ID, specify subpath (e.g. split_files/vae/xxx.safetensors)"
                        ))
                    )
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))

                    Button {
                        Task { await vm.startComfyWeightDownload() }
                    } label: {
                        HStack(spacing: 5) {
                            if vm.comfyDownloadingWeight {
                                ProgressView().controlSize(.small)
                            } else {
                                Image(systemName: "bolt.horizontal.fill")
                            }
                            Text(vm.comfyDownloadingWeight
                                 ? L("极速下载中...", "Downloading...")
                                 : L("8 线程下载至云盘", "8-Thread Download to Drive"))
                                .fontWeight(.semibold)
                        }
                        .padding(.horizontal, 10)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(!vm.isConnected || vm.comfyDownloadingWeight)
                }
            }
        }
    }

    func comfyOutputsSplitSection(palette: StudioPalette) -> some View {
        HStack(alignment: .top, spacing: 14) {
            mediaPreviewCard

            WorkspaceCard(
                title: L("ComfyUI 输出成片", "ComfyUI Cloud Outputs"),
                subtitle: L("点击一键拉取至 Mac 本地", "Click to pull renders to local Mac"),
                icon: "film.stack"
            ) {
                if vm.comfyRecentOutputs.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "video.badge.plus")
                            .font(.system(size: 22))
                            .foregroundStyle(.secondary.opacity(0.6))
                        Text(L(
                            "在 ComfyUI 画布渲染生成的视频与图片会自动显示在此处，并同步保存至 Google Drive",
                            "Videos and images rendered in the ComfyUI canvas appear here automatically and sync to Google Drive"
                        ))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 28)
                } else {
                    ScrollView {
                        VStack(spacing: 6) {
                            ForEach(vm.comfyRecentOutputs) { item in
                                HStack(spacing: 8) {
                                    Image(systemName: item.media_type == "video" ? "film" : "photo")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Color.accentColor)
                                        .frame(width: 20)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(item.filename)
                                            .font(.system(size: 11.5, weight: .medium))
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                        Text("\(fmt(item.size_mb ?? 0, 1)) MB · \(item.media_type == "video" ? L("视频", "Video") : L("图像", "Image"))")
                                            .font(.system(size: 10))
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer(minLength: 4)
                                    Button {
                                        Task { await vm.downloadComfyOutputToMac(item) }
                                    } label: {
                                        if vm.comfyPullingOutputRelPath == item.rel_path {
                                            ProgressView().controlSize(.mini)
                                        } else {
                                            Image(systemName: "arrow.down.to.line.compact")
                                                .font(.system(size: 12, weight: .semibold))
                                        }
                                    }
                                    .buttonStyle(.bordered)
                                    .controlSize(.small)
                                    .disabled(vm.comfyPullingOutputRelPath != nil)
                                    .help(L("拉取到 Mac 本地目录并在左侧播放器预览", "Pull to local Mac folder & preview in player"))
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 6)
                                .background(RoundedRectangle(cornerRadius: 7).fill(palette.inputFill))
                            }
                        }
                    }
                    .frame(maxHeight: 280)
                }
            }
            .frame(width: 290)
        }
    }

    func comfyPersistMetricTile(
        title: String,
        value: String,
        detail: String,
        icon: String,
        palette: StudioPalette
    ) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                Text(title)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Text(value)
                .font(.system(size: 14, weight: .bold, design: .rounded))
                .foregroundStyle(.primary)
            Text(detail)
                .font(.system(size: 10.5))
                .foregroundStyle(.secondary)
                .lineLimit(2)
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 9).fill(palette.inputFill))
        .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(palette.cardBorder, lineWidth: 0.7))
    }

    func comfyStepChip(
        num: String,
        title: String,
        icon: String,
        palette: StudioPalette
    ) -> some View {
        HStack(spacing: 6) {
            Text(num)
                .font(.system(size: 10.5, weight: .bold, design: .rounded))
                .foregroundStyle(.white)
                .frame(width: 18, height: 18)
                .background(Circle().fill(Color.accentColor))
            Image(systemName: icon)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(Color.accentColor)
            Text(title)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(.primary)
                .lineLimit(1)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(palette.inputFill))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(palette.cardBorder, lineWidth: 0.7))
    }

    func comfyPresetPackRow(_ pack: ComfyPresetPackItem, palette: StudioPalette) -> some View {
        let isInstallingThis = vm.comfyInstallingPackId == pack.id
        let isAnyBusy = vm.comfyDownloadingWeight || !vm.comfyInstallingPackId.isEmpty || vm.comfyStarting || vm.isComfyWorkspaceSwitching
        let isPrimaryRecommended = pack.id == "wan22_i2v_flf2v"

        return VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .top, spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 9)
                        .fill(pack.ready ? Color.green.opacity(0.14) : Color.accentColor.opacity(0.12))
                        .frame(width: 36, height: 36)
                    Image(systemName: pack.ready ? "checkmark.seal.fill" : (pack.id.contains("minimax") || pack.id.contains("ltx") ? "waveform.and.magnifyingglass" : "film.stack.fill"))
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(pack.ready ? Color.green : Color.accentColor)
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 7) {
                        Text(pack.localizedTitle)
                            .font(.system(size: 13.5, weight: .bold))
                            .foregroundStyle(.primary)

                        Text(pack.localizedBadge)
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(isPrimaryRecommended ? Color.white : Color.accentColor)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(
                                Capsule().fill(isPrimaryRecommended ? Color.accentColor : Color.accentColor.opacity(0.13))
                            )

                        if pack.ready {
                            Text(L("已配齐就绪", "Ready"))
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(Color.green)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(Capsule().fill(Color.green.opacity(0.13)))
                        }
                    }

                    Text(pack.localizedScenario)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)

                    HStack(spacing: 6) {
                        Label(
                            L("权重 \(pack.installed_models)/\(pack.total_models) · 约 \(fmt(pack.approx_size_gb, 1)) GB",
                              "Weights \(pack.installed_models)/\(pack.total_models) · ~\(fmt(pack.approx_size_gb, 1)) GB"),
                            systemImage: "internaldrive"
                        )
                            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                            .foregroundStyle(.secondary)

                        Text("·")
                            .foregroundStyle(.secondary)

                        ForEach(pack.workflows, id: \.self) { wfName in
                            Text(ComfyPresetPackItem.localizedWorkflowLabel(wfName))
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(.primary.opacity(0.85))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(RoundedRectangle(cornerRadius: 5).fill(Color.primary.opacity(0.06)))
                                .lineLimit(1)
                        }
                    }
                    .padding(.top, 1)
                }

                Spacer(minLength: 8)

                VStack(alignment: .trailing, spacing: 6) {
                    if pack.ready {
                        HStack(spacing: 6) {
                            Button {
                                Task { await vm.installComfyPresetPack(pack, openWhenReady: false) }
                            } label: {
                                Text(L("重写中文模板", "Rebuild Templates"))
                                    .font(.system(size: 11.5))
                            }
                            .controlSize(.small)
                            .disabled(!vm.isConnected || isAnyBusy)
                            .help(L(
                                "重新生成该工作流包的标准中文傻瓜注释画布文件",
                                "Regenerate annotated workflow JSON templates for this pack"
                            ))

                            Button {
                                if vm.comfyRunning && !vm.comfyPublicURL.isEmpty {
                                    vm.openComfyUIInBrowser()
                                } else {
                                    Task { await vm.startRemoteComfyUI(forceRestart: false, autoOpenBrowser: true) }
                                }
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: "safari.fill")
                                    Text(L("打开画布直接使用", "Open in Canvas"))
                                        .fontWeight(.semibold)
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.green)
                            .disabled(!vm.isConnected || isAnyBusy)
                        }
                    } else {
                        Button {
                            Task { await vm.installComfyPresetPack(pack, openWhenReady: true) }
                        } label: {
                            HStack(spacing: 6) {
                                if isInstallingThis {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Image(systemName: "bolt.badge.checkmark.fill")
                                }
                                Text(isInstallingThis
                                     ? L("正在极速配齐 (\(Int((vm.comfyProgress * 100).rounded()))%)...",
                                         "Installing (\(Int((vm.comfyProgress * 100).rounded()))%)...")
                                     : L("一键配齐模型与工作流", "1-Click Install Pack"))
                                    .fontWeight(.semibold)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(!vm.isConnected || isAnyBusy)
                    }
                }
            }

            if isInstallingThis {
                VStack(alignment: .leading, spacing: 4) {
                    ProgressView(value: vm.comfyProgress, total: 1.0)
                    Text(vm.displayComfyStatusMessage)
                        .font(.system(size: 11))
                        .foregroundStyle(Color.accentColor)
                        .lineLimit(1)
                }
            }
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(isPrimaryRecommended && !pack.ready
                      ? Color.accentColor.opacity(colorScheme == .dark ? 0.10 : 0.045)
                      : palette.inputFill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(
                    pack.ready ? Color.green.opacity(0.45) : (isPrimaryRecommended ? Color.accentColor.opacity(0.45) : palette.cardBorder),
                    lineWidth: (isPrimaryRecommended || pack.ready) ? 1.1 : 0.7
                )
        )
    }

    // MARK: - OpenAI & Anthropic 双协议公网 API 服务网关面板

    func copyToPasteboard(_ text: String, tip: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        vm.statusMessage = tip
        if vm.activeModelSpec.modality == .comfyUI {
            vm.comfyStatusMessage = tip
        }
    }

    func apiGatewaySection(palette: StudioPalette) -> some View {
        let baseHost = vm.normalizedBaseURL.isEmpty ? "https://xxxx.gradio.live" : vm.normalizedBaseURL
        let openaiBase = "\(baseHost)/v1"
        let anthropicBase = baseHost
        let displayKey = vm.apiKeyEnabled ? vm.apiAccessKey : "sk-no-key-required"
        let activeLLMSpec: OpenModelSpec? = {
            if vm.activeModelSpec.modality == .llmVLM {
                return vm.activeModelSpec
            }
            return vm.allAvailableModels.first(where: {
                $0.modality == .llmVLM && vm.loadedModelIds.contains($0.id)
            })
        }()
        let activeLLMRepo = activeLLMSpec?.repoId ?? "Qwen/Qwen3.8-27B"
        let activeLLMDisplayName = activeLLMSpec?.name ?? "Qwen3.8-27B"

        let samplePrompt1 = L("用三句话解释量子纠缠，并展示思考过程", "Explain quantum entanglement in 3 sentences with reasoning")
        let samplePrompt2 = L("帮我设计一个高并发网关架构", "Design a high-concurrency API gateway architecture")
        let samplePrompt3 = L("分析 Rust 所有权机制的核心优势", "Analyze the core advantages of Rust's ownership model")

        let openaiCurl = """
        curl \(openaiBase)/chat/completions \\
          -H "Content-Type: application/json" \\
          -H "Authorization: Bearer \(displayKey)" \\
          -d '{
            "model": "\(activeLLMRepo)",
            "stream": true,
            "messages": [{"role": "user", "content": "\(samplePrompt1)"}]
          }'
        """

        let openaiPython = """
        from openai import OpenAI

        client = OpenAI(base_url="\(openaiBase)", api_key="\(displayKey)")
        stream = client.chat.completions.create(
            model="\(activeLLMRepo)",
            messages=[{"role": "user", "content": "\(samplePrompt2)"}],
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta
            if getattr(delta, "reasoning_content", None):
                print(delta.reasoning_content, end="", flush=True)
            if delta.content:
                print(delta.content, end="", flush=True)
        """

        let cursorConfig = """
        # \(L("Cursor -> Settings -> Models -> OpenAI API Key 配置", "Cursor -> Settings -> Models -> OpenAI API Key"))
        Override OpenAI Base URL: \(openaiBase)
        OpenAI API Key:           \(displayKey)
        Custom Model Name:        \(activeLLMRepo)
        """

        let anthropicCurl = """
        curl \(anthropicBase)/v1/messages \\
          -H "Content-Type: application/json" \\
          -H "x-api-key: \(displayKey)" \\
          -H "anthropic-version: 2023-06-01" \\
          -d '{
            "model": "\(activeLLMRepo)",
            "max_tokens": 2048,
            "stream": true,
            "messages": [{"role": "user", "content": "\(samplePrompt3)"}]
          }'
        """

        let claudeCodeEnv = """
        export ANTHROPIC_BASE_URL="\(anthropicBase)"
        export ANTHROPIC_API_KEY="\(displayKey)"
        export ANTHROPIC_MODEL="\(activeLLMRepo)"
        """

        return VStack(alignment: .leading, spacing: 16) {
            WorkspaceCard(
                title: L("网关安全鉴权与运行状态", "Gateway Authentication & Status"),
                subtitle: L(
                    "公网隧道开启期间，建议保持密钥鉴权开启以保护你的 Colab 算力单元 (CU)",
                    "Keep API Key authentication enabled while the public tunnel is live to protect your Colab Compute Units (CU)"
                ),
                icon: "lock.shield",
                trailing: AnyView(
                    Text(L("累计 API 请求: \(vm.apiRequestCount) 次", "Total API Requests: \(vm.apiRequestCount)"))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .monospacedDigit()
                )
            ) {
                HStack(spacing: 12) {
                    Text(L("API Key 鉴权已启用", "API key authentication is required"))
                        .font(.callout.weight(.medium))

                    Spacer()

                    if !vm.isQwenLoadedInVRAM {
                        Text(L(
                            "提示：请先在左侧点击「加载到显存」装载 \(activeLLMDisplayName)（可与其他模型同时共驻显存）",
                            "Tip: Click 'Load to VRAM' on the left to load \(activeLLMDisplayName) first (co-resides with other models)"
                        ))
                            .font(.caption)
                            .foregroundStyle(.orange)
                    } else if vm.loadedModelIds.count > 1 {
                        Text(L(
                            "多模型共驻已激活：外部 API 可随时调用 \(activeLLMDisplayName)，与视频/生图模型零切换共存",
                            "Multi-model VRAM active: external clients can call \(activeLLMDisplayName) alongside video/image models with zero reload"
                        ))
                            .font(.caption)
                            .foregroundStyle(.green)
                    }
                }

                if vm.apiKeyEnabled {
                    HStack(spacing: 8) {
                        Text(L("访问密钥", "API Key"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField("API Key", text: $vm.apiAccessKey)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 12, design: .monospaced))
                            .onSubmit {
                                Task { await vm.syncApiKeyToColab() }
                            }
                        Button(L("同步到云端", "Sync to Cloud")) {
                            Task {
                                if await vm.syncApiKeyToColab() {
                                    vm.statusMessage = L("API 密钥已同步更新至 Colab 云端网关。", "API Key synced to Colab cloud gateway.")
                                }
                            }
                        }
                        .controlSize(.small)
                        .disabled(!vm.isConnected || vm.apiAccessKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                        Button(L("重新生成", "Regenerate")) {
                            vm.regenerateApiKey()
                            vm.statusMessage = L("已生成新的随机 API Key。", "Generated a new random API Key.")
                        }
                        .controlSize(.small)

                        Button(L("复制密钥", "Copy Key")) {
                            copyToPasteboard(vm.apiAccessKey, tip: L("已复制 API Key 到剪贴板。", "Copied API Key to clipboard."))
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    }
                }
            }

            HStack(alignment: .top, spacing: 16) {
                // OpenAI 协议卡片
                WorkspaceCard(
                    title: L("OpenAI 兼容协议", "OpenAI-Compatible Protocol (`/v1`)"),
                    subtitle: L(
                        "兼容 OpenAI SDK、Cursor、Cherry Studio、Chatbox 等客户端",
                        "Compatible with OpenAI SDK, Cursor, Cherry Studio, Chatbox & more"
                    ),
                    icon: "bolt.horizontal.circle"
                ) {
                    endpointRow(label: "Base URL", value: openaiBase, tip: L("已复制 OpenAI Base URL", "Copied OpenAI Base URL"))
                    endpointRow(label: L("Chat 接口", "Chat URL"), value: "\(openaiBase)/chat/completions", tip: L("已复制 Chat Completions 地址", "Copied Chat Completions URL"))
                    endpointRow(label: L("模型名称", "Model ID"), value: activeLLMRepo, tip: L("已复制模型名称", "Copied Model ID"))

                    Text(L(
                        "支持 stream 流式输出、reasoning_content 深度思考链、image_url 视觉输入与 Function Calling 工具调用；加载图像模型时亦支持 /v1/images/generations。",
                        "Supports SSE streaming, `reasoning_content` thinking chains, `image_url` vision inputs, and Function Calling; also serves `/v1/images/generations` when an image model is loaded."
                    ))
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    Picker("", selection: $openaiSnippetTab) {
                        Text(L("Python 示例", "Python SDK")).tag(0)
                        Text("Cursor").tag(1)
                        Text("curl").tag(2)
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .controlSize(.small)

                    codeSnippetBlock(
                        title: openaiSnippetTab == 0
                            ? L("Python OpenAI SDK 流式示例", "Python OpenAI SDK Streaming Example")
                            : (openaiSnippetTab == 1 ? L("Cursor 编辑器接入配置", "Cursor IDE Custom Model Setup") : "OpenAI Chat Completions curl"),
                        code: openaiSnippetTab == 0 ? openaiPython : (openaiSnippetTab == 1 ? cursorConfig : openaiCurl),
                        palette: palette
                    )

                    HStack(spacing: 8) {
                        Button(L("复制 Python 代码", "Copy Python")) {
                            copyToPasteboard(openaiPython, tip: L("已复制 OpenAI Python 调用代码。", "Copied OpenAI Python snippet."))
                        }
                        .controlSize(.small)

                        Button(L("复制 Cursor 配置", "Copy Cursor")) {
                            copyToPasteboard(cursorConfig, tip: L("已复制 Cursor 接入配置。", "Copied Cursor configuration."))
                        }
                        .controlSize(.small)

                        Button(L("复制 curl 命令", "Copy curl")) {
                            copyToPasteboard(openaiCurl, tip: L("已复制 OpenAI curl 测试命令。", "Copied OpenAI curl command."))
                        }
                        .controlSize(.small)
                    }
                }

                // Anthropic 协议卡片
                WorkspaceCard(
                    title: L("Anthropic Messages 协议", "Anthropic Messages Protocol (`/v1/messages`)"),
                    subtitle: L(
                        "原生实现 /v1/messages，兼容 Anthropic SDK 与 Claude Code",
                        "Native `/v1/messages` endpoint for Anthropic SDK & Claude Code"
                    ),
                    icon: "chevron.left.forwardslash.chevron.right"
                ) {
                    endpointRow(label: "Base URL", value: anthropicBase, tip: L("已复制 Anthropic Base URL", "Copied Anthropic Base URL"))
                    endpointRow(label: "Messages", value: "\(anthropicBase)/v1/messages", tip: L("已复制 Anthropic Messages 地址", "Copied Anthropic Messages URL"))
                    endpointRow(label: L("鉴权请求头", "Auth Header"), value: L("x-api-key 或 Authorization: Bearer", "x-api-key or Authorization: Bearer"), tip: L("已复制请求头说明", "Copied auth header format"))

                    Text(L(
                        "完整支持 Anthropic SSE 事件流（thinking_delta 思考块、text_delta 文本块、tool_use 工具块）及 /v1/messages/count_tokens 接口，任意模型名均可自动路由至 \(activeLLMDisplayName)。",
                        "Full Anthropic SSE streaming (`thinking_delta`, `text_delta`, `tool_use`) plus `/v1/messages/count_tokens`; any model alias routes automatically to \(activeLLMDisplayName)."
                    ))
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    Picker("", selection: $anthropicSnippetTab) {
                        Text("Claude Code").tag(0)
                        Text("curl").tag(1)
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .controlSize(.small)

                    codeSnippetBlock(
                        title: anthropicSnippetTab == 0
                            ? L("Claude Code / 终端环境变量接入", "Claude Code / Shell Environment Variables")
                            : "Anthropic /v1/messages curl",
                        code: anthropicSnippetTab == 0 ? claudeCodeEnv : anthropicCurl,
                        palette: palette
                    )

                    HStack(spacing: 8) {
                        Button(L("复制环境变量配置", "Copy Claude Code Env")) {
                            copyToPasteboard(claudeCodeEnv, tip: L("已复制 ANTHROPIC_BASE_URL 环境变量配置。", "Copied ANTHROPIC_BASE_URL environment variables."))
                        }
                        .controlSize(.small)

                        Button(L("复制 Anthropic curl", "Copy Anthropic curl")) {
                            copyToPasteboard(anthropicCurl, tip: L("已复制 Anthropic /v1/messages curl 命令。", "Copied Anthropic /v1/messages curl command."))
                        }
                        .controlSize(.small)
                    }
                }
            }
        }
    }

    func endpointRow(label: String, value: String, tip: String) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 72, alignment: .leading)
            Text(value)
                .font(.system(size: 11.5, design: .monospaced))
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
            Button(L("复制", "Copy")) {
                copyToPasteboard(value, tip: tip)
            }
            .controlSize(.mini)
        }
        .padding(.vertical, 2)
    }

    func codeSnippetBlock(title: String, code: String, palette: StudioPalette) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(.secondary)
            ScrollView(.horizontal) {
                Text(code)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(Color(white: 0.88))
                    .textSelection(.enabled)
                    .padding(10)
            }
            .environment(\.colorScheme, .dark)
            .frame(maxWidth: .infinity, alignment: .leading)
            .frame(height: 122)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(red: 0.08, green: 0.09, blue: 0.11)))
            .clipShape(RoundedRectangle(cornerRadius: 8))
        }
    }

    // MARK: - 优化后的醒目模式切换器 (Mode Switcher Bar)

    func modeSwitcherHeader(palette: StudioPalette) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: vm.activeModelSpec.icon)
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                    .frame(width: 32, height: 32)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Color.accentColor.opacity(0.12)))

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 8) {
                        Text(vm.activeModelSpec.name)
                            .font(.title3.weight(.bold))
                        Text(vm.activeModelSpec.repoId)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(Color.primary.opacity(0.06)))
                    }
                    Text(vm.activeModelSpec.summary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer()

                HStack(spacing: 8) {
                    if let session = vm.activeSelectedSession {
                        HStack(spacing: 4) {
                            Image(systemName: "cpu")
                                .font(.system(size: 10, weight: .semibold))
                            Text("\(session.resolvedDisplayName) #\(session.shortTag)")
                                .font(.caption2.weight(.semibold))
                                .lineLimit(1)
                        }
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(Color.accentColor.opacity(0.11)))
                        .help(L("当前正在操作的云端 GPU 实例", "Currently selected cloud GPU instance"))
                    }

                    if vm.activeModelSpec.modality == .comfyUI {
                        if vm.isSimpAIProfileSelected, vm.sshForwardActive {
                            Text("SSH 127.0.0.1:\(vm.sshMainDisplayPort)")
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundStyle(.green)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 5)
                                .background(Capsule().fill(Color.green.opacity(0.10)))
                                .lineLimit(1)
                                .help(L(
                                    "当前已启用私密 SSH 端口转发，直接安全访问 SimpAI、无限画布与内置 ComfyUI",
                                    "Private SSH port forwarding active for SimpAI, Infinite Canvas & Embedded ComfyUI"
                                ))
                        } else if let port = vm.localCanvasProxyPort {
                            Text("127.0.0.1:\(port)")
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 5)
                                .background(Capsule().fill(palette.inputFill))
                                .overlay(Capsule().strokeBorder(palette.cardBorder, lineWidth: 0.8))
                                .lineLimit(1)
                                .help(L(
                                    "当前卡对应的本机免密画布代理端口（多卡时每张卡独立端口）",
                                    "Local auto-auth proxy port for the selected GPU"
                                ))
                        }
                    }

                    if vm.loadedModelIds.count > 1 {
                        HStack(spacing: 4) {
                            Image(systemName: "square.stack.3d.up.fill")
                                .font(.system(size: 10, weight: .semibold))
                            Text(L("\(vm.loadedModelIds.count) 模型显存共驻", "\(vm.loadedModelIds.count) Models in VRAM"))
                                .font(.caption2.weight(.semibold))
                        }
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(Color.accentColor.opacity(0.12)))
                    }

                    HStack(spacing: 6) {
                        if vm.activeModelSpec.modality == .comfyUI {
                            StatusDot(color: vm.isComfyWorkspaceSwitching
                                      ? .orange
                                      : (vm.comfyRunning ? .green : (vm.comfyStarting ? .orange : .secondary.opacity(0.5))))
                            Text(vm.isComfyWorkspaceSwitching
                                 ? L("正在切换工作区...", "Switching Workspace...")
                                 : (vm.comfyRunning
                                    ? (vm.isSimpAIProfileSelected
                                       ? L("SimpAI 在线运行中", "SimpAI Running")
                                       : L("画布在线运行中", "ComfyUI Running"))
                                    : (vm.comfyStarting
                                       ? (vm.isSimpAIProfileSelected
                                          ? L("正在启动 SimpAI...", "SimpAI Starting...")
                                          : L("正在启动画布...", "ComfyUI Starting..."))
                                       : (vm.isSimpAIProfileSelected
                                          ? L("SimpAI 未启动", "SimpAI Stopped")
                                          : L("画布未启动", "ComfyUI Stopped")))))
                                .font(.caption.weight(.medium))
                                .foregroundStyle(
                                    !vm.isComfyWorkspaceSwitching && vm.comfyRunning
                                        ? Color.green
                                        : ((vm.isComfyWorkspaceSwitching || vm.comfyStarting) ? Color.orange : Color.secondary)
                                )
                        } else {
                            StatusDot(color: vm.isSelectedModelLoadedInVRAM ? .green : .secondary.opacity(0.5))
                            Text(vm.isSelectedModelLoadedInVRAM
                                 ? L("显存已就绪", "Ready in VRAM")
                                 : L("待加载至显存", "Not Loaded in VRAM"))
                                .font(.caption.weight(.medium))
                                .foregroundStyle(vm.isSelectedModelLoadedInVRAM ? Color.green : Color.secondary)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(palette.inputFill))
                    .overlay(Capsule().strokeBorder(palette.cardBorder, lineWidth: 0.8))
                }
            }

            // 双卡片式高辨识度模式切换栏
            HStack(spacing: 12) {
                ForEach(vm.activeModelSpec.modes) { mode in
                    let isSelected = vm.taskModeId == mode.id
                    Button {
                        withAnimation(.spring(response: 0.24, dampingFraction: 0.82)) {
                            vm.taskModeId = mode.id
                        }
                    } label: {
                        HStack(spacing: 12) {
                            ZStack {
                                RoundedRectangle(cornerRadius: 9)
                                    .fill(isSelected ? Color.accentColor : Color.primary.opacity(0.06))
                                    .frame(width: 38, height: 38)
                                Image(systemName: mode.icon)
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(isSelected ? Color.white : Color.secondary)
                            }

                            VStack(alignment: .leading, spacing: 3) {
                                HStack(spacing: 6) {
                                    Text(mode.title)
                                        .font(.system(size: 14, weight: .bold))
                                        .foregroundStyle(isSelected ? Color.primary : Color.secondary)
                                    if isSelected {
                                        Text(L("当前模式", "Active"))
                                            .font(.system(size: 10, weight: .semibold))
                                            .foregroundStyle(Color.accentColor)
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 1.5)
                                            .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                                    }
                                }
                                Text(mode.subtitle)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }

                            Spacer(minLength: 0)

                            Image(systemName: isSelected ? "largecircle.fill.circle" : "circle")
                                .font(.system(size: 15, weight: .medium))
                                .foregroundStyle(isSelected ? Color.accentColor : Color.secondary.opacity(0.45))
                        }
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(cornerRadius: 10)
                                .fill(isSelected ? Color.accentColor.opacity(colorScheme == .dark ? 0.16 : 0.07) : palette.inputFill)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 10)
                                .strokeBorder(
                                    isSelected ? Color.accentColor : palette.cardBorder,
                                    lineWidth: isSelected ? 1.6 : 0.8
                                )
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(16)
        .background(
            RoundedRectangle(cornerRadius: 12)
                .fill(palette.workspaceCardFill)
                .shadow(color: .black.opacity(colorScheme == .dark ? 0.25 : 0.04), radius: 4, x: 0, y: 1.5)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }

    @ViewBuilder
    var referenceImageSection: some View {
        switch vm.taskModeId {
        case "fl2va":
            WorkspaceCard(
                title: L("首尾关键帧参考图", "Start & End Keyframe Images"),
                subtitle: L("至少拖入首帧或尾帧之一，精准锁定起止画面构图", "Drop at least a start frame or end frame to anchor camera motion & composition"),
                icon: "photo.on.rectangle.angled"
            ) {
                HStack(spacing: 12) {
                    FrameDropWell(
                        title: L("起始首帧 (Index 0)", "Start Frame (Index 0)"),
                        subtitle: L("拖入图片或点击选择", "Drop an image or click to browse"),
                        image: $vm.firstFrameImage
                    )
                    FrameDropWell(
                        title: L("结束尾帧 (可选 · Index -1)", "End Frame (Optional · Index -1)"),
                        subtitle: L("拖入图片或点击选择", "Drop an image or click to browse"),
                        image: $vm.lastFrameImage
                    )
                }
            }
        case "i2v":
            WorkspaceCard(
                title: L("起始首帧参考图", "Start Keyframe Image"),
                subtitle: L("模型将以该图片作为视频第 1 帧向后延展动态画面", "The model animates forward starting from this image as frame 0"),
                icon: "photo.badge.arrow.down"
            ) {
                FrameDropWell(
                    title: L("首帧原图", "Start Frame Image"),
                    subtitle: L("拖入本地图片或点击浏览", "Drop a local image or click to browse"),
                    image: $vm.firstFrameImage
                )
            }
        case "i2i_edit":
            WorkspaceCard(
                title: (vm.selectedModelId == "qwen_image_21" || vm.isMiniMaxH3ImageModel)
                    ? L("指令修图参考原图", "Instruction Image-Editing References")
                    : L("图生图重绘参考底图", "Image-to-Image Reference"),
                subtitle: vm.isMiniMaxH3ImageModel
                    ? L("支持上传 1~2 张参考图（可在提示词中用 <Picture 1> / <Picture 2> 指代）进行精准修图或融合", "Upload 1–2 reference images (refer via <Picture 1> / <Picture 2> in prompt) for editing or fusion")
                    : (vm.selectedModelId == "qwen_image_21"
                        ? L("支持上传 1~2 张参考图进行局部编辑、换背景或多主体融合", "Upload 1–2 reference images for local edits, background swaps, or multi-subject fusion")
                        : L("上传参考原图并在左侧调节重绘幅度", "Upload a reference image and tune Denoising Strength in the left sidebar")),
                icon: "wand.and.rays"
            ) {
                HStack(spacing: 12) {
                    FrameDropWell(
                        title: L("主参考图 1 (必选)", "Primary Reference 1 (Required)"),
                        subtitle: L("拖入待编辑原图", "Drop source image to edit"),
                        image: $vm.firstFrameImage
                    )
                    if vm.selectedModelId == "qwen_image_21" || vm.isMiniMaxH3ImageModel {
                        FrameDropWell(
                            title: L("融合参考图 2 (可选)", "Fusion Reference 2 (Optional)"),
                            subtitle: L("用于多图主体融合编辑", "For multi-image subject fusion"),
                            image: $vm.lastFrameImage
                        )
                    }
                }
            }
        case "vlm":
            WorkspaceCard(
                title: L("待分析视觉图像", "Vision Reference Images"),
                subtitle: L(
                    "支持拖入 1~2 张截图、摄影或分镜画稿交由 \(vm.activeModelSpec.name) 解析",
                    "Drop 1–2 screenshots, photos, or storyboard sketches for \(vm.activeModelSpec.name) to analyze"
                ),
                icon: "eye"
            ) {
                HStack(spacing: 12) {
                    FrameDropWell(
                        title: L("输入图像 1", "Input Image 1"),
                        subtitle: L("拖入图片进行解析或反推提示词", "Drop an image to analyze or reverse-engineer prompts"),
                        image: $vm.firstFrameImage
                    )
                    FrameDropWell(
                        title: L("对比图像 2 (可选)", "Comparison Image 2 (Optional)"),
                        subtitle: L("可同时传入第二张图像对比分析", "Optionally attach a second image for side-by-side comparison"),
                        image: $vm.lastFrameImage
                    )
                }
            }
        default:
            EmptyView()
        }
    }

    func promptComposerSection(palette: StudioPalette) -> some View {
        let mod = vm.activeModelSpec.modality
        let cardTitle: String = {
            switch mod {
            case .llmVLM:
                return L("问题与指令输入", "Message & Instruction Input")
            case .image:
                return vm.taskModeId == "i2i_edit"
                    ? L("修图指令与画面描述", "Editing Instruction & Scene Prompt")
                    : L("图像画面提示词", "Image Prompt")
            case .videoAudio, .video, .comfyUI:
                return L("镜头与多模态提示词", "Camera & Multimodal Prompts")
            }
        }()

        let primaryPlaceholder: String = {
            switch mod {
            case .llmVLM:
                return L("输入你想提问、推理编码或反推提示词的内容...", "Enter a question, coding task, or vision prompt...")
            case .image:
                return vm.taskModeId == "i2i_edit"
                    ? L("描述你想修改的细节（例如：把背景换成夕阳海滩，保留人物光影）...", "Describe your edit (e.g. replace background with a sunset beach while preserving lighting)...")
                    : L("描述主体、构图、镜头景别、光影色调与文字排版...", "Describe subject, composition, lighting, lens style, and typography...")
            case .videoAudio, .video, .comfyUI:
                return L("描述画面主体运动、镜头推拉摇移、光影氛围与电影质感...", "Describe subject motion, camera movement, lighting, and cinematic style...")
            }
        }()

        return WorkspaceCard(title: cardTitle, icon: "text.alignleft") {
            promptEditor(
                title: mod == .llmVLM
                    ? L("对话内容 / 视觉提问", "Chat Message / Vision Question")
                    : (vm.taskModeId == "i2i_edit"
                       ? L("编辑指令或目标画面描述", "Edit Instruction or Target Scene")
                       : L("主体、构图、光影与风格描述", "Subject, Composition, Lighting & Style")),
                placeholder: primaryPlaceholder,
                text: $vm.visualPrompt,
                height: mod == .llmVLM ? 84 : 92,
                palette: palette
            )

            if mod == .videoAudio {
                HStack(alignment: .top, spacing: 12) {
                    promptEditor(
                        title: L("环境音效与台词对白（可选）", "Soundscape, Foley & Dialogue (Optional)"),
                        placeholder: L("如：海浪拍岸声、脚步声、角色轻声说台词...", "e.g. Ocean waves crashing, footsteps on gravel, spoken dialogue..."),
                        text: $vm.soundscapePrompt,
                        height: 58,
                        palette: palette
                    )
                    promptEditor(
                        title: L("背景音乐风格（可选）", "Background Music Style (Optional)"),
                        placeholder: L("如：温暖大提琴与原声吉他电影配乐...", "e.g. Warm cinematic cello and acoustic guitar score..."),
                        text: $vm.musicPrompt,
                        height: 58,
                        palette: palette
                    )
                }

                DisclosureGroup(
                    L("反向提示词 Negative Prompt（可选，排除低质或多余元素）", "Negative Prompt (Optional — exclude artifacts or unwanted elements)"),
                    isExpanded: $showNegativePrompt
                ) {
                    promptEditor(
                        title: L("反向排除项", "Negative Terms"),
                        placeholder: L("如：模糊、畸变、水印、多余肢体、画面闪烁...", "e.g. blurry, distorted, watermark, extra limbs, flickering..."),
                        text: $vm.negativePrompt,
                        height: 44,
                        palette: palette
                    )
                    .padding(.top, 4)
                }
                .font(.caption.weight(.medium))
                .foregroundStyle(.secondary)
            } else if (mod == .image && !vm.isMiniMaxH3ImageModel) || mod == .video {
                promptEditor(
                    title: L("反向提示词 Negative Prompt（可选，排除低质或多余元素）", "Negative Prompt (Optional — exclude low quality or unwanted elements)"),
                    placeholder: L("如：模糊、低分辨率、畸变、水印、杂乱文字...", "e.g. blurry, low resolution, deformed, watermark, garbled text..."),
                    text: $vm.negativePrompt,
                    height: 46,
                    palette: palette
                )
            }
        }
    }

    func promptEditor(
        title: String,
        placeholder: String = "",
        text: Binding<String>,
        height: CGFloat,
        palette: StudioPalette
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption.weight(.medium))
                .foregroundStyle(.secondary)
            ZStack(alignment: .topLeading) {
                if text.wrappedValue.isEmpty && !placeholder.isEmpty {
                    Text(placeholder)
                        .font(.body)
                        .foregroundStyle(.secondary.opacity(0.55))
                        .padding(.horizontal, 13)
                        .padding(.vertical, 10)
                        .allowsHitTesting(false)
                }
                TextEditor(text: text)
                    .font(.body)
                    .scrollContentBackground(.hidden)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
            }
            .frame(height: height)
            .background(RoundedRectangle(cornerRadius: 8).fill(palette.inputFill))
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(palette.cardBorder, lineWidth: 0.8))
        }
        .frame(maxWidth: .infinity)
    }

    var generateButtonTitle: String {
        let mod = vm.activeModelSpec.modality
        if vm.isGenerating {
            let liveTime = vm.currentJobElapsed > 0.05
                ? L(" · 已耗时 \(formatDuration(vm.currentJobElapsed, compact: true))",
                    " · \(formatDuration(vm.currentJobElapsed, compact: true))")
                : ""
            if mod == .llmVLM {
                return L(
                    "\(vm.activeModelSpec.name) 正在推理输出\(liveTime)...",
                    "\(vm.activeModelSpec.name) generating\(liveTime)..."
                )
            }
            return vm.batchCount > 1
                ? L("正在生成（共 \(vm.batchCount) 项\(liveTime)）...",
                    "Generating (\(vm.batchCount) items\(liveTime))...")
                : L("正在云端 GPU 生成\(liveTime)...",
                    "Generating on Cloud GPU\(liveTime)...")
        }
        if !vm.isSelectedModelLoadedInVRAM {
            return L(
                "开始运行（请先在左侧将 \(vm.activeModelSpec.name) 加载到显存）",
                "Run (Load \(vm.activeModelSpec.name) to VRAM on the left first)"
            )
        }
        switch mod {
        case .llmVLM:
            return L("发送并开始深度推理 (Command + Return)", "Send & Start Reasoning (Command + Return)")
        case .image:
            return vm.batchCount > 1
                ? L("生成 \(vm.batchCount) 张高清图像", "Generate \(vm.batchCount) HD Images")
                : L("开始生成图像", "Generate Image")
        case .videoAudio:
            return vm.batchCount > 1
                ? L("连续生成 \(vm.batchCount) 条全模态音视频", "Generate \(vm.batchCount) Videos with Audio")
                : L("开始生成音视频", "Generate Video + Audio")
        case .video, .comfyUI:
            return vm.batchCount > 1
                ? L("连续生成 \(vm.batchCount) 条高清视频", "Generate \(vm.batchCount) HD Videos")
                : L("开始生成视频", "Generate Video")
        }
    }

    var generateActionSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Button {
                    Task { await vm.startGeneration() }
                } label: {
                    HStack(spacing: 8) {
                        if vm.isGenerating {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: vm.activeModelSpec.modality == .llmVLM ? "paperplane.fill" : "play.fill")
                        }
                        Text(generateButtonTitle)
                            .font(.headline)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 5)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(vm.isGenerating)
                .keyboardShortcut(.return, modifiers: [.command])

                if vm.isGenerating {
                    Button(role: .destructive) {
                        Task { await vm.cancelCurrentGeneration() }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "stop.fill")
                                .font(.caption)
                            Text(L("停止推理", "Stop"))
                                .font(.headline)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .help(L("立即中断当前云端推理任务并解锁操作", "Abort the running cloud GPU job immediately"))
                }
            }

            if vm.isGenerating {
                HStack(spacing: 8) {
                    ProgressView(value: vm.progressValue, total: 1.0)
                    Text("\(Int((vm.progressValue * 100).rounded()))%")
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Color.accentColor)
                        .frame(width: 38, alignment: .trailing)
                }
            }

            HStack(spacing: 6) {
                Image(systemName: "info.circle")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(vm.displayStatusMessage)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
    }

    // MARK: - Qwen3.8-27B / GGUF 专属流式思考与多轮对话面板

    func llmConversationCard(palette: StudioPalette) -> some View {
        WorkspaceCard(
            title: L(
                "\(vm.activeModelSpec.name) 深度推理与视觉对话输出",
                "\(vm.activeModelSpec.name) Deep Reasoning & Vision Chat"
            ),
            subtitle: L(
                "实时流式展示模型内部思考链与最终回答（当前上下文窗口 \(vm.contextLengthK)K），支持一键复制为视频/生图提示词",
                "Streams internal chain-of-thought and final response in real time (\(vm.contextLengthK)K context window)"
            ),
            icon: "bubble.left.and.text.bubble.right",
            trailing: AnyView(
                HStack(spacing: 8) {
                    Button {
                        withAnimation(.spring(response: 0.24, dampingFraction: 0.82)) {
                            vm.taskModeId = "api"
                        }
                    } label: {
                        Label(L("API 接入配置", "API Gateway"), systemImage: "network")
                    }
                    .controlSize(.small)

                    Button(L("清空对话", "Clear Chat")) {
                        vm.chatHistory.removeAll()
                    }
                    .controlSize(.small)
                    .disabled(vm.chatHistory.isEmpty || vm.isGenerating)
                }
            )
        ) {
            if vm.chatHistory.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "brain")
                        .font(.system(size: 30))
                        .foregroundStyle(.secondary.opacity(0.6))
                    Text(L(
                        "加载 \(vm.activeModelSpec.name) 后，在上方输入问题或拖入图片即可开启流式深度推理",
                        "Load \(vm.activeModelSpec.name), then enter a prompt or drop images above to stream reasoning & answers"
                    ))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, minHeight: 240)
            } else {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(vm.chatHistory) { turn in
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 6) {
                                Image(systemName: turn.role == "user" ? "person.fill" : "sparkles")
                                    .font(.caption)
                                    .foregroundStyle(turn.role == "user" ? Color.secondary : Color.accentColor)
                                Text(turn.role == "user" ? L("提问", "You") : vm.activeModelSpec.name)
                                    .font(.caption.weight(.bold))
                                    .foregroundStyle(turn.role == "user" ? Color.secondary : Color.accentColor)
                                if turn.hasImage {
                                    Text(L("附带视觉图像", "Image Attached"))
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1)
                                        .background(Capsule().fill(Color.primary.opacity(0.06)))
                                }
                                Spacer()
                                if turn.role == "assistant" && !turn.content.isEmpty {
                                    Button(L("复制回复", "Copy Reply")) {
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(turn.content, forType: .string)
                                    }
                                    .controlSize(.mini)
                                }
                            }

                            if !turn.thinking.isEmpty {
                                DisclosureGroup(L(
                                    "深度思考过程 (\(turn.thinking.count) 字)",
                                    "Chain of Thought (\(turn.thinking.count) chars)"
                                )) {
                                    Text(turn.thinking)
                                        .font(.system(size: 12))
                                        .foregroundStyle(.secondary)
                                        .textSelection(.enabled)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .padding(.top, 4)
                                }
                                .font(.caption.weight(.medium))
                                .padding(10)
                                .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.04)))
                            }

                            if !turn.content.isEmpty {
                                Text(turn.content)
                                    .font(.body)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            } else if turn.role == "assistant" && vm.isGenerating {
                                HStack(spacing: 6) {
                                    ProgressView().controlSize(.small)
                                    Text(L("正在思考并组织回答...", "Thinking and composing response..."))
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                        .padding(12)
                        .background(
                            RoundedRectangle(cornerRadius: 9)
                                .fill(turn.role == "user" ? palette.inputFill : palette.workspaceCardFill)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 9)
                                .strokeBorder(palette.cardBorder, lineWidth: 0.7)
                        )
                    }
                }
            }
        }
    }

    // MARK: - 多媒体预览与历史面板（兼容视频播放与高清图像展示）

    var mediaPreviewCard: some View {
        let curElapsed = vm.elapsedForMedia(vm.currentMediaURL)
        return WorkspaceCard(
            title: L("生成结果预览", "Output Preview"),
            icon: "play.rectangle",
            trailing: curElapsed != nil ? AnyView(
                HStack(spacing: 4) {
                    Image(systemName: "stopwatch.fill")
                        .font(.system(size: 10.5, weight: .semibold))
                    Text(L("生成耗时 \(formatDuration(curElapsed!))", "Elapsed \(formatDuration(curElapsed!))"))
                        .font(.system(size: 11, weight: .semibold))
                        .monospacedDigit()
                }
                .foregroundStyle(Color.accentColor)
                .padding(.horizontal, 8)
                .padding(.vertical, 3.5)
                .background(Capsule().fill(Color.accentColor.opacity(0.12)))
            ) : nil
        ) {
            ZStack {
                RoundedRectangle(cornerRadius: 9)
                    .fill(Color(red: 0.06, green: 0.065, blue: 0.08))

                if let img = vm.currentPreviewImage {
                    Image(nsImage: img)
                        .resizable()
                        .scaledToFit()
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                        .padding(6)
                } else if let player = vm.player {
                    VideoPlayer(player: player)
                        .clipShape(RoundedRectangle(cornerRadius: 9))
                } else {
                    VStack(spacing: 8) {
                        Image(systemName: vm.activeModelSpec.modality == .image ? "photo" : "film")
                            .font(.system(size: 32))
                            .foregroundStyle(.gray)
                        Text(L(
                            "生成的视频或高清图像将自动下载并在此预览",
                            "Generated videos or HD images will download automatically and preview here"
                        ))
                            .font(.callout)
                            .foregroundStyle(.gray)
                    }
                }
            }
            .frame(minHeight: 330)

            if let url = vm.currentMediaURL {
                HStack(spacing: 8) {
                    Image(systemName: vm.currentPreviewImage != nil ? "photo" : "film")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Text(url.lastPathComponent)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if let el = curElapsed {
                        Text(formatDuration(el, compact: true))
                            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(Capsule().fill(Color.primary.opacity(0.06)))
                    }
                    Spacer()
                    if vm.player != nil {
                        Button(L("重播", "Replay")) {
                            vm.player?.seek(to: .zero)
                            vm.player?.play()
                        }
                        .controlSize(.small)
                    } else {
                        Button(L("用预览打开", "Open")) {
                            NSWorkspace.shared.open(url)
                        }
                        .controlSize(.small)
                    }
                    Button(L("在 Finder 中显示", "Show in Finder")) {
                        NSWorkspace.shared.activateFileViewerSelecting([url])
                    }
                    .controlSize(.small)
                }
            }
        }
    }

    var mediaHistoryCard: some View {
        let displayLocale = Locale(identifier: i18n.isEN ? "en_US" : "zh_CN")
        return WorkspaceCard(
            title: L("本地历史", "Local History"),
            subtitle: L("\(vm.localMediaItems.count) 个媒体文件", "\(vm.localMediaItems.count) media files"),
            icon: "clock.arrow.circlepath",
            trailing: AnyView(
                Button {
                    vm.refreshLocalMedia()
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .help(L("刷新本地列表", "Refresh local media list"))
            )
        ) {
            if vm.localMediaItems.isEmpty {
                Text(L("暂无本地生成记录", "No local outputs yet"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, minHeight: 290)
            } else {
                ScrollView {
                    VStack(spacing: 3) {
                        ForEach(vm.localMediaItems) { item in
                            let selected = vm.currentMediaURL == item.url
                            Button {
                                vm.selectMedia(item.url)
                            } label: {
                                HStack(spacing: 7) {
                                    Image(systemName: item.isImage ? "photo" : "film")
                                        .font(.caption)
                                        .foregroundStyle(selected ? Color.accentColor : Color.secondary)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(item.filename)
                                            .font(.caption.weight(.medium))
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                        Text(item.createdAt.formatted(
                                            Date.FormatStyle(date: .abbreviated, time: .shortened, locale: displayLocale)
                                        ))
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer(minLength: 4)
                                    if let el = item.elapsedSeconds, el > 0 {
                                        Text(formatDuration(el, compact: true))
                                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                            .foregroundStyle(selected ? Color.accentColor : Color.secondary)
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 2)
                                            .background(
                                                Capsule()
                                                    .fill(selected ? Color.accentColor.opacity(0.16) : Color.primary.opacity(0.06))
                                            )
                                    }
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 6)
                                .background(
                                    RoundedRectangle(cornerRadius: 6)
                                        .fill(selected ? Color.accentColor.opacity(0.15) : Color.clear)
                                )
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.trailing, 2)
                }
                .compatScrollIndicatorMargins(.vertical, 2)
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .frame(height: 330)
            }
        }
    }

}

private struct QuickFoldersRecentOutputsDrawer: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let defaultExpanded: Bool
    @State private var isExpanded: Bool = false
    @State private var initialized: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(.easeInOut(duration: 0.15)) {
                    isExpanded.toggle()
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "film.stack")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(Color.accentColor)
                    Text(L("最近成片直拉（一键拉回 Mac）", "Quick Pull Recent Outputs to Mac"))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(.primary)
                    Text("\(vm.comfyRecentOutputs.count)")
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1.5)
                        .background(Capsule().fill(Color.primary.opacity(0.06)))
                    Spacer()
                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if isExpanded {
                if vm.comfyRecentOutputs.isEmpty {
                    Text(L(
                        "当前工作区生成的图片与视频会显示在此；也可点上方「输出目录」浏览全部工作区。",
                        "Outputs from the active workspace appear here; open 'Output' above to browse all workspaces."
                    ))
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                        .padding(.vertical, 4)
                } else {
                    ScrollView {
                        VStack(spacing: 5) {
                            ForEach(vm.comfyRecentOutputs.prefix(12)) { item in
                                HStack(spacing: 8) {
                                    Image(systemName: item.media_type == "video" ? "film" : "photo")
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .foregroundStyle(Color.accentColor)
                                        .frame(width: 18)
                                    Text(item.filename)
                                        .font(.system(size: 11.5, weight: .medium))
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                    Spacer(minLength: 4)
                                    Text("\(fmt(item.size_mb ?? 0, 1)) MB")
                                        .font(.system(size: 10, design: .monospaced))
                                        .foregroundStyle(.secondary)
                                    Button {
                                        Task { await vm.downloadComfyOutputToMac(item) }
                                    } label: {
                                        if vm.comfyPullingOutputRelPath == item.rel_path {
                                            ProgressView().controlSize(.mini)
                                        } else {
                                            Image(systemName: "arrow.down.to.line.compact")
                                                .font(.system(size: 11.5, weight: .semibold))
                                        }
                                    }
                                    .buttonStyle(.bordered)
                                    .controlSize(.mini)
                                    .disabled(vm.comfyPullingOutputRelPath != nil)
                                    .help(L("一键拉取至 Mac 本地 Movies/EasyColab 目录", "Pull directly to local Movies/EasyColab folder"))
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 5)
                                .background(RoundedRectangle(cornerRadius: 7).fill(palette.inputFill))
                            }
                        }
                    }
                    .frame(maxHeight: 190)
                }
            }
        }
        .onAppear {
            if !initialized {
                isExpanded = defaultExpanded
                initialized = true
            }
        }
        .compatOnChange(of: defaultExpanded) { newValue in
            isExpanded = newValue
        }
    }
}
