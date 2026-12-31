// iOS Forensic Lab for Mac: a native window around the local web interface.
// Starts the bundled Python server on 127.0.0.1, shows it in a WKWebView and stops it on quit.
import Cocoa
import WebKit

let appName = "iOS Forensic Lab"

final class Server {
    private let process = Process()
    private let input = Pipe()                      // closes when this app ends, which makes the server exit
    let port: Int
    var ended: ((String) -> Void)?
    private var log = Data()
    private let lock = NSLock()

    init() { port = Server.freePort(preferred: 8765) }

    static func freePort(preferred: Int) -> Int {
        for want in [preferred, 0] {
            let fd = socket(AF_INET, SOCK_STREAM, 0)
            defer { close(fd) }
            var addr = sockaddr_in()
            addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
            addr.sin_family = sa_family_t(AF_INET)
            addr.sin_port = in_port_t(want).bigEndian
            addr.sin_addr.s_addr = inet_addr("127.0.0.1")
            var size = socklen_t(MemoryLayout<sockaddr_in>.size)
            let ok = withUnsafeMutablePointer(to: &addr) { p in
                p.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, size) == 0 && getsockname(fd, $0, &size) == 0 }
            }
            if ok { return Int(in_port_t(bigEndian: addr.sin_port)) }
        }
        return preferred
    }

    func start() throws {
        let res = Bundle.main.resourceURL!
        var env = ProcessInfo.processInfo.environment
        for k in env.keys where k.hasPrefix("PYTHON") || k.hasPrefix("DYLD_") { env[k] = nil }
        env["PATH"] = res.appendingPathComponent("bin").path + ":/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        process.executableURL = res.appendingPathComponent("python/bin/python3")
        process.arguments = ["-m", "iflab", "--no-browser", "--exit-with-parent", "--port", String(port)]
        process.currentDirectoryURL = res.appendingPathComponent("app")
        process.environment = env
        process.standardInput = input
        let out = Pipe()
        process.standardOutput = out
        process.standardError = out
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            guard let self else { return }
            if d.isEmpty { h.readabilityHandler = nil; return }
            self.lock.lock(); self.log.append(d); if self.log.count > 40_000 { self.log.removeFirst(self.log.count - 20_000) }; self.lock.unlock()
        }
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { guard let self else { return }; self.ended?(self.tail) }
        }
        try process.run()
    }

    var tail: String { lock.lock(); defer { lock.unlock() }; return String(decoding: log.suffix(1500), as: UTF8.self) }

    func stop() {
        ended = nil
        try? input.fileHandleForWriting.close()
        let until = Date().addingTimeInterval(3)
        while process.isRunning && Date() < until { usleep(50_000) }
        if process.isRunning { process.terminate() }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate,
                         WKScriptMessageHandlerWithReply, NSWindowDelegate {
    let server = Server()
    var window: NSWindow!
    var web: WKWebView!
    var extra: [NSWindow] = []
    var saved: [ObjectIdentifier: URL] = [:]
    var base: URL { URL(string: "http://127.0.0.1:\(server.port)/")! }

    func applicationDidFinishLaunching(_ n: Notification) {
        buildMenu()
        let conf = WKWebViewConfiguration()
        conf.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "iflabPick")
        web = makeWeb(conf)
        window = makeWindow(web, title: appName, size: NSSize(width: 1320, height: 860))
        window.minSize = NSSize(width: 760, height: 560)
        window.setFrameAutosaveName("Main")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        server.ended = { [weak self] tail in self?.fail("The analysis engine stopped.", tail) }
        do { try server.start() } catch { fail("The analysis engine could not start.", error.localizedDescription); return }
        waitForServer(Date().addingTimeInterval(40))
    }

    func waitForServer(_ until: Date) {
        var r = URLRequest(url: base.appendingPathComponent("static/favicon.svg"))
        r.timeoutInterval = 1
        URLSession.shared.dataTask(with: r) { [weak self] _, resp, _ in
            DispatchQueue.main.async {
                guard let self else { return }
                if (resp as? HTTPURLResponse)?.statusCode == 200 { self.web.load(URLRequest(url: URL(string: ProcessInfo.processInfo.environment["IFLAB_START_PATH"] ?? "", relativeTo: self.base) ?? self.base)) }
                else if Date() < until { DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { self.waitForServer(until) } }
                else { self.fail("The analysis engine did not answer.", self.server.tail) }
            }
        }.resume()
    }

    // Test hook: IFLAB_SNAPSHOT=/path/file.png saves a picture of the first page after it has loaded, then quits
    func webView(_ v: WKWebView, didFinish n: WKNavigation!) {
        guard v === web, let path = ProcessInfo.processInfo.environment["IFLAB_SNAPSHOT"] else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) {
            v.takeSnapshot(with: nil) { img, _ in
                if let t = img?.tiffRepresentation, let png = NSBitmapImageRep(data: t)?.representation(using: .png, properties: [:]) { try? png.write(to: URL(fileURLWithPath: path)) }
                NSApp.terminate(nil)
            }
        }
    }

    func fail(_ title: String, _ detail: String) {
        let a = NSAlert(); a.alertStyle = .critical; a.messageText = title
        a.informativeText = detail.isEmpty ? "Quit the app and open it again." : detail
        a.runModal(); NSApp.terminate(nil)
    }

    // ---- windows
    func makeWeb(_ conf: WKWebViewConfiguration) -> WKWebView {
        let w = WKWebView(frame: .zero, configuration: conf)
        w.navigationDelegate = self; w.uiDelegate = self
        w.allowsBackForwardNavigationGestures = true; w.allowsMagnification = true
        return w
    }
    func makeWindow(_ v: WKWebView, title: String, size: NSSize) -> NSWindow {
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: [.titled, .closable, .miniaturizable, .resizable],
                         backing: .buffered, defer: false)
        w.title = title; w.contentView = v; w.center(); w.isReleasedWhenClosed = false; w.delegate = self
        return w
    }
    func windowWillClose(_ n: Notification) {
        guard let w = n.object as? NSWindow else { return }
        if w === window { NSApp.terminate(nil) } else { extra.removeAll { $0 === w } }
    }

    // ---- quitting while a job runs
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard server.ended != nil, web?.url?.host == "127.0.0.1" else { return .terminateNow }
        web.evaluateJavaScript("document.querySelectorAll('.job-pill').length") { [weak self] n, _ in
            guard let self else { return }
            if (n as? Int ?? 0) > 0 {
                let a = NSAlert(); a.messageText = "A job is still running"
                a.informativeText = "Quitting stops it. Steps that already finished stay in the case."
                a.addButton(withTitle: "Keep Running"); a.addButton(withTitle: "Quit Anyway")
                if a.runModal() == .alertFirstButtonReturn {
                    self.window.makeKeyAndOrderFront(nil); NSApp.reply(toApplicationShouldTerminate: false); return
                }
            }
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }
    func applicationWillTerminate(_ n: Notification) { server.stop() }
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows v: Bool) -> Bool { window?.makeKeyAndOrderFront(nil); return true }

    // ---- navigation: only this computer inside the app, everything else in the browser
    func isLocal(_ u: URL) -> Bool { u.scheme == "http" && (u.host == "127.0.0.1" || u.host == "localhost") }
    func webView(_ v: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { return decisionHandler(.cancel) }
        if isLocal(u) || u.scheme == "about" || u.scheme == "blob" { return decisionHandler(a.shouldPerformDownload ? .download : .allow) }
        if a.navigationType == .linkActivated, ["http", "https"].contains(u.scheme ?? "") { NSWorkspace.shared.open(u) }
        decisionHandler(.cancel)
    }
    func webView(_ v: WKWebView, decidePolicyFor r: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disp = (r.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        decisionHandler(disp.lowercased().hasPrefix("attachment") || !r.canShowMIMEType ? .download : .allow)
    }
    func webView(_ v: WKWebView, createWebViewWith conf: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard let u = a.request.url else { return nil }
        guard isLocal(u) else { if ["http", "https"].contains(u.scheme ?? "") { NSWorkspace.shared.open(u) }; return nil }
        let w = makeWeb(conf), win = makeWindow(w, title: appName, size: NSSize(width: 1100, height: 800))
        extra.append(win); win.makeKeyAndOrderFront(nil)
        return w
    }
    func webViewWebContentProcessDidTerminate(_ v: WKWebView) { v.reload() }

    // ---- downloads go to the Downloads folder and are shown in Finder
    func webView(_ v: WKWebView, navigationAction: WKNavigationAction, didBecome d: WKDownload) { d.delegate = self }
    func webView(_ v: WKWebView, navigationResponse: WKNavigationResponse, didBecome d: WKDownload) { d.delegate = self }
    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename name: String, completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let n = name as NSString
        var url = dir.appendingPathComponent(name), i = 2
        while FileManager.default.fileExists(atPath: url.path) {
            url = dir.appendingPathComponent("\(n.deletingPathExtension) \(i)" + (n.pathExtension.isEmpty ? "" : ".\(n.pathExtension)")); i += 1
        }
        saved[ObjectIdentifier(d)] = url
        completionHandler(url)
    }
    func downloadDidFinish(_ d: WKDownload) { if let u = saved.removeValue(forKey: ObjectIdentifier(d)) { NSWorkspace.shared.activateFileViewerSelecting([u]) } }
    func download(_ d: WKDownload, didFailWithError e: Error, resumeData: Data?) {
        let a = NSAlert(); a.messageText = "The file could not be saved"; a.informativeText = e.localizedDescription; a.runModal()
    }

    // ---- file and folder pickers for the web page (main page of this app only)
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage, replyHandler: @escaping (Any?, String?) -> Void) {
        guard m.frameInfo.isMainFrame, m.frameInfo.securityOrigin.host == "127.0.0.1", m.frameInfo.securityOrigin.port == server.port else { return replyHandler(nil, nil) }
        let p = NSOpenPanel(), kind = m.body as? String ?? "file", folder = kind != "file"
        p.canChooseDirectories = folder; p.canChooseFiles = kind != "folder"; p.prompt = "Choose"
        if folder { p.directoryURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/MobileSync/Backup") }
        p.beginSheetModal(for: window) { r in replyHandler(r == .OK ? p.url?.path : nil, nil) }
    }

    // ---- menu
    @objc func home() { web.load(URLRequest(url: base)) }
    @objc func newAcquisition() { web.load(URLRequest(url: base.appendingPathComponent("acquire"))) }
    var front: WKWebView { (NSApp.keyWindow?.contentView as? WKWebView) ?? web }
    @objc func back() { front.goBack() }
    @objc func forward() { front.goForward() }
    @objc func reloadPage() { front.reload() }
    @objc func zoomIn() { front.pageZoom = min(2, front.pageZoom + 0.1) }
    @objc func zoomOut() { front.pageZoom = max(0.6, front.pageZoom - 0.1) }
    @objc func zoomReset() { front.pageZoom = 1 }
    @objc func printPage() { front.printOperation(with: .shared).runModal(for: NSApp.keyWindow ?? window, delegate: nil, didRun: nil, contextInfo: nil) }
    @objc func openData() { NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("iFLab-cases")) }

    func buildMenu() {
        let bar = NSMenu()
        func menu(_ title: String, _ items: [(String, Selector?, String)]) {
            let m = NSMenu(title: title)
            for (t, s, k) in items { t == "-" ? m.addItem(.separator()) : { m.addItem(withTitle: t, action: s, keyEquivalent: k) }() }
            let i = NSMenuItem(); i.submenu = m; bar.addItem(i)
        }
        menu(appName, [("About \(appName)", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""), ("-", nil, ""),
                       ("Hide \(appName)", #selector(NSApplication.hide(_:)), "h"), ("-", nil, ""), ("Quit \(appName)", #selector(NSApplication.terminate(_:)), "q")])
        menu("File", [("New Acquisition", #selector(newAcquisition), "n"), ("Show Case Folder", #selector(openData), ""), ("-", nil, ""),
                      ("Print…", #selector(printPage), "p"), ("Close Window", #selector(NSWindow.performClose(_:)), "w")])
        menu("Edit", [("Undo", Selector(("undo:")), "z"), ("Redo", Selector(("redo:")), "Z"), ("-", nil, ""), ("Cut", #selector(NSText.cut(_:)), "x"),
                      ("Copy", #selector(NSText.copy(_:)), "c"), ("Paste", #selector(NSText.paste(_:)), "v"), ("Select All", #selector(NSText.selectAll(_:)), "a")])
        menu("View", [("Cases", #selector(home), "0"), ("Back", #selector(back), "["), ("Forward", #selector(forward), "]"), ("Reload", #selector(reloadPage), "r"), ("-", nil, ""),
                      ("Zoom In", #selector(zoomIn), "+"), ("Zoom Out", #selector(zoomOut), "-"), ("Actual Size", #selector(zoomReset), "")])
        menu("Window", [("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"), ("Zoom", #selector(NSWindow.performZoom(_:)), "")])
        NSApp.mainMenu = bar
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
