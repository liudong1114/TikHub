import Cocoa
import WebKit

@MainActor
final class TikHubDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var pythonProcess: Process?
    private var stdoutBuffer = ""
    private var loadedApp = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        if let iconURL = Bundle.main.resourceURL?.appendingPathComponent("AppIcon.png"),
           let iconImg = NSImage(contentsOf: iconURL) {
            NSApp.applicationIconImage = iconImg
        }
        setupMainMenu()
        setupWindow()
        // Purge any legacy disk cache from earlier versions
        WKWebsiteDataStore.default().removeData(
            ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(),
            modifiedSince: .distantPast
        ) {}
        startBackend()
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        stopBackend()
    }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // App menu
        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于 TikHub", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出 TikHub", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        // Edit menu (required for copy/paste in input fields)
        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        // View menu
        let viewMenuItem = NSMenuItem()
        let viewMenu = NSMenu(title: "视图")
        viewMenu.addItem(withTitle: "重新加载", action: #selector(reloadPage), keyEquivalent: "r")
        viewMenuItem.submenu = viewMenu
        mainMenu.addItem(viewMenuItem)

        // Window menu
        let windowMenuItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenuItem.submenu = windowMenu
        mainMenu.addItem(windowMenuItem)

        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadPage() {
        webView.reload()
    }

    private func setupWindow() {
        let frame = NSRect(x: 0, y: 0, width: 1100, height: 760)
        window = NSWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "TikHub"
        window.titleVisibility = .hidden
        window.minSize = NSSize(width: 460, height: 620)
        window.backgroundColor = NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark
                ? NSColor(calibratedRed: 0.078, green: 0.078, blue: 0.086, alpha: 1.0)
                : NSColor(calibratedRed: 0.961, green: 0.961, blue: 0.969, alpha: 1.0)
        }
        window.titlebarAppearsTransparent = true
        window.isMovableByWindowBackground = true
        window.center()
        window.setFrameAutosaveName("TikHubMainWindow")

        let config = WKWebViewConfiguration()
        // Zero-disk RAM-only cache for images & GIFs so closing the window leaves zero cache bloat
        config.websiteDataStore = .nonPersistent()
        webView = WKWebView(frame: frame, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")

        let splashHTML = """
        <!DOCTYPE html>
        <html lang="zh-CN"><head><meta charset="UTF-8">
        <style>
          body { margin:0; height:100vh; display:flex; align-items:center; justify-content:center;
                 background:#f5f5f7; color:#6e6e73;
                 font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC",sans-serif; }
          @media (prefers-color-scheme: dark) {
            body { background:#141416; color:#98989d; }
          }
          .box { text-align:center; }
          .spinner { width:24px; height:24px; border:2.5px solid rgba(0,122,255,0.2); border-top-color:#007aff;
                     border-radius:50%; margin:0 auto 12px; animation:spin .8s linear infinite; }
          @keyframes spin { to { transform:rotate(360deg); } }
          p { margin:0; font-size:13px; font-weight:500; }
        </style></head>
        <body><div class="box"><div class="spinner"></div><p>正在启动 TikHub…</p></div></body>
        </html>
        """
        webView.loadHTMLString(splashHTML, baseURL: nil)

        window.contentView = webView
        window.makeKeyAndOrderFront(nil)
    }

    private func resolveBackendScript() -> URL? {
        if let resURL = Bundle.main.resourceURL {
            let bundled = resURL.appendingPathComponent("backend/app.py")
            if FileManager.default.fileExists(atPath: bundled.path) {
                return bundled
            }
        }
        let devFallback = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("app.py")
        if FileManager.default.fileExists(atPath: devFallback.path) {
            return devFallback
        }
        return nil
    }

    private func resolveDatabasePath() -> String {
        let fm = FileManager.default
        let supportDir = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        let appDir = supportDir.appendingPathComponent("TikHub", isDirectory: true)
        try? fm.createDirectory(at: appDir, withIntermediateDirectories: true)
        return appDir.appendingPathComponent("tikhub.db").path
    }

    private func startBackend() {
        guard let scriptURL = resolveBackendScript() else {
            showError("找不到后端程序（app.py），请重新构建 TikHub.app。")
            return
        }

        let dbPath = resolveDatabasePath()
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.currentDirectoryURL = scriptURL.deletingLastPathComponent()
        proc.arguments = [
            "-u",
            scriptURL.path,
            "--host", "127.0.0.1",
            "--port", "0",
            "--no-open",
            "--ready-marker",
            "--db-path", dbPath,
        ]

        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        proc.standardOutput = stdoutPipe
        proc.standardError = stderrPipe

        stdoutPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let chunk = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async {
                self?.consumeStdout(chunk)
            }
        }

        proc.terminationHandler = { [weak self] finishedProc in
            stdoutPipe.fileHandleForReading.readabilityHandler = nil
            let errData = stderrPipe.fileHandleForReading.readDataToEndOfFile()
            let errText = String(data: errData, encoding: .utf8) ?? ""
            DispatchQueue.main.async {
                guard let self = self, !self.loadedApp, finishedProc.terminationStatus != 0 else { return }
                self.showError("本地服务启动失败：\n\(errText)")
            }
        }

        do {
            try proc.run()
            self.pythonProcess = proc
        } catch {
            showError("无法启动 Python 后端：\(error.localizedDescription)")
        }
    }

    private func consumeStdout(_ chunk: String) {
        stdoutBuffer += chunk
        for line in stdoutBuffer.components(separatedBy: .newlines) {
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.hasPrefix("TIKHUB_READY ") {
                let rawStr = String(trimmed.dropFirst("TIKHUB_READY ".count))
                let sep = rawStr.contains("?") ? "&" : "?"
                let urlStr = rawStr + sep + "desktop=1"
                if !loadedApp, let url = URL(string: urlStr) {
                    loadedApp = true
                    webView.load(URLRequest(url: url))
                }
            }
        }
    }

    private func stopBackend() {
        guard let proc = pythonProcess, proc.isRunning else { return }
        proc.terminate()
        let deadline = Date().addingTimeInterval(1.2)
        while proc.isRunning && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.05)
        }
        if proc.isRunning {
            kill(proc.processIdentifier, SIGKILL)
        }
        pythonProcess = nil
    }

    private func showError(_ message: String) {
        let escaped = message
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\n", with: "<br>")
        let html = """
        <!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
        <style>body{margin:0;padding:32px;font-family:-apple-system,sans-serif;background:#f7f6f3;color:#1f1f1d;}
        .card{max-width:520px;margin:80px auto;background:#fff;border:1px solid #e6e2d8;border-radius:16px;padding:24px;}
        h2{margin:0 0 10px;} p{margin:0;color:#5c5b57;font-size:13.5px;line-height:1.6;}</style>
        </head><body><div class="card"><h2>TikHub 启动遇到问题</h2><p>\(escaped)</p></div></body></html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    // Open target="_blank" links in default macOS browser
    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    // Route any non-localhost navigation to external browser
    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void
    ) {
        if let url = navigationAction.request.url,
           let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https"),
           url.host != "127.0.0.1" && url.host != "localhost" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = TikHubDelegate()
    app.delegate = delegate
    app.run()
}
