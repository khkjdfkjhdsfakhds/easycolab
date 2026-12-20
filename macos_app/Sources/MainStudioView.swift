import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - 主界面视图（左：控制栏 | 中：创作与网关工作台 | 右：独立全高运行日志）

struct MainStudioView: View {
    @StateObject var vm = StudioViewModel()
    @ObservedObject var i18n = LanguageManager.shared
    @Environment(\.colorScheme) var colorScheme
    @State var showFileList: Bool = false
    @State var showNegativePrompt: Bool = false
    @State var openaiSnippetTab: Int = 0
    @State var anthropicSnippetTab: Int = 0
    @State var showRightLogPanel: Bool = true
    @State var copiedPasswordFeedback: Bool = false
    @State var copiedWorkspacePasswordFeedback: Bool = false
    @State var pendingProfileSwitchTarget: String? = nil
    @State var showProfileSwitchConfirm: Bool = false
    @State var showGPUOrderPopover: Bool = false

    var isTaskStreaming: Bool {
        vm.isWakingColab
            || vm.isDisconnecting
            || vm.isSwitchingGoogleAccount
            || vm.isDownloadingWeights
            || vm.isLoadingModel
            || vm.isUnloadingModel
            || vm.isGenerating
            || vm.isComfyWorkspaceSwitching
            || vm.comfyStarting
            || vm.comfyPrewarmState == "warming"
            || vm.isTriggeringComfyPrewarm
            || vm.isFreeingComfyVRAM
            || vm.forgeNeoStarting
            || vm.isTogglingForgeNeo
            || vm.isSyncingSimpAIState
            || vm.comfyDownloadingWeight
            || vm.comfySyncingDrive
            || vm.comfyQueueRunning > 0
    }

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)

        HStack(spacing: 0) {
            // 1. 左侧独立底色控制面板（从窗口最顶部 y=0 贯通到底部）
            VStack(spacing: 0) {
                sidebarTopHeader(palette: palette)
                Rectangle()
                    .fill(palette.splitDivider)
                    .frame(height: 1)
                sidebarPanel(palette: palette)
            }
            .frame(width: 356)
            .background(palette.sidebarBackground)

            // 左-中贯通全高 1pt 锐利分界线
            Rectangle()
                .fill(palette.splitDivider)
                .frame(width: 1)

            // 2. 中间主工作区画布（从窗口最顶部 y=0 贯通到底部）
            VStack(spacing: 0) {
                workspaceTopHeader(palette: palette)
                Rectangle()
                    .fill(palette.splitDivider)
                    .frame(height: 1)
                workspacePanel(palette: palette)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            .frame(minWidth: 540, maxWidth: .infinity, maxHeight: .infinity)
            .background(palette.workspaceCanvas)

            // 3. 右侧独立全高运行日志面板（从窗口最顶部 y=0 贯通到底部）
            if showRightLogPanel {
                Rectangle()
                    .fill(palette.splitDivider)
                    .frame(width: 1)

                VStack(spacing: 0) {
                    logPanelTopHeader(palette: palette)
                    Rectangle()
                        .fill(palette.splitDivider)
                        .frame(height: 1)
                    rightLogPanel(palette: palette)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
                .frame(width: 352)
                .background(palette.logPanelBackground)
            }
        }
        .id(i18n.lang)
        .ignoresSafeArea(.container, edges: .top)
        .background(TitlebarConfigurator(headerHeight: 40))
        .sheet(isPresented: $vm.showColabGuideSheet) {
            ColabGuideSheet(vm: vm)
        }
        .sheet(isPresented: $vm.showAddCustomModelSheet) {
            AddCustomHFModelMacSheet(vm: vm)
        }
        .onAppear {
            DispatchQueue.main.async {
                NSApp.keyWindow?.makeFirstResponder(nil)
            }
            if !UserDefaults.standard.bool(forKey: "hasSeenOnboardingGuide_v1") {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                    vm.openOnboardingGuide(step: 0)
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .openEasyColabGuide)) { _ in
            vm.openOnboardingGuide(step: 0)
        }
        .alert(L("释放所有 Colab 实例？", "Release All Colab Instances?"), isPresented: $vm.showDisconnectConfirm) {
            Button(L("取消", "Cancel"), role: .cancel) {}
            Button(L("释放", "Release"), role: .destructive) {
                Task { await vm.disconnectRemoteColab() }
            }
        } message: {
            Text(L(
                "账号下所有运行中的 Colab GPU 实例将被销毁，计费立即归零。",
                "All active Colab GPU runtimes under your account will be terminated and CU billing will stop immediately."
            ))
        }
        .alert(
            L("释放单个 Colab 实例？", "Release This Colab Instance?"),
            isPresented: Binding(
                get: { vm.pendingReleaseSession != nil },
                set: { presented in
                    if !presented {
                        vm.pendingReleaseSession = nil
                    }
                }
            ),
            presenting: vm.pendingReleaseSession
        ) { target in
            Button(L("取消", "Cancel"), role: .cancel) {
                vm.pendingReleaseSession = nil
            }
            Button(L("仅释放此卡", "Release This GPU"), role: .destructive) {
                Task { await vm.releaseSingleInstance(target) }
            }
        } message: { target in
            Text(L(
                "仅销毁「\(target.resolvedDisplayName) (#\(target.shortTag))」，其余运行中的云端实例与画布不受影响。",
                "Only \"\(target.resolvedDisplayName) (#\(target.shortTag))\" will be terminated. Other running cloud GPUs and canvases will not be affected."
            ))
        }
    }

    // MARK: - 一体化无缝顶栏（左中右独立底色 + 1pt 贯通分界线 + 原生拖拽）

    func sidebarTopHeader(palette: StudioPalette) -> some View {
        HStack(spacing: 6) {
            ZStack {
                RoundedRectangle(cornerRadius: 5)
                    .fill(Color(red: 0.88, green: 0.95, blue: 0.98))
                Image(systemName: "cloud.fill")
                    .font(.system(size: 14))
                    .foregroundStyle(.white)
                Canvas { context, size in
                    let points = [CGPoint(x: 5.5, y: 11.7), CGPoint(x: 10, y: 8.5), CGPoint(x: 14.5, y: 11.7)]
                    var line = Path()
                    line.move(to: points[0])
                    line.addLine(to: points[1])
                    line.addLine(to: points[2])
                    context.stroke(line, with: .color(Color(red: 0.98, green: 0.43, blue: 0.19)), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
                    for point in points {
                        context.fill(Path(ellipseIn: CGRect(x: point.x - 1.15, y: point.y - 1.15, width: 2.3, height: 2.3)), with: .color(Color(red: 1, green: 0.58, blue: 0.27)))
                    }
                }
            }
            .frame(width: 20, height: 20)

            Text("EasyColab")
                .font(.system(size: 13.5, weight: .bold, design: .rounded))
                .foregroundStyle(.primary)
                .lineLimit(1)
                .fixedSize()

            Spacer(minLength: 4)

            HStack(spacing: 5) {
                Button {
                    vm.toggleLanguage()
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: "globe")
                            .font(.system(size: 10, weight: .semibold))
                        Text(i18n.isEN ? "中文" : "EN")
                            .font(.system(size: 10.5, weight: .semibold))
                    }
                    .foregroundStyle(.primary.opacity(0.85))
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3.5)
                    .background(
                        Capsule()
                            .fill(Color.primary.opacity(0.06))
                    )
                    .overlay(
                        Capsule()
                            .strokeBorder(palette.cardBorder, lineWidth: 0.8)
                    )
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help(i18n.isEN ? "切换界面为简体中文" : "Switch UI to English")

                Button {
                    vm.openOnboardingGuide(step: 0)
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: "sparkles")
                            .font(.system(size: 10, weight: .semibold))
                        Text(L("新手引导", "Guide"))
                            .font(.system(size: 10.5, weight: .semibold))
                    }
                    .foregroundStyle(Color.accentColor)
                    .padding(.horizontal, 7.5)
                    .padding(.vertical, 3.5)
                    .background(
                        Capsule()
                            .fill(Color.accentColor.opacity(0.12))
                    )
                    .overlay(
                        Capsule()
                            .strokeBorder(Color.accentColor.opacity(0.32), lineWidth: 0.8)
                    )
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help(L("查看 EasyColab 新手入门引导与分步使用教程", "Open EasyColab quick start guide & walkthrough"))
            }
        }
        .padding(.leading, 76)
        .padding(.trailing, 12)
        .frame(height: 40)
        .background(WindowDragHandle())
    }

    func workspaceTopHeader(palette: StudioPalette) -> some View {
        HStack(spacing: 10) {
            HStack(spacing: 6) {
                StatusDot(color: vm.isConnected ? .green : .secondary.opacity(0.45))
                let activeShortTag: String = {
                    guard let sel = vm.activeSelectedSession,
                          vm.activeCloudSessions.count > 1 else { return "" }
                    return " #\(sel.shortTag)"
                }()
                let ramTag = vm.ramTotalGB > 0
                    ? L(" · 内存 \(fmt(vm.ramUsedGB, 1))/\(fmt(vm.ramTotalGB, 0))G", " · RAM \(fmt(vm.ramUsedGB, 1))/\(fmt(vm.ramTotalGB, 0))G")
                    : ""
                let diskTag = vm.diskTotalGB > 0
                    ? L(" · 磁盘可用 \(fmt(vm.diskFreeGB, 1))/\(fmt(vm.diskTotalGB, 0))G", " · Disk Free \(fmt(vm.diskFreeGB, 1))/\(fmt(vm.diskTotalGB, 0))G")
                    : ""
                Text(vm.isConnected
                     ? L("\(vm.displayGpuName)\(activeShortTag) · 显存 \(fmt(vm.vramUsedGB, 1))/\(fmt(vm.vramTotalGB, 0))G\(ramTag)\(diskTag)",
                         "\(vm.displayGpuName)\(activeShortTag) · VRAM \(fmt(vm.vramUsedGB, 1))/\(fmt(vm.vramTotalGB, 0))G\(ramTag)\(diskTag)")
                     : L("开源多模型云端工作台", "Open Multi-Model Cloud Studio"))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            Spacer()

            Menu {
                let matching = PRESET_TEMPLATES.filter {
                    $0.category == vm.activeModelSpec.modality
                        || (vm.activeModelSpec.modality == .video && $0.category == .videoAudio)
                }
                ForEach(matching.isEmpty ? PRESET_TEMPLATES : matching) { tpl in
                    Button(tpl.name) {
                        vm.visualPrompt = tpl.visual
                        if !tpl.soundscape.isEmpty { vm.soundscapePrompt = tpl.soundscape }
                        if !tpl.music.isEmpty { vm.musicPrompt = tpl.music }
                    }
                }
            } label: {
                Label(L("示例模板", "Templates"), systemImage: "text.badge.plus")
                    .font(.system(size: 12, weight: .medium))
            }
            .controlSize(.small)
            .help(L("填入当前模型精选提示词模板", "Insert curated prompt templates for the active model"))

            Button {
                NSWorkspace.shared.open(vm.localSaveDir)
            } label: {
                Label(L("本地输出目录", "Output Folder"), systemImage: "folder")
                    .font(.system(size: 12, weight: .medium))
            }
            .controlSize(.small)
            .help(L("打开本地保存的视频与图像文件夹", "Open local folder for saved videos & images"))

            Button {
                vm.openOnboardingGuide(step: 0)
            } label: {
                Label(L("使用指南", "User Guide"), systemImage: "book.pages")
                    .font(.system(size: 12, weight: .medium))
            }
            .controlSize(.small)
            .help(L("重新打开新手引导页与完整使用指南", "Reopen the interactive onboarding & user guide"))

            Button {
                withAnimation(.easeInOut(duration: 0.18)) {
                    showRightLogPanel.toggle()
                }
            } label: {
                Image(systemName: "sidebar.right")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(showRightLogPanel ? Color.accentColor : Color.secondary)
            }
            .controlSize(.small)
            .help(showRightLogPanel
                  ? L("收起右侧运行日志面板", "Hide right run log panel")
                  : L("展开右侧运行日志面板", "Show right run log panel"))
        }
        .padding(.horizontal, 18)
        .frame(height: 40)
        .background(
            palette.workspaceCardFill
                .overlay(WindowDragHandle())
        )
    }

    func logPanelTopHeader(palette: StudioPalette) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "terminal")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Color.accentColor)

            Text(L("运行日志", "Run Logs"))
                .font(.system(size: 12.5, weight: .bold))
                .foregroundStyle(.primary)

            HStack(spacing: 4) {
                Circle()
                    .fill(isTaskStreaming ? Color.green : Color.secondary.opacity(0.45))
                    .frame(width: 5.5, height: 5.5)
                Text(isTaskStreaming
                     ? L("实时传输", "Live")
                     : L("\(vm.liveConsoleLines.count) 行", "\(vm.liveConsoleLines.count) lines"))
                    .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(isTaskStreaming ? Color.green : .secondary)
            }
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(Capsule().fill(Color.primary.opacity(0.06)))

            Spacer()

            Button {
                copyToPasteboard(
                    vm.liveConsoleLines.map { stripEmoji(localizeConsoleLine($0)) }.joined(separator: "\n"),
                    tip: L("已复制全部运行日志到剪贴板", "Copied all run logs to clipboard")
                )
            } label: {
                Image(systemName: "doc.on.doc")
                    .font(.system(size: 11.5, weight: .medium))
            }
            .buttonStyle(.borderless)
            .help(L("复制全部日志", "Copy all logs"))

            Button {
                vm.liveConsoleLines = [L(StudioViewModel.clearedConsoleLineZh, StudioViewModel.clearedConsoleLineEn)]
            } label: {
                Image(systemName: "trash")
                    .font(.system(size: 11.5, weight: .medium))
            }
            .buttonStyle(.borderless)
            .help(L("清空当前日志", "Clear console logs"))
        }
        .padding(.horizontal, 14)
        .frame(height: 40)
        .background(
            palette.logHeaderBackground
                .overlay(WindowDragHandle())
        )
    }

    // MARK: - 左侧控制栏（独立冷灰蓝底色 + 悬浮白卡片）

    func sidebarPanel(palette: StudioPalette) -> some View {
        ScrollView {
            VStack(spacing: 12) {
                SidebarCard(
                    title: L("Colab 算力实例", "Colab Compute Instance"),
                    icon: "cpu",
                    badge: vm.isConnected
                        ? (vm.activeCloudSessions.count > 1
                           ? L("\(vm.activeCloudSessions.count) 台在线", "\(vm.activeCloudSessions.count) Online")
                           : L("在线", "Online"))
                        : L("离线", "Offline")
                ) {
                    colabConnectionRows(palette: palette)
                }

                SidebarCard(
                    title: L("算力额度与自动休眠", "Compute Quota & Auto-Sleep"),
                    icon: "gauge.with.dots.needle.33percent"
                ) {
                    usageRows
                }

                SidebarCard(
                    title: L("云端工作台", "Cloud Studio"),
                    icon: "square.stack.3d.up",
                    badge: vm.comfyRunning ? L("画布在线", "Canvas Live") : "ComfyUI"
                ) {
                    openModelHubRows(palette: palette)
                }

                SidebarCard(
                    title: vm.activeModelSpec.modality == .comfyUI
                        ? L("ComfyUI 云盘持久化与控制", "ComfyUI Persistence & Controls")
                        : (vm.activeModelSpec.modality == .llmVLM
                           ? L("推理与对话参数", "Reasoning & Chat Params")
                           : L("规格与采样参数", "Specs & Sampling Params")),
                    icon: vm.activeModelSpec.modality == .comfyUI ? "externaldrive.badge.icloud" : "slider.horizontal.3"
                ) {
                    adaptiveParamRows
                }
            }
            .padding(14)
        }
        .compatScrollIndicatorMargins(.vertical, 6)
    }

    @ViewBuilder
    func colabConnectionRows(palette: StudioPalette) -> some View {
        HStack(spacing: 6) {
            Text(L("Google 账号", "Google Account"))
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .fixedSize()
            Spacer(minLength: 4)
            Text(vm.displayAccountLabel)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(vm.cliLoggedIn ? Color.green : Color.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
                .help(vm.accountEmail.isEmpty ? L("当前 Google 账号状态", "Google account connection status") : vm.displayAccountLabel)

            if vm.cliLoggedIn {
                Button(L("刷新", "Refresh")) { Task { await vm.refreshOfficialColabAccountUsage(userInitiated: true) } }
                    .controlSize(.small)
                    .fixedSize()

                Menu {
                    if !vm.savedGoogleAccounts.isEmpty {
                        ForEach(vm.savedGoogleAccounts) { acc in
                            let isCurrent = (acc.active == true)
                                || acc.email.caseInsensitiveCompare(vm.accountEmail) == .orderedSame
                            Button {
                                Task { await vm.switchSavedGoogleAccount(acc.email) }
                            } label: {
                                Label(
                                    vm.compactSavedAccountLabel(acc),
                                    systemImage: isCurrent ? "checkmark.circle.fill" : "person.crop.circle"
                                )
                            }
                            .disabled(isCurrent || vm.isSwitchingGoogleAccount)
                        }
                        Divider()
                    }
                    Button {
                        Task { await vm.startGoogleOAuthLogin(switchingAccount: true) }
                    } label: {
                        Label(L("添加 / 登录其他账号...", "Add / Sign In Another Account..."), systemImage: "person.badge.plus")
                    }
                    .disabled(vm.isSwitchingGoogleAccount)
                    if !vm.savedGoogleAccounts.isEmpty {
                        Menu {
                            ForEach(vm.savedGoogleAccounts) { acc in
                                Button(role: .destructive) {
                                    Task { await vm.removeSavedGoogleAccount(acc.email) }
                                } label: {
                                    Label(vm.displaySavedAccountLabel(acc.email), systemImage: "trash")
                                }
                            }
                        } label: {
                            Label(L("忘记已记住账号", "Forget Saved Account"), systemImage: "person.crop.circle.badge.minus")
                        }
                        .disabled(vm.isSwitchingGoogleAccount)
                    }
                    Divider()
                    Button(role: .destructive) {
                        Task { await vm.logoutGoogleAccount() }
                    } label: {
                        Label(L("退出当前账号", "Sign Out"), systemImage: "rectangle.portrait.and.arrow.right")
                    }
                    .disabled(vm.isSwitchingGoogleAccount)
                } label: {
                    Text(vm.isSwitchingGoogleAccount ? L("切换中", "Switching") : L("换号", "Account"))
                }
                .controlSize(.small)
                .fixedSize()
                .disabled(vm.isSwitchingGoogleAccount)
                .help(L("一键切换已记住的 Google 账号、添加新号或退出", "1-click switch saved Google accounts, add account, or sign out"))
            } else if !vm.savedGoogleAccounts.isEmpty {
                Menu {
                    ForEach(vm.savedGoogleAccounts) { acc in
                        Button {
                            Task { await vm.switchSavedGoogleAccount(acc.email) }
                        } label: {
                            Label(vm.compactSavedAccountLabel(acc), systemImage: "person.crop.circle")
                        }
                        .disabled(vm.isSwitchingGoogleAccount)
                    }
                    Divider()
                    Button {
                        Task { await vm.startGoogleOAuthLogin() }
                    } label: {
                        Label(L("登录新 Google 账号...", "Sign In New Google Account..."), systemImage: "person.badge.plus")
                    }
                    Menu {
                        ForEach(vm.savedGoogleAccounts) { acc in
                            Button(role: .destructive) {
                                Task { await vm.removeSavedGoogleAccount(acc.email) }
                            } label: {
                                Label(vm.displaySavedAccountLabel(acc.email), systemImage: "trash")
                            }
                        }
                    } label: {
                        Label(L("忘记已记住账号", "Forget Saved Account"), systemImage: "person.crop.circle.badge.minus")
                    }
                } label: {
                    Text(vm.isSwitchingGoogleAccount ? L("登录中", "Signing in") : L("绑定", "Bind"))
                }
                .controlSize(.small)
                .fixedSize()
                .disabled(vm.isSwitchingGoogleAccount)
            } else {
                Button(L("绑定", "Bind")) { Task { await vm.startGoogleOAuthLogin() } }
                    .controlSize(.small)
                    .fixedSize()
            }
        }

        if vm.showOAuthCodeInput {
            HStack(spacing: 6) {
                TextField(
                    L("授权码", "Auth Code"),
                    text: $vm.oauthCodeText,
                    prompt: Text(L("粘贴浏览器显示的授权码", "Paste auth code from browser"))
                )
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
                Button(L("确认", "Confirm")) { Task { await vm.submitGoogleOAuthCode() } }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .fixedSize()
                Button(L("取消", "Cancel")) {
                    vm.showOAuthCodeInput = false
                    vm.oauthCodeText = ""
                }
                .controlSize(.small)
                .fixedSize()
            }
        }

        if vm.cliLoggedIn {
            let existingCount = max(vm.activeCloudSessions.count, vm.activeVMCount)
            let isFirstCard = vm.activeCloudSessions.isEmpty && vm.activeVMCount == 0

            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 6) {
                    FullWidthPopUpButton(
                        items: vm.enabledGPUSpecs.map { (id: $0.id, title: $0.pickerLabel) },
                        selection: $vm.wakeGPUChoice
                    )
                    .frame(maxWidth: .infinity)
                    .help(L(
                        "仅显示已开启的显卡；点击右侧按钮可自定义上下排序及开关",
                        "Shows enabled GPUs only; click the button on the right to reorder or toggle cards"
                    ))

                    Button {
                        showGPUOrderPopover.toggle()
                    } label: {
                        Image(systemName: "slider.horizontal.3")
                            .font(.system(size: 11.5, weight: .medium))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.regular)
                    .fixedSize()
                    .help(L(
                        "调整显卡上下排序与开关（自动按序申请将按此顺序持续循环申请）",
                        "Reorder or toggle GPUs (used by Continuous Priority Auto-Request)"
                    ))
                    .popover(isPresented: $showGPUOrderPopover, arrowEdge: .trailing) {
                        gpuPriorityConfigPopover(palette: palette)
                    }
                }

                if vm.isWakingColab {
                    HStack(spacing: 6) {
                        HStack(spacing: 6) {
                            ProgressView()
                                .controlSize(.small)
                            Text(vm.isAutoFallbackWake
                                 ? (vm.autoWakeRound > 0
                                    ? L("持续申请中 · 第 \(vm.autoWakeRound) 轮", "Auto-trying · Round \(vm.autoWakeRound)")
                                    : L("持续按序申请中...", "Auto-requesting..."))
                                 : L("唤醒部署中...", "Deploying..."))
                                .font(.system(size: 12, weight: .medium))
                                .lineLimit(1)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 5)
                        .padding(.horizontal, 8)
                        .background(
                            RoundedRectangle(cornerRadius: 6)
                                .fill(Color.accentColor.opacity(colorScheme == .dark ? 0.18 : 0.10))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 6)
                                .strokeBorder(Color.accentColor.opacity(0.32), lineWidth: 0.8)
                        )

                        Button(role: .destructive) {
                            vm.cancelActiveWake()
                        } label: {
                            Text(vm.isAutoFallbackWake ? L("停止", "Stop") : L("取消", "Cancel"))
                                .font(.system(size: 11.5, weight: .medium))
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.regular)
                        .fixedSize()
                        .help(vm.isAutoFallbackWake
                              ? L("停止持续申请流程", "Stop active GPU wake attempt")
                              : L("终止当前唤醒申请流程", "Cancel current GPU wake attempt"))
                    }
                } else {
                    HStack(spacing: 6) {
                        Button {
                            Task { await vm.wakeColabHeadless() }
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: isFirstCard ? "bolt" : "plus.rectangle.on.rectangle")
                                    .font(.system(size: 10.5))
                                Text(isFirstCard
                                     ? L("申请选中卡", "Wake Selected")
                                     : L("借选中卡", "Borrow Selected"))
                                    .font(.system(size: 12, weight: .medium))
                                    .lineLimit(1)
                            }
                            .padding(.vertical, 2)
                            .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(vm.enabledGPUSpecs.isEmpty || vm.isDisconnecting)
                        .help(isFirstCard
                              ? L("仅申请当前下拉框选中的单张显卡", "Request only the currently selected GPU")
                              : L("保留现有 \(existingCount) 台实例，再借当前选中的显卡", "Keep \(existingCount) active GPU(s) and borrow the selected GPU"))

                        Button {
                            Task { await vm.wakeColabAutoByPriority() }
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "sparkles")
                                    .font(.system(size: 10.5))
                                Text(isFirstCard
                                     ? L("自动按序申请", "Auto Request")
                                     : L("自动再借一张", "Auto Borrow"))
                                    .font(.system(size: 12, weight: .semibold))
                                    .lineLimit(1)
                            }
                            .padding(.vertical, 2)
                            .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(vm.enabledGPUSpecs.isEmpty || vm.isDisconnecting)
                        .help(L(
                            "按自定义顺序持续循环申请：\(vm.autoGPUQueueSummary)；一轮未分到将自动间隔重试，直到成功或手动停止",
                            "Continuously try enabled GPUs in priority order: \(vm.autoGPUQueueSummary); repeats automatically until allocated or stopped"
                        ))
                    }
                }

                Button {
                    showGPUOrderPopover.toggle()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.triangle.branch")
                            .font(.system(size: 9.5))
                            .foregroundStyle(Color.accentColor)
                        Text(L(
                            "顺序：\(vm.autoGPUQueueSummary)",
                            "Order: \(vm.autoGPUQueueSummary)"
                        ))
                        .font(.system(size: 10.5))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        Spacer(minLength: 4)
                        if !isFirstCard {
                            Text(L("已开 \(existingCount)", "\(existingCount) live"))
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(.green)
                                .fixedSize()
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(L("点击修改显卡优先级排序与开启状态", "Click to edit GPU priority order and toggles"))
            }

            Divider()
                .opacity(0.6)
        }

        HStack(spacing: 6) {
            Group {
                if vm.maskServerURL {
                    SecureField(
                        L("服务地址", "Server URL"),
                        text: $vm.colabServerURL,
                        prompt: Text(L("已开启打码保护", "URL Redacted"))
                    )
                } else {
                    TextField(
                        L("服务地址", "Server URL"),
                        text: $vm.colabServerURL,
                        prompt: Text("https://xxxx.gradio.live")
                    )
                }
            }
            .textFieldStyle(.roundedBorder)
            .controlSize(.small)
            .font(.system(size: 11.5, design: .monospaced))

            Button {
                vm.maskServerURL.toggle()
            } label: {
                Image(systemName: vm.maskServerURL ? "eye.slash.fill" : "eye")
                    .font(.system(size: 12))
                    .foregroundStyle(vm.maskServerURL ? Color.accentColor : Color.secondary)
            }
            .buttonStyle(.borderless)
            .help(vm.maskServerURL
                  ? L("取消打码，显示真实隧道地址", "Reveal tunnel URL")
                  : L("录屏/截图防泄密：打码隐藏公网隧道地址", "Privacy mode: redact public tunnel URL for screenshots"))

            Button(vm.isConnected ? L("刷新", "Refresh") : L("连接", "Connect")) {
                Task { await vm.checkColabStatus() }
            }
            .controlSize(.small)
            .fixedSize()

            Button {
                vm.openOnboardingGuide(step: 0)
            } label: {
                Image(systemName: "questionmark.circle")
                    .font(.system(size: 12.5))
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .help(L("打开新手引导与部署指南", "Open quick start & deployment guide"))
        }

        HStack(spacing: 6) {
            HStack(spacing: 3) {
                Image(systemName: "person.fill")
                    .font(.system(size: 9.5))
                Text("easycolab")
                    .font(.system(size: 11, weight: .medium, design: .monospaced))
            }
            .foregroundStyle(.secondary)
            .lineLimit(1)
            .fixedSize()
            .help(L("管理用户名：easycolab", "Admin username: easycolab"))

            SecureField(L("管理密码", "Password"), text: $vm.adminPassword)
                .textFieldStyle(.roundedBorder)
                .controlSize(.small)
                .font(.system(size: 11.5))

            Button {
                guard !vm.adminPassword.isEmpty else { return }
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(vm.adminPassword, forType: .string)
                copiedPasswordFeedback = true
                Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 2_000_000_000)
                    copiedPasswordFeedback = false
                }
            } label: {
                if copiedPasswordFeedback {
                    Label(L("已复制", "Copied"), systemImage: "checkmark")
                        .foregroundStyle(.green)
                } else {
                    Text(L("复制", "Copy"))
                }
            }
            .controlSize(.small)
            .fixedSize()
            .disabled(vm.adminPassword.isEmpty)
            .help(L("复制管理密码", "Copy management password"))
        }

        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                StatusDot(color: vm.isConnected ? .green : .orange)
                Text(vm.displayGpuName)
                    .font(.caption.weight(.semibold))
                    .lineLimit(1)
                Spacer(minLength: 4)
                if vm.drivePersisted {
                    Text(L("云盘持久化", "Drive Persisted"))
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(Capsule().fill(Color.primary.opacity(0.055)))
                }
                if vm.vramTotalGB > 0 || vm.ramTotalGB > 0 || vm.diskTotalGB > 0 {
                    Button {
                        withAnimation(.easeInOut(duration: 0.18)) {
                            vm.combinedTelemetryChartMode.toggle()
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: vm.combinedTelemetryChartMode ? "rectangle.split.1x2" : "chart.xyaxis.line")
                                .font(.system(size: 9.5, weight: .semibold))
                            Text(vm.combinedTelemetryChartMode ? L("分项", "Split") : L("同屏", "Combined"))
                                .font(.system(size: 10, weight: .medium))
                        }
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(
                            Capsule()
                                .fill(Color.accentColor.opacity(0.11))
                        )
                    }
                    .buttonStyle(.plain)
                    .help(vm.combinedTelemetryChartMode
                          ? L("切换为显存/内存/硬盘独立折线面积图", "Switch to separate VRAM / RAM / Disk area charts")
                          : L("切换为显存/内存/硬盘三线同屏对比图", "Switch to combined 3-line telemetry comparison chart"))
                }
            }

            if vm.vramTotalGB > 0 || vm.ramTotalGB > 0 || vm.diskTotalGB > 0 {
                if vm.combinedTelemetryChartMode {
                    CombinedMultiMetricChartCard(
                        vramUsed: vm.vramUsedGB,
                        vramTotal: vm.vramTotalGB,
                        vramSamples: vm.vramHistoryPct,
                        ramUsed: vm.ramUsedGB,
                        ramTotal: vm.ramTotalGB,
                        ramSamples: vm.ramHistoryPct,
                        diskUsed: vm.diskUsedGB,
                        diskTotal: vm.diskTotalGB,
                        diskSamples: vm.diskHistoryPct
                    )
                    .help(L("三线实时对比：显存 VRAM / 系统内存 RAM / 硬盘 Disk", "Live 3-metric comparison: VRAM / System RAM / Disk"))
                } else {
                    VStack(spacing: 5.5) {
                        if vm.vramTotalGB > 0 {
                            SingleMetricLineChartCard(
                                title: L("显存 VRAM", "VRAM"),
                                usedGB: vm.vramUsedGB,
                                freeGB: vm.vramFreeGB,
                                totalGB: vm.vramTotalGB,
                                samples: vm.vramHistoryPct,
                                accentColor: Color(red: 0.33, green: 0.53, blue: 0.98),
                                isWarning: vm.vramFreeGB < 8.0,
                                isCritical: vm.vramFreeGB < 3.0
                            )
                            .help(L("悬停查看历史显存占用曲线", "Hover to inspect historical GPU VRAM usage"))
                        }
                        if vm.ramTotalGB > 0 {
                            SingleMetricLineChartCard(
                                title: L("内存 RAM", "System RAM"),
                                usedGB: vm.ramUsedGB,
                                freeGB: vm.ramFreeGB,
                                totalGB: vm.ramTotalGB,
                                samples: vm.ramHistoryPct,
                                accentColor: Color(red: 0.10, green: 0.76, blue: 0.53),
                                isWarning: vm.ramFreeGB < 10.0,
                                isCritical: vm.ramFreeGB < 5.0
                            )
                            .help(L("悬停查看系统内存与热备占用曲线", "Hover to inspect system RAM & hot-standby usage"))
                        }
                        if vm.diskTotalGB > 0 {
                            SingleMetricLineChartCard(
                                title: L("硬盘 Disk", "Disk"),
                                usedGB: vm.diskUsedGB,
                                freeGB: vm.diskFreeGB,
                                totalGB: vm.diskTotalGB,
                                samples: vm.diskHistoryPct,
                                accentColor: Color(red: 0.05, green: 0.73, blue: 0.88),
                                isWarning: vm.diskFreeGB < 20.0,
                                isCritical: vm.diskFreeGB < 10.0
                            )
                            .help(L("悬停查看本地实例 NVMe 磁盘空间曲线", "Hover to inspect instance NVMe disk usage"))
                        }
                    }
                }

                if vm.shmTotalGB >= 1.0 || vm.driveTotalGB > 0 {
                    HStack(spacing: 6) {
                        if vm.shmTotalGB >= 1.0 {
                            Text(L(
                                "内存盘可用 \(fmt(vm.shmFreeGB, 1))/\(fmt(vm.shmTotalGB, 0))G",
                                "/dev/shm Free \(fmt(vm.shmFreeGB, 1))/\(fmt(vm.shmTotalGB, 0))G"
                            ))
                        }
                        Spacer()
                        if vm.driveTotalGB > 0 {
                            Text(L(
                                "云盘可用 \(fmt(vm.driveFreeGB, 1))G",
                                "Drive Free \(fmt(vm.driveFreeGB, 1))G"
                            ))
                        }
                    }
                    .font(.system(size: 10.5))
                    .foregroundStyle(.secondary.opacity(0.85))
                    .monospacedDigit()
                    .padding(.horizontal, 2)
                }
            }
        }
        .padding(.top, 2)
    }

    @ViewBuilder
    var usageRows: some View {
        let totalRunning = max(vm.activeCloudSessions.count, vm.activeVMCount)

        HStack(spacing: 0) {
            metricColumn(
                title: L("账户余额", "CU Balance"),
                value: vm.displayRemainingCUText,
                highlight: vm.displayRemainingCU != nil ? .primary : .secondary
            )
            Divider().frame(height: 28)
            metricColumn(
                title: L("扣费速率", "Burn Rate"),
                value: "\(fmt(vm.displayBurnRate)) CU/h",
                highlight: vm.displayBurnRate > 0 ? .orange : .secondary
            )
            Divider().frame(height: 28)
            metricColumn(
                title: L("本次运行", "Uptime"),
                value: vm.formattedUptime,
                highlight: .secondary
            )
        }
        .padding(.vertical, 4)

        if !vm.activeCloudSessions.isEmpty {
            activeSessionsSection
        }

        HStack {
            Text(L("闲置自动释放", "Idle Auto-Sleep"))
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            Picker(L("闲置自动释放", "Idle Auto-Sleep"), selection: Binding(
                get: { vm.idleTimeoutMinutes },
                set: { newVal in Task { await vm.updateIdleTimeoutConfig(newVal) } }
            )) {
                Text(L("15 分钟", "15m")).tag(15)
                Text(L("30 分钟", "30m")).tag(30)
                Text(L("60 分钟", "60m")).tag(60)
                Text(L("关闭", "Off")).tag(0)
            }
            .labelsHidden()
            .controlSize(.small)
            .frame(width: 98, alignment: .trailing)
        }

        if vm.isConnected && vm.idleTimeoutMinutes > 0 {
            Text(vm.formattedIdleRemaining)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }

        Button(role: .destructive) {
            vm.showDisconnectConfirm = true
        } label: {
            HStack(spacing: 5) {
                if vm.isDisconnecting {
                    ProgressView().controlSize(.mini)
                } else {
                    Image(systemName: "power")
                        .font(.caption)
                }
                Text(vm.isDisconnecting
                     ? L("正在释放实例...", "Releasing...")
                     : (totalRunning > 0
                        ? L("释放全部实例 (\(totalRunning) 台运行中)", "Release All Instances (\(totalRunning) Running)")
                        : L("释放全部实例", "Release All Instances")))
            }
            .frame(maxWidth: .infinity)
        }
        .controlSize(.small)
        .disabled(vm.isDisconnecting)
    }

    @ViewBuilder
    var activeSessionsSection: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        let duplicateNames = vm.duplicateDisplayNamesInActiveSessions()

        VStack(alignment: .leading, spacing: 6) {
            Divider().padding(.vertical, 1)

            HStack(spacing: 6) {
                Text(L("运行中显卡 (\(vm.activeCloudSessions.count))", "Running GPUs (\(vm.activeCloudSessions.count))"))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer()
            }

            VStack(spacing: 5) {
                ForEach(vm.activeCloudSessions) { session in
                    activeSessionRow(session, duplicateNames: duplicateNames, palette: palette)
                }
            }
        }
    }

    func activeSessionRow(
        _ session: BridgeSessionItem,
        duplicateNames: Set<String>,
        palette: StudioPalette
    ) -> some View {
        let isManaged = vm.isSessionManaged(session)
        let isSelected = (vm.activeSelectedSession?.endpoint == session.endpoint)
            || (vm.selectedInstanceEndpoint == session.endpoint)
        let isReleasing = vm.releasingEndpoints.contains(session.endpoint)
        let showTag = duplicateNames.contains(session.resolvedDisplayName)
        let displayTitle = showTag
            ? "\(session.resolvedDisplayName) #\(session.shortTag)"
            : session.resolvedDisplayName
        let comfyURL = vm.comfyPublicURLForEndpoint(session.endpoint)
        let localPort = vm.localCanvasPortForEndpoint(session.endpoint)

        let rateText: String = {
            let cu = session.resolvedHourlyCU
            guard cu > 0 else { return "-- CU/h" }
            let formatted = fmt(cu, 2)
            return session.resolvedIsRateEstimated
                ? L("约 \(formatted) CU/h", "~\(formatted) CU/h")
                : "\(formatted) CU/h"
        }()

        let dotColor: Color = {
            if isReleasing { return .orange }
            if isSelected { return vm.isConnected ? .green : .orange }
            return isManaged ? .green.opacity(0.85) : .orange
        }()

        let infoContent = VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 5) {
                StatusDot(color: dotColor)
                Text(displayTitle)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if isSelected {
                    Text(L("当前", "Active"))
                        .font(.system(size: 9.5, weight: .bold))
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                }
            }

            HStack(spacing: 5) {
                Text(rateText)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)

                if let port = localPort {
                    Text("· :\(port)")
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                        .foregroundStyle(Color.green.opacity(0.9))
                        .lineLimit(1)
                } else if !isManaged {
                    Text(L("· 未接入", "· Unattached"))
                        .font(.system(size: 10))
                        .foregroundStyle(.orange)
                        .lineLimit(1)
                }
            }
            .padding(.leading, 13)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())

        return HStack(spacing: 6) {
            if isManaged {
                Button {
                    vm.selectInstance(session)
                } label: {
                    infoContent
                }
                .buttonStyle(.plain)
                .disabled(isReleasing)
                .help(isSelected
                      ? L("当前正在监控与操作 \(session.resolvedDisplayName) (#\(session.shortTag))",
                          "Currently monitoring \(session.resolvedDisplayName) (#\(session.shortTag))")
                      : L("点击切换到 \(session.resolvedDisplayName) (#\(session.shortTag)) 的监控与日志",
                          "Click to switch monitoring & logs to \(session.resolvedDisplayName) (#\(session.shortTag))"))
            } else {
                infoContent
                    .help(L(
                        "云端运行中但尚未接入本客户端控制端；点击右侧「接入」部署并接管",
                        "Running in cloud but not attached to this client yet; click 'Attach' to deploy"
                    ))
            }

            HStack(spacing: 4) {
                if !comfyURL.isEmpty {
                    Button {
                        vm.openComfyUIInBrowser(forEndpoint: session.endpoint)
                    } label: {
                        Image(systemName: "safari")
                            .font(.system(size: 10.5, weight: .semibold))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .fixedSize()
                    .disabled(isReleasing)
                    .help(L(
                        "不切主面板直接打开该卡的 ComfyUI 画布",
                        "Open this GPU's ComfyUI canvas in browser without switching main view"
                    ))
                }

                Button {
                    Task { await vm.wakeColabHeadless(newInstance: false, attachEndpoint: session.endpoint) }
                } label: {
                    Text(isManaged ? L("重载", "Reload") : L("接入", "Attach"))
                        .font(.system(size: 10.5, weight: .medium))
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .fixedSize()
                .disabled(vm.isWakingColab || vm.isDisconnecting || isReleasing)
                .help(isManaged
                      ? L("不退卡、原地热更新云端服务端并重新接管隧道（保留其他运行中实例）",
                          "Hot-reload cloud server in place & reattach tunnel without releasing this GPU")
                      : L("接入此已有云端实例并部署控制端（保留其他运行中实例）",
                          "Attach & deploy server to this cloud instance (keeps other running GPUs)"))

                Button(role: .destructive) {
                    vm.pendingReleaseSession = session
                } label: {
                    if isReleasing {
                        ProgressView()
                            .controlSize(.mini)
                            .frame(width: 22, height: 13)
                    } else {
                        Text(L("关闭", "Close"))
                            .font(.system(size: 10.5, weight: .medium))
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .fixedSize()
                .disabled(isReleasing || vm.isDisconnecting)
                .help(L(
                    "仅销毁此单台实例 (#\(session.shortTag))，不影响其他卡",
                    "Terminate only this instance (#\(session.shortTag)); other GPUs stay running"
                ))
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(isSelected ? Color.accentColor.opacity(colorScheme == .dark ? 0.16 : 0.08) : palette.inputFill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .strokeBorder(isSelected ? Color.accentColor.opacity(0.50) : palette.cardBorder, lineWidth: isSelected ? 1.1 : 0.7)
        )
    }

    func metricColumn(title: String, value: String, highlight: Color) -> some View {
        VStack(spacing: 2) {
            Text(title)
                .font(.caption2)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.system(size: 12, weight: .semibold, design: .rounded))
                .foregroundStyle(highlight)
                .monospacedDigit()
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    func openModelHubRows(palette: StudioPalette) -> some View {
        VStack(spacing: 5) {
            ForEach(vm.sidebarModels) { spec in
                let isSelected = vm.selectedModelId == spec.id
                let isLoaded = vm.loadedModelIds.contains(spec.id) || (vm.loadedModelId == spec.id && vm.modelLoaded)
                Button {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        vm.switchSelectedModel(spec)
                    }
                } label: {
                    HStack(spacing: 9) {
                        Image(systemName: spec.icon)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(isSelected ? .white : Color.accentColor)
                            .frame(width: 26, height: 26)
                            .background(
                                RoundedRectangle(cornerRadius: 6)
                                    .fill(isSelected ? Color.accentColor : Color.accentColor.opacity(0.12))
                            )

                        VStack(alignment: .leading, spacing: 1.5) {
                            HStack(spacing: 5) {
                                Text(spec.name)
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(.primary)
                                    .lineLimit(1)
                                if spec.modality == .comfyUI {
                                    if vm.isComfyWorkspaceSwitching {
                                        Text(L("切换中", "Switching"))
                                            .font(.system(size: 9.5, weight: .bold))
                                            .foregroundStyle(Color.orange)
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 1)
                                            .background(Capsule().fill(Color.orange.opacity(0.15)))
                                    } else if vm.comfyStarting {
                                        Text(L("启动中", "Starting"))
                                            .font(.system(size: 9.5, weight: .bold))
                                            .foregroundStyle(Color.orange)
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 1)
                                            .background(Capsule().fill(Color.orange.opacity(0.15)))
                                    } else if vm.comfyPrewarmState == "warming" {
                                        Text(L("预热中", "Prewarming"))
                                            .font(.system(size: 9.5, weight: .bold))
                                            .foregroundStyle(Color.orange)
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 1)
                                            .background(Capsule().fill(Color.orange.opacity(0.15)))
                                    } else if vm.comfyRunning {
                                        Text(vm.comfyQueueRunning > 0 ? L("渲染中", "Rendering") : L("画布在线", "Canvas Live"))
                                            .font(.system(size: 9.5, weight: .bold))
                                            .foregroundStyle(Color.green)
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 1)
                                            .background(Capsule().fill(Color.green.opacity(0.15)))
                                    }
                                } else if isLoaded {
                                    Text(L("显存常驻", "In VRAM"))
                                        .font(.system(size: 9.5, weight: .bold))
                                        .foregroundStyle(Color.green)
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Capsule().fill(Color.green.opacity(0.15)))
                                }
                            }
                            Text(spec.badge)
                                .font(.system(size: 10.5))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        if isSelected {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(Color.accentColor)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8)
                            .fill(isSelected ? Color.accentColor.opacity(0.11) : palette.inputFill.opacity(0.6))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .strokeBorder(isSelected ? Color.accentColor.opacity(0.55) : Color.clear, lineWidth: 1)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }

        if !vm.loadedModelsDetail.isEmpty {
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Image(systemName: "memorychip.fill")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Color.green)
                    Text(L(
                        "GPU 显存共驻模型 (\(vm.loadedModelsDetail.count))",
                        "Co-Resident in VRAM (\(vm.loadedModelsDetail.count))"
                    ))
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                    Spacer()
                    if vm.loadedModelsDetail.count > 1 {
                        Button(L("全部释放", "Unload All")) {
                            Task { await vm.unloadRemoteModelFromVRAM(modelId: "all") }
                        }
                        .buttonStyle(.borderless)
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(.red)
                        .disabled(vm.isUnloadingModel)
                    }
                }
                ForEach(vm.loadedModelsDetail) { item in
                    HStack(spacing: 6) {
                        StatusDot(color: .green)
                        Text(item.localizedName)
                            .font(.system(size: 11, weight: .medium))
                            .lineLimit(1)
                        Spacer(minLength: 4)
                        if let ctx = item.context_length, ctx > 0 {
                            Text("\(ctx / 1024)K")
                                .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(Color.accentColor)
                                .padding(.horizontal, 4)
                                .padding(.vertical, 1)
                                .background(Capsule().fill(Color.accentColor.opacity(0.12)))
                        }
                        if let gb = item.vram_gb, gb > 0 {
                            Text("~\(fmt(gb, 1))G")
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                        Button {
                            Task { await vm.unloadRemoteModelFromVRAM(modelId: item.id) }
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .help(L("从 GPU 显存卸载 \(item.localizedName)", "Unload \(item.localizedName) from GPU VRAM"))
                        .disabled(vm.isUnloadingModel)
                    }
                    .padding(.horizontal, 7)
                    .padding(.vertical, 4)
                    .background(RoundedRectangle(cornerRadius: 6).fill(palette.inputFill))
                }
            }
            .padding(.top, 2)
        }

        Divider().padding(.vertical, 2)

        if vm.activeModelSpec.modality == .comfyUI {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(vm.isSimpAIProfileSelected
                         ? L("SimpAI 工作台", "SimpAI Studio")
                         : L("画布状态", "Canvas Status"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.isComfyWorkspaceSwitching
                         ? L("切换工作区中...", "Switching...")
                         : (vm.comfyRunning
                            ? ((vm.comfyPublicURL.isEmpty && !vm.sshForwardActive)
                               ? L("在线 · 等待隧道...", "Running · Tunnel Reconnecting...")
                               : (vm.isSimpAIProfileSelected
                                  ? L("在线 (\(vm.sshMainDisplayPort) + \(vm.sshComfyDisplayPort))", "Online (\(vm.sshMainDisplayPort) + \(vm.sshComfyDisplayPort))")
                                  : L("在线 (端口 8188)", "Online (Port 8188)")))
                            : (vm.comfyStarting ? L("部署启动中...", "Starting...") : L("未启动", "Stopped"))))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(
                            !vm.isComfyWorkspaceSwitching && vm.comfyRunning && (!vm.comfyPublicURL.isEmpty || vm.sshForwardActive)
                                ? Color.green
                                : ((vm.isComfyWorkspaceSwitching || vm.comfyRunning || vm.comfyStarting) ? Color.orange : Color.secondary)
                        )
                }
                if vm.comfyStarting || vm.comfyDownloadingWeight {
                    ProgressView(value: vm.comfyProgress, total: 1.0)
                }
                if !vm.isComfyWorkspaceSwitching && vm.isSimpAIProfileSelected && vm.comfyRunning && (!vm.comfyPublicURL.isEmpty || vm.sshForwardActive) {
                    VStack(spacing: 6) {
                        HStack(spacing: 6) {
                            Button {
                                vm.openSimpAIMainInBrowser()
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "safari")
                                    Text(L("SimpAI 主界面", "SimpAI Main"))
                                }
                                .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching)

                            Button {
                                Task { await vm.stopRemoteComfyUI() }
                            } label: {
                                Image(systemName: "stop.fill")
                            }
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                            .help(L("同步状态至云盘并停止 SimpAI 与内置 ComfyUI", "Sync state to Google Drive & stop SimpAI + ComfyUI"))
                        }
                        HStack(spacing: 6) {
                            Button {
                                vm.openSimpAICanvasInBrowser()
                            } label: {
                                Text(L("无限画布", "Canvas"))
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)
                            .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching)

                            Button {
                                vm.openSimpAIEmbeddedComfyInBrowser()
                            } label: {
                                Text(L("内置 ComfyUI", "ComfyUI"))
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)
                            .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching || !vm.isSimpAIEmbeddedComfyReady)
                        }
                    }
                } else {
                    HStack(spacing: 6) {
                        if !vm.isComfyWorkspaceSwitching && vm.comfyRunning && !vm.comfyPublicURL.isEmpty {
                            Button {
                                vm.openComfyUIInBrowser()
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "safari")
                                    Text(L("打开画布", "Open Canvas"))
                                }
                                .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.isComfyWorkspaceSwitching)

                            Button {
                                Task { await vm.stopRemoteComfyUI() }
                            } label: {
                                Image(systemName: "stop.fill")
                            }
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                            .help(L("同步云盘并停止 ComfyUI 进程", "Sync to Google Drive & stop ComfyUI process"))
                        } else if !vm.isComfyWorkspaceSwitching && vm.comfyRunning && vm.comfyPublicURL.isEmpty {
                            Button {
                                Task { await vm.startRemoteComfyUI(forceRestart: true, autoOpenBrowser: true) }
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "arrow.triangle.2.circlepath")
                                    Text(L("重建画布隧道", "Reconnect Tunnel"))
                                }
                                .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)

                            Button {
                                Task { await vm.stopRemoteComfyUI() }
                            } label: {
                                Image(systemName: "stop.fill")
                            }
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                            .help(L("同步云盘并停止 ComfyUI 进程", "Sync to Google Drive & stop ComfyUI process"))
                        } else {
                            Button {
                                Task { await vm.startRemoteComfyUI(forceRestart: false, autoOpenBrowser: true) }
                            } label: {
                                HStack(spacing: 4) {
                                    if vm.comfyStarting || vm.isComfyWorkspaceSwitching {
                                        ProgressView().controlSize(.small)
                                    } else {
                                        Image(systemName: "play.circle.fill")
                                    }
                                    Text(vm.isComfyWorkspaceSwitching
                                         ? L("正在切换...", "Switching...")
                                         : (vm.comfyStarting
                                            ? L("正在部署...", "Deploying...")
                                            : (vm.isSimpAIProfileSelected
                                               ? L("启动 SimpAI 工作台", "Start SimpAI Studio")
                                               : L("启动 ComfyUI 画布", "Start ComfyUI Canvas"))))
                                }
                                .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.regular)
                            .disabled(!vm.isConnected || vm.comfyStarting || vm.isComfyWorkspaceSwitching)
                        }
                    }
                }
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(L("HF 仓库", "HF Repo"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button {
                        if let hfURL = URL(string: "https://huggingface.co/\(vm.activeModelSpec.repoId)") {
                            NSWorkspace.shared.open(hfURL)
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Text(vm.activeModelSpec.repoId)
                                .font(.system(size: 10.5, design: .monospaced))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Image(systemName: "arrow.up.right.square")
                                .font(.system(size: 9.5))
                        }
                        .foregroundStyle(Color.accentColor)
                    }
                    .buttonStyle(.plain)
                    .help(L("在浏览器打开 HuggingFace 模型仓库", "Open HuggingFace model repository in browser"))
                }

                HStack {
                    Text(L("磁盘权重", "Disk Weights"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.allDownloaded
                         ? L("已就绪 \(vm.downloadedCount)/\(vm.totalFileCount) (\(fmt(vm.totalDiskSizeGB, 1)) GB)",
                             "Ready \(vm.downloadedCount)/\(vm.totalFileCount) (\(fmt(vm.totalDiskSizeGB, 1)) GB)")
                         : L("\(vm.downloadedCount)/\(vm.totalFileCount) 个文件",
                             "\(vm.downloadedCount)/\(vm.totalFileCount) files"))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(vm.allDownloaded ? Color.green : Color.secondary)
                        .monospacedDigit()
                }

                DisclosureGroup(
                    L("查看权重分片 (\(vm.modelFiles.count))", "View Weight Shards (\(vm.modelFiles.count))"),
                    isExpanded: $showFileList
                ) {
                    VStack(alignment: .leading, spacing: 6) {
                        ScrollView {
                            VStack(spacing: 4) {
                                ForEach(vm.modelFiles) { file in
                                    HStack(spacing: 5) {
                                        Image(systemName: file.exists ? "checkmark.circle.fill" : "circle.dashed")
                                            .foregroundStyle(file.exists ? Color.green : Color.secondary)
                                            .font(.system(size: 10))
                                        VStack(alignment: .leading, spacing: 1) {
                                            Text(file.name)
                                                .font(.system(size: 10.5, design: .monospaced))
                                                .lineLimit(1)
                                                .truncationMode(.middle)
                                            if let desc = file.localizedDesc, !desc.isEmpty {
                                                Text(desc)
                                                    .font(.system(size: 9.5))
                                                    .foregroundStyle(.secondary)
                                                    .lineLimit(1)
                                            }
                                        }
                                        Spacer()
                                        Text(file.exists ? "\(fmt(file.size_gb, 1))G" : L("未下", "Pending"))
                                            .font(.system(size: 10))
                                            .foregroundStyle(.secondary)
                                            .monospacedDigit()
                                    }
                                    .help(file.localizedDesc ?? file.name)
                                }
                            }
                            .padding(.top, 4)
                        }
                        .frame(maxHeight: 125)

                        HStack(spacing: 6) {
                            Text("HF Token")
                                .font(.system(size: 10.5))
                                .foregroundStyle(.secondary)
                            SecureField(
                                "HF Token",
                                text: $vm.hfToken,
                                prompt: Text(L("可选，加速下载或访问受限仓库", "Optional, faster / gated repos"))
                            )
                            .textFieldStyle(.roundedBorder)
                            .controlSize(.small)
                            .font(.system(size: 11, design: .monospaced))
                        }
                    }
                }
                .font(.caption)

                if vm.activeModelSpec.modality == .llmVLM {
                    let presetKs = [8, 16, 32, 64, 128, 192, 256]
                    let pickerKs = presetKs.contains(vm.contextLengthK)
                        ? presetKs
                        : (presetKs + [vm.contextLengthK]).sorted()

                    HStack {
                        Text(L("上下文长度", "Context Length"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Picker(L("上下文长度", "Context Length"), selection: Binding(
                            get: { vm.contextLengthK },
                            set: { newK in
                                vm.contextLengthK = newK.clamped(to: 4...256)
                                Task { await vm.syncContextLengthToColab(announce: true) }
                            }
                        )) {
                            ForEach(pickerKs, id: \.self) { k in
                                Text(k == 256 ? L("256K (最大)", "256K (Max)") : "\(k)K (\(k * 1024))").tag(k)
                            }
                        }
                        .labelsHidden()
                        .controlSize(.small)
                        .frame(width: 148)
                    }

                    if vm.selectedModelId == "qwen38_27b_gguf",
                       vm.isSelectedModelLoadedInVRAM,
                       vm.loadedContextLengthTokens > 0,
                       vm.loadedContextLengthTokens != vm.contextLengthTokens {
                        Text(L(
                            "当前显存 KV 为 \(vm.loadedContextLengthTokens / 1024)K，点「重新装载」切换至 \(vm.contextLengthK)K",
                            "VRAM KV cache is \(vm.loadedContextLengthTokens / 1024)K; click 'Reload' to apply \(vm.contextLengthK)K"
                        ))
                            .font(.system(size: 10.5))
                            .foregroundStyle(.orange)
                    } else if vm.selectedModelId == "qwen38_27b_gguf", vm.contextLengthK >= 128 {
                        Text(L(
                            "提示：日常对话选 32K/64K 可达峰值 90~110 tok/s；256K 预分配超长槽位约为 80+ tok/s",
                            "Tip: 32K/64K hits peak 90–110 tok/s; 256K pre-allocated context runs at ~80+ tok/s"
                        ))
                            .font(.system(size: 10.5))
                            .foregroundStyle(.secondary)
                    }
                }

                if !vm.isConnected {
                    HStack(spacing: 6) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(.orange)
                        Text(L("Colab 实例离线（已闲置释放或未连接）", "Colab offline (idle-released or disconnected)"))
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(.orange)
                            .lineLimit(1)
                        Spacer(minLength: 4)
                        if vm.cliLoggedIn {
                            Button(vm.isWakingColab ? L("唤醒中...", "Waking...") : L("一键唤醒", "Wake")) {
                                Task { await vm.wakeColabHeadless() }
                            }
                            .controlSize(.mini)
                            .buttonStyle(.borderedProminent)
                            .disabled(vm.isWakingColab)
                        } else if !vm.normalizedBaseURL.isEmpty {
                            Button(L("重连", "Reconnect")) {
                                Task { await vm.checkColabStatus() }
                            }
                            .controlSize(.mini)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.orange.opacity(0.10)))
                }

                if vm.isDownloadingWeights || vm.isLoadingModel {
                    ProgressView(value: vm.modelTaskProgress, total: 1.0)
                }

                HStack(spacing: 6) {
                    Button {
                        Task { await vm.startRemoteDownloadWeights() }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.isDownloadingWeights {
                                ProgressView().controlSize(.small)
                            } else {
                                Image(systemName: "arrow.down.circle")
                            }
                            Text(vm.isDownloadingWeights
                                 ? L("下载中...", "Downloading...")
                                 : (vm.allDownloaded ? L("校验权重", "Verify Weights") : L("下载权重", "Download Weights")))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .controlSize(.regular)
                    .disabled(!vm.isConnected || vm.isDownloadingWeights || vm.isLoadingModel || vm.isUnloadingModel)

                    Button {
                        Task { await vm.loadRemoteModelToVRAM() }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.isLoadingModel {
                                ProgressView().controlSize(.small)
                            } else {
                                Image(systemName: "memorychip")
                            }
                            Text(vm.isLoadingModel
                                 ? L("装载中...", "Loading...")
                                 : (vm.isSelectedModelLoadedInVRAM ? L("重新装载", "Reload") : L("加载到显存", "Load to VRAM")))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.regular)
                    .disabled(!vm.isConnected || vm.isDownloadingWeights || vm.isLoadingModel || vm.isUnloadingModel)

                    if vm.isSelectedModelLoadedInVRAM {
                        Button {
                            Task { await vm.unloadRemoteModelFromVRAM(modelId: vm.selectedModelId) }
                        } label: {
                            Image(systemName: "eject.fill")
                        }
                        .controlSize(.regular)
                        .help(L("将当前模型从 GPU 显存中卸载释放", "Unload active model from GPU VRAM"))
                        .disabled(vm.isUnloadingModel)
                    }
                }
            }
        }
    }

    @ViewBuilder
    var adaptiveParamRows: some View {
        switch vm.activeModelSpec.modality {
        case .comfyUI:
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(L("持久化架构", "Persistence"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.displayComfyPersistenceLabel)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(vm.comfyDrivePersisted ? Color.green : Color.secondary)
                }

                HStack {
                    Text(L("已存节点 / 权重", "Saved Nodes / Weights"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L(
                        "\(vm.comfyCustomNodesCount) 个节点 · \(vm.comfyModelsCount) 个权重",
                        "\(vm.comfyCustomNodesCount) nodes · \(vm.comfyModelsCount) weights"
                    ))
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }

                HStack {
                    Text(L("画布执行队列", "Execution Queue"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L(
                        "运行 \(vm.comfyQueueRunning) · 排队 \(vm.comfyQueuePending)",
                        "Running \(vm.comfyQueueRunning) · Pending \(vm.comfyQueuePending)"
                    ))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(vm.comfyQueueRunning > 0 ? Color.green : .secondary)
                        .monospacedDigit()
                }

                Toggle(L("启动前释放其它常驻模型显存", "Unload other VRAM models before starting"), isOn: $vm.comfyUnloadOthersOnStart)
                    .font(.caption)

                HStack(spacing: 6) {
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
                                Image(systemName: "arrow.triangle.2.circlepath.icloud")
                            }
                            Text((vm.comfySyncingDrive || vm.isSyncingSimpAIState)
                                 ? L("同步中...", "Syncing...")
                                 : L("立即同步云盘", "Sync to Drive"))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .disabled(!vm.isConnected || vm.comfySyncingDrive || vm.isSyncingSimpAIState || vm.isComfyWorkspaceSwitching)

                    Button {
                        Task { await vm.freeRemoteComfyUIVRAM() }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.isFreeingComfyVRAM {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "memorychip")
                            }
                            Text(vm.isFreeingComfyVRAM ? L("释放中...", "Freeing...") : L("清缓存显存", "Free VRAM Cache"))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .disabled(!vm.isConnected || !vm.comfyRunning || vm.isFreeingComfyVRAM || vm.isComfyWorkspaceSwitching)
                }
            }

        case .llmVLM:
            Toggle(L("启用深度思考链 (Thinking Mode)", "Enable Thinking Chain (Thinking Mode)"), isOn: $vm.enableThinking)
                .font(.callout)

            if vm.enableThinking {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(L("思考深度 (Reasoning Effort)", "Reasoning Effort"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(vm.reasoningEffort.uppercased())
                            .font(.system(size: 10, weight: .bold, design: .monospaced))
                            .foregroundStyle(Color.accentColor)
                    }
                    HStack(spacing: 4) {
                        ForEach([
                            ("low", L("精简", "Low")),
                            ("medium", L("均衡", "Med")),
                            ("high", L("深入", "High")),
                            ("xhigh", L("极深", "XHigh"))
                        ], id: \.0) { (key, title) in
                            let active = vm.reasoningEffort == key
                            Button {
                                vm.reasoningEffort = key
                            } label: {
                                Text(title)
                                    .font(.system(size: 10.5, weight: active ? .bold : .medium))
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 3.5)
                                    .background(
                                        RoundedRectangle(cornerRadius: 5)
                                            .fill(active ? Color.accentColor.opacity(0.18) : Color.primary.opacity(0.05))
                                    )
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 5)
                                            .strokeBorder(active ? Color.accentColor.opacity(0.65) : Color.clear, lineWidth: 1)
                                    )
                                    .foregroundStyle(active ? Color.accentColor : Color.secondary)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 5) {
                    Text(L("上下文窗口 (最高 256K)", "Context Window (Up to 256K)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    TextField(
                        "K",
                        value: Binding(
                            get: { vm.contextLengthK },
                            set: { vm.contextLengthK = $0.clamped(to: 4...256) }
                        ),
                        format: .number
                    )
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                    .multilineTextAlignment(.trailing)
                    .frame(width: 50)
                    .onSubmit {
                        Task { await vm.syncContextLengthToColab(announce: true) }
                    }
                    Text("K")
                        .font(.caption.weight(.semibold))
                    Stepper(
                        "",
                        value: Binding(
                            get: { vm.contextLengthK },
                            set: { newK in
                                vm.contextLengthK = newK.clamped(to: 4...256)
                                Task { await vm.syncContextLengthToColab(announce: true) }
                            }
                        ),
                        in: 4...256,
                        step: 4
                    )
                    .labelsHidden()
                    .controlSize(.small)
                }

                Slider(
                    value: Binding(
                        get: { Double(vm.contextLengthK) },
                        set: { vm.contextLengthK = Int(($0 / 4.0).rounded() * 4.0).clamped(to: 4...256) }
                    ),
                    in: 4...256,
                    onEditingChanged: { editing in
                        if !editing {
                            Task { await vm.syncContextLengthToColab(announce: true) }
                        }
                    }
                )

                HStack(spacing: 4) {
                    ForEach([8, 16, 32, 64, 128, 256], id: \.self) { k in
                        let active = vm.contextLengthK == k
                        Button {
                            vm.contextLengthK = k
                            Task { await vm.syncContextLengthToColab(announce: true) }
                        } label: {
                            Text("\(k)K")
                                .font(.system(size: 10, weight: active ? .bold : .medium, design: .monospaced))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 3)
                                .background(
                                    RoundedRectangle(cornerRadius: 5)
                                        .fill(active ? Color.accentColor.opacity(0.18) : Color.primary.opacity(0.05))
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 5)
                                        .strokeBorder(active ? Color.accentColor.opacity(0.65) : Color.clear, lineWidth: 1)
                                )
                                .foregroundStyle(active ? Color.accentColor : Color.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }

                Text(L(
                    "总容量 \(vm.contextLengthTokens) Tokens" + (vm.loadedContextLengthTokens > 0 ? " · 当前已加载 \(vm.loadedContextLengthTokens / 1024)K" : ""),
                    "Capacity \(vm.contextLengthTokens) tokens" + (vm.loadedContextLengthTokens > 0 ? " · Loaded \(vm.loadedContextLengthTokens / 1024)K" : "")
                ))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
            }

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(L("最大输出长度 (含思考链)", "Max Output Tokens (incl. Thinking)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("\(Int(vm.maxNewTokens)) Tokens")
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(
                    value: Binding(
                        get: { vm.maxNewTokens },
                        set: { vm.maxNewTokens = (($0 / 512).rounded() * 512).clamped(to: 1024...65536) }
                    ),
                    in: 1024...65536
                )
            }

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(L("采样温度 (Temperature)", "Temperature"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("\(fmt(vm.temperature, 2)) · Top-P \(fmt(vm.topP, 2)) · Top-K 20")
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(value: $vm.temperature, in: 0.1...1.5)
            }

            Button {
                vm.chatHistory.removeAll()
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "trash")
                        .font(.caption)
                    Text(L("清空多轮对话历史", "Clear Chat History"))
                }
                .frame(maxWidth: .infinity)
            }
            .controlSize(.small)
            .disabled(vm.chatHistory.isEmpty || vm.isGenerating)

        case .image:
            VStack(alignment: .leading, spacing: 4) {
                Text(L("输出画幅", "Output Aspect & Resolution"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Picker(L("画幅", "Resolution"), selection: $vm.selectedImageResolution) {
                    ForEach(vm.activeImageResolutions) { opt in
                        Text(opt.label).tag(opt)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: .infinity)
            }

            if vm.isMiniMaxH3ImageModel {
                HStack {
                    Text(L("采样步数", "Sampling Steps"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L("6 步 (PDD 蒸馏固定)", "6 steps (PDD Distilled)"))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.primary)
                        .monospacedDigit()
                }
                .padding(.vertical, 2)
            } else {
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(L("采样步数", "Sampling Steps"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(L("\(Int(vm.inferenceSteps)) 步", "\(Int(vm.inferenceSteps)) steps"))
                            .font(.caption.weight(.medium))
                            .monospacedDigit()
                    }
                    Slider(
                        value: Binding(
                            get: { vm.inferenceSteps },
                            set: { vm.inferenceSteps = $0.rounded().clamped(to: 4...50) }
                        ),
                        in: 4...50
                    )
                }
            }

            if vm.selectedModelId == "z_image_turbo" && vm.taskModeId == "i2i_edit" {
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(L("重绘幅度", "Denoising Strength"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(fmt(vm.denoisingStrength, 2))
                            .font(.caption.weight(.medium))
                            .monospacedDigit()
                    }
                    Slider(value: $vm.denoisingStrength, in: 0.20...1.0)
                }
            }

            seedAndBatchControls(unitLabelZh: "张")

        case .videoAudio, .video:
            VStack(alignment: .leading, spacing: 4) {
                Text(L("视频分辨率", "Video Resolution"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Picker(L("分辨率", "Resolution"), selection: $vm.selectedVideoResolution) {
                    ForEach(VIDEO_RESOLUTIONS) { opt in
                        Text(opt.label).tag(opt)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: .infinity)
            }

            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(L("视频总帧数 (4~15 秒)", "Total Frames (4–15s)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L(
                        "\(Int(vm.numFrames)) 帧 · 约 \(fmt(vm.numFrames / vm.fps, 1)) 秒",
                        "\(Int(vm.numFrames)) frames · ~\(fmt(vm.numFrames / vm.fps, 1))s"
                    ))
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(
                    value: Binding(
                        get: { vm.numFrames },
                        set: { vm.numFrames = (((($0 - 5) / 17).rounded() * 17) + 5).clamped(to: 90...362) }
                    ),
                    in: 90...362
                )
                HStack(spacing: 4) {
                    ForEach([(90, "4s"), (124, "5s"), (192, "8s"), (243, "10s"), (294, "12s"), (362, "15s")], id: \.0) { frames, tag in
                        let isSel = Int(vm.numFrames) == frames
                        Button {
                            vm.numFrames = Double(frames)
                        } label: {
                            Text(tag)
                                .font(.system(size: 10, weight: isSel ? .semibold : .regular, design: .monospaced))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 2.5)
                                .background(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .fill(isSel ? Color.accentColor.opacity(0.18) : Color.secondary.opacity(0.10))
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .stroke(isSel ? Color.accentColor.opacity(0.55) : Color.clear, lineWidth: 1)
                                )
                                .foregroundStyle(isSel ? Color.accentColor : Color.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(L("采样步数", "Sampling Steps"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L("\(Int(vm.inferenceSteps)) 步", "\(Int(vm.inferenceSteps)) steps"))
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(
                    value: Binding(
                        get: { vm.inferenceSteps },
                        set: { vm.inferenceSteps = (($0 / 5).rounded() * 5).clamped(to: 10...60) }
                    ),
                    in: 10...60
                )
            }

            seedAndBatchControls(unitLabelZh: "条")
        }
    }

    @ViewBuilder
    func seedAndBatchControls(unitLabelZh: String) -> some View {
        HStack {
            Text(L("随机种子", "Seed"))
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            TextField(L("种子", "Seed"), value: $vm.seed, format: .number.grouping(.never))
                .textFieldStyle(.roundedBorder)
                .controlSize(.small)
                .frame(width: 96)
                .disabled(vm.randomizeSeed)
            Toggle(L("随机", "Random"), isOn: $vm.randomizeSeed)
                .toggleStyle(.checkbox)
                .font(.caption)
        }

        HStack(spacing: 8) {
            Text(L("批量连抽", "Batch Size"))
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer(minLength: 8)
            HStack(spacing: 2) {
                ForEach([1, 2, 3, 4], id: \.self) { count in
                    let isSelected = vm.batchCount == count
                    Button {
                        withAnimation(.easeInOut(duration: 0.14)) {
                            vm.batchCount = count
                        }
                    } label: {
                        Text(L("\(count) \(unitLabelZh)", "\(count)×"))
                            .font(.system(size: 11.5, weight: isSelected ? .semibold : .regular))
                            .foregroundStyle(isSelected ? Color.white : Color.primary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 4)
                            .background(
                                RoundedRectangle(cornerRadius: 6)
                                    .fill(isSelected ? Color.accentColor : Color.clear)
                            )
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(2)
            .frame(width: 192)
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(Color.primary.opacity(colorScheme == .dark ? 0.12 : 0.06))
            )
        }
    }


    // MARK: - 右侧独立全高运行日志面板

    func logLineColor(_ rawLine: String, localized: String = "") -> Color {
        let combined = localized.isEmpty ? rawLine : "\(rawLine)\n\(localized)"
        let lower = combined.lowercased()
        if rawLine.contains("❌") || rawLine.contains("🛑")
            || combined.contains("失败") || combined.contains("错误") || combined.contains("异常")
            || combined.contains("拒绝分配") || combined.contains("未找到目标")
            || combined.contains("ERROR") || lower.contains("failed") || lower.contains("error:")
            || lower.contains("exception") || lower.contains("traceback") || lower.contains("timed out")
            || lower.contains("denied") || lower.contains("http 412") || lower.contains("unreachable") {
            return Color(red: 0.98, green: 0.46, blue: 0.46)
        }
        if rawLine.contains("⚠️") || rawLine.contains("❗")
            || combined.contains("警告") || combined.contains("中断") || combined.contains("超时")
            || lower.contains("[warn]") || lower.contains("warning") || lower.contains("timeout") {
            return Color.orange
        }
        if combined.contains("───") {
            return Color(red: 0.46, green: 0.80, blue: 0.98)
        }
        if combined.contains("%") || combined.contains("已装载") || combined.contains("成功") || combined.contains("完成") || combined.contains("已就绪")
            || lower.contains("loaded") || lower.contains("succeeded") || lower.contains("successfully")
            || lower.contains("completed") || lower.contains("ready in vram") || lower.contains("is ready") {
            return Color(red: 0.35, green: 0.92, blue: 0.55)
        }
        return Color(white: 0.87)
    }

    func rightLogPanel(palette: StudioPalette) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            // 实时任务摘要横条
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: isTaskStreaming ? "bolt.horizontal.circle.fill" : "info.circle")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(isTaskStreaming ? Color.accentColor : Color.secondary)
                    .padding(.top, 1)

                VStack(alignment: .leading, spacing: 3) {
                    Text(vm.displayStatusMessage)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.primary)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)

                    if vm.isDownloadingWeights || vm.isLoadingModel {
                        ProgressView(value: vm.modelTaskProgress)
                            .progressViewStyle(.linear)
                            .controlSize(.small)
                    } else if vm.isGenerating && vm.progressValue > 0 {
                        ProgressView(value: vm.progressValue)
                            .progressViewStyle(.linear)
                            .controlSize(.small)
                    }
                }

                Spacer(minLength: 0)
            }
            .padding(10)
            .background(
                RoundedRectangle(cornerRadius: 9)
                    .fill(palette.sidebarCardFill)
                    .overlay(
                        RoundedRectangle(cornerRadius: 9)
                            .strokeBorder(palette.cardBorder, lineWidth: 1)
                    )
            )

            // 全高自适应深色终端流视口
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(Array(vm.liveConsoleLines.enumerated()), id: \.offset) { idx, line in
                            let renderedLine = localizeConsoleLine(line)
                            Text(stripEmoji(renderedLine))
                                .font(.system(size: 11.5, design: .monospaced))
                                .foregroundStyle(logLineColor(line, localized: renderedLine))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                                .id(idx)
                        }
                    }
                    .padding(12)
                }
                .environment(\.colorScheme, .dark)
                .compatScrollIndicatorMargins(.all, 4)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(
                    RoundedRectangle(cornerRadius: 10)
                        .fill(palette.logTerminalFill)
                        .overlay(
                            RoundedRectangle(cornerRadius: 10)
                                .strokeBorder(Color.white.opacity(0.08), lineWidth: 1)
                        )
                )
                .clipShape(RoundedRectangle(cornerRadius: 10))
                .onAppear {
                    if !vm.liveConsoleLines.isEmpty {
                        proxy.scrollTo(vm.liveConsoleLines.count - 1, anchor: .bottom)
                    }
                }
                .compatOnChange(of: vm.liveConsoleLines) { newLines in
                    if !newLines.isEmpty {
                        proxy.scrollTo(newLines.count - 1, anchor: .bottom)
                    }
                }
            }
        }
        .padding(12)
    }

    @ViewBuilder
    func gpuPriorityConfigPopover(palette: StudioPalette) -> some View {
        let rows = vm.orderedGPUPreferenceRows
        let enabledOrderMap: [String: Int] = {
            var map: [String: Int] = [:]
            var rank = 1
            for row in rows where row.pref.enabled {
                map[row.spec.id] = rank
                rank += 1
            }
            return map
        }()
        let enabledCount = enabledOrderMap.count

        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "list.number")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                Text(L("显卡排序与开关", "GPU Priority & Toggles"))
                    .font(.system(size: 13, weight: .bold))
                Spacer()
                Button(L("恢复默认", "Reset")) {
                    vm.resetGPUPreferences()
                }
                .buttonStyle(.borderless)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(Color.accentColor)
            }

            Text(L(
                "关闭的显卡不会出现在选卡列表中；点击「自动按序申请」时将从上到下持续循环尝试，直到申请到显卡或手动点击「停止」。",
                "Disabled GPUs are hidden from the dropdown. \"Auto Request\" continuously loops through enabled GPUs from top to bottom until allocated or stopped."
            ))
            .font(.system(size: 11))
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)

            VStack(spacing: 5) {
                ForEach(Array(rows.enumerated()), id: \.element.spec.id) { index, row in
                    let pref = row.pref
                    let spec = row.spec
                    let rank = enabledOrderMap[spec.id]
                    let isLastEnabled = pref.enabled && enabledCount <= 1

                    HStack(spacing: 7) {
                        Toggle("", isOn: Binding(
                            get: { pref.enabled },
                            set: { newVal in vm.setGPUPreferenceEnabled(id: spec.id, enabled: newVal) }
                        ))
                        .toggleStyle(.checkbox)
                        .labelsHidden()
                        .disabled(isLastEnabled)
                        .help(isLastEnabled
                              ? L("至少需保留 1 张可用显卡", "At least one GPU must stay enabled")
                              : L("开启或关闭 \(spec.shortName)", "Enable or disable \(spec.shortName)"))

                        Text(rank.map { "\($0)" } ?? "—")
                            .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                            .foregroundStyle(rank != nil ? Color.accentColor : Color.secondary.opacity(0.6))
                            .frame(width: 18, height: 18)
                            .background(
                                RoundedRectangle(cornerRadius: 4)
                                    .fill(rank != nil
                                          ? Color.accentColor.opacity(colorScheme == .dark ? 0.20 : 0.12)
                                          : Color.primary.opacity(0.05))
                            )

                        VStack(alignment: .leading, spacing: 1) {
                            Text(spec.shortName)
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(pref.enabled ? Color.primary : Color.secondary)
                                .strikethrough(!pref.enabled)
                            Text(String(format: "~%.1f CU/h", locale: Locale(identifier: "en_US_POSIX"), spec.estimatedCUHourly))
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }

                        Spacer(minLength: 6)

                        HStack(spacing: 2) {
                            Button {
                                vm.moveGPUPreference(id: spec.id, direction: -1)
                            } label: {
                                Image(systemName: "chevron.up")
                                    .font(.system(size: 10, weight: .semibold))
                                    .frame(width: 20, height: 20)
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                            .disabled(index == 0)
                            .help(L("上移一位", "Move up"))

                            Button {
                                vm.moveGPUPreference(id: spec.id, direction: 1)
                            } label: {
                                Image(systemName: "chevron.down")
                                    .font(.system(size: 10, weight: .semibold))
                                    .frame(width: 20, height: 20)
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                            .disabled(index >= rows.count - 1)
                            .help(L("下移一位", "Move down"))
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(
                        RoundedRectangle(cornerRadius: 7)
                            .fill(pref.enabled ? palette.inputFill : Color.primary.opacity(0.03))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 7)
                            .strokeBorder(palette.cardBorder, lineWidth: 0.7)
                    )
                    .opacity(pref.enabled ? 1.0 : 0.72)
                }
            }
        }
        .padding(14)
        .frame(width: 312)
    }
}

private struct FullWidthPopUpButton: NSViewRepresentable {
    let items: [(id: String, title: String)]
    @Binding var selection: String

    func makeCoordinator() -> Coordinator {
        Coordinator(selection: $selection)
    }

    func makeNSView(context: Context) -> NSPopUpButton {
        let button = NSPopUpButton(frame: .zero, pullsDown: false)
        button.isBordered = true
        button.controlSize = .regular
        button.font = NSFont.systemFont(ofSize: 12.5, weight: .medium)
        button.alignment = .left
        if let cell = button.cell as? NSPopUpButtonCell {
            cell.alignment = .left
            cell.lineBreakMode = .byTruncatingTail
        }
        button.setContentHuggingPriority(.defaultLow, for: .horizontal)
        button.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        button.target = context.coordinator
        button.action = #selector(Coordinator.selectionChanged(_:))
        syncMenu(button)
        return button
    }

    func updateNSView(_ nsView: NSPopUpButton, context: Context) {
        context.coordinator.selection = $selection
        syncMenu(nsView)
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: NSPopUpButton, context: Context) -> CGSize? {
        let intrinsic = nsView.intrinsicContentSize
        let height = intrinsic.height > 0 ? intrinsic.height : 26
        if let width = proposal.width, width.isFinite {
            return CGSize(width: max(80, width), height: height)
        }
        return CGSize(width: max(80, intrinsic.width), height: height)
    }

    private func syncMenu(_ button: NSPopUpButton) {
        let currentTitles = button.itemArray.map { $0.title }
        let targetTitles = items.map { $0.title }
        if currentTitles != targetTitles {
            button.removeAllItems()
            for item in items {
                button.addItem(withTitle: item.title)
                button.lastItem?.representedObject = item.id
            }
        } else {
            for (idx, item) in items.enumerated() where idx < button.itemArray.count {
                button.itemArray[idx].representedObject = item.id
            }
        }
        let normalized = ColabGPUSpec.normalizeChoice(selection)
        if let idx = items.firstIndex(where: { $0.id == normalized }),
           button.indexOfSelectedItem != idx {
            button.selectItem(at: idx)
        }
    }

    final class Coordinator: NSObject {
        var selection: Binding<String>

        init(selection: Binding<String>) {
            self.selection = selection
        }

        @objc func selectionChanged(_ sender: NSPopUpButton) {
            guard let id = sender.selectedItem?.representedObject as? String else { return }
            if selection.wrappedValue != id {
                selection.wrappedValue = id
            }
        }
    }
}

