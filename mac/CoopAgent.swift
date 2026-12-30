// Co-op Agent.app: runs `python -m agent serve` so no terminal has to stay open.
//
// The dashboard opens in a Chrome window of its own, not in a web view here: its Start, Open and
// Fill buttons talk to the Chrome extension, which only a page inside Chrome can do.
//
// If a server is already running (you started one in a terminal) the app uses it, and starts its
// own once that one is gone. Build and install with mac/build.sh.
import AppKit
import ServiceManagement

let defaults = UserDefaults.standard      // any of these can be given on the command line: -Port 8799
let info = Bundle.main.infoDictionary ?? [:]
let root = URL(fileURLWithPath: defaults.string(forKey: "CoopRoot") ?? info["CoopRoot"] as? String ?? "")
let port = defaults.string(forKey: "Port") ?? "8765"
let base = URL(string: "http://127.0.0.1:\(port)")!
let logFile = URL(fileURLWithPath: defaults.string(forKey: "LogFile")
                  ?? NSHomeDirectory() + "/Library/Logs/Co-op Agent.log")
let chromeID = "com.google.Chrome"

enum State: Equatable { case starting, running, external, stopped, portTaken, failed(String) }

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let poll: TimeInterval = 3
    var state = State.starting { didSet { if state != oldValue { refresh() } } }
    var server: Process?
    var startedAt = Date.distantPast
    var wanted = true                 // false after Stop: don't start it again
    var quickExits = 0                // exits soon after starting, in a row
    var misses = 0                    // checks in a row with nobody on the port
    var sawExternal = false
    var openWhenReady = false
    var quitting = false
    var scrape: (next: Date, running: Bool)?
    var counts = ""

    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    let scrapeLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    let countLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    lazy var toggleItem = entry("Stop Server", #selector(toggleServer))
    lazy var restartItem = entry("Restart Server", #selector(restartServer))
    lazy var loginItem = entry("Open at Login", #selector(toggleLogin))

    func entry(_ title: String, _ action: Selector, _ key: String = "") -> NSMenuItem {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
        i.target = self
        return i
    }

    // MARK: launch and quit

    func applicationDidFinishLaunching(_ note: Notification) {
        let event = NSAppleEventManager.shared().currentAppleEvent
        let atLogin = event?.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue == OSType(keyAELaunchedAsLogInItem)
        openWhenReady = !atLogin && (defaults.object(forKey: "OpenDashboard") == nil || defaults.bool(forKey: "OpenDashboard"))
        buildMenus()
        refresh()
        check()
        let t = Timer(timeInterval: poll, repeats: true) { [weak self] _ in self?.check() }
        let clock = Timer(timeInterval: 1, repeats: true) { [weak self] _ in self?.drawScrape() }
        RunLoop.main.add(t, forMode: .common)          // .common: keeps going while the menu is open
        RunLoop.main.add(clock, forMode: .common)
    }

    /// Clicking the Dock icon, or opening the app again from Spotlight.
    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openDashboard()
        return false
    }

    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        quitting = true
        guard server != nil else { return .terminateNow }
        stopServer { NSApp.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }

    // MARK: the server

    func startServer() {
        guard server == nil, !quitting else { return }
        let python = root.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            return fail("There's no Python environment at \(python.path). If you moved the project folder, run mac/build.sh again from its new place.")
        }
        let p = Process()
        p.executableURL = python
        p.arguments = ["-m", "agent", "serve"]
        p.currentDirectoryURL = root
        var env = ProcessInfo.processInfo.environment
        // apps don't get the shell's PATH, and résumés are built with tectonic / latexmk
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/Library/TeX/texbin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        env["PYTHONUNBUFFERED"] = "1"
        env["COOP_AGENT_APP"] = "1"          // the server stops by itself if this app dies
        env["COOP_AGENT_PORT"] = port
        p.environment = env
        p.standardInput = FileHandle.nullDevice
        if let log = openLog() { p.standardOutput = log; p.standardError = log }
        p.terminationHandler = { [weak self] p in DispatchQueue.main.async { self?.exited(p) } }
        do { try p.run() } catch { return fail("Couldn't start the server: \(error.localizedDescription)") }
        server = p
        startedAt = Date()
        state = .starting
    }

    func exited(_ p: Process) {
        guard p === server else { return }
        server = nil
        scrape = nil
        misses = 0
        guard wanted, !quitting else { return }
        quickExits = Date().timeIntervalSince(startedAt) < 30 ? quickExits + 1 : 1
        if quickExits >= 3 { return fail("The server keeps stopping right after it starts. The log says why.") }
        state = .starting                    // the next check starts it again
    }

    func stopServer(then done: @escaping () -> Void = {}) {
        guard let p = server else { return done() }
        p.terminate()
        DispatchQueue.global().async {
            let limit = Date().addingTimeInterval(6)       // lets a request in progress finish
            while p.isRunning && Date() < limit { usleep(100_000) }
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }
            p.waitUntilExit()
            // .modalPanel: the mode the app runs in while it waits to quit
            RunLoop.main.perform(inModes: [.common, .modalPanel]) {
                if self.server === p { self.server = nil }
                done()
            }
            CFRunLoopWakeUp(CFRunLoopGetMain())
        }
    }

    func fail(_ why: String) {
        wanted = false
        openWhenReady = false
        state = .failed(why)
        RunLoop.main.perform { self.alert(why) }       // on its own turn: a modal alert would hold up the main queue
    }

    func alert(_ why: String) {
        NSApp.activate(ignoringOtherApps: true)
        let a = NSAlert()
        a.messageText = "Co-op Agent isn't running"
        a.informativeText = why
        a.addButton(withTitle: "Show Log")
        a.addButton(withTitle: "Close")
        if a.runModal() == .alertFirstButtonReturn { showLog() }
    }

    func openLog() -> FileHandle? {
        let fm = FileManager.default
        if let size = try? fm.attributesOfItem(atPath: logFile.path)[.size] as? Int, size > 5_000_000 {
            let old = logFile.appendingPathExtension("old")
            try? fm.removeItem(at: old)
            try? fm.moveItem(at: logFile, to: old)
        }
        if !fm.fileExists(atPath: logFile.path) {
            fm.createFile(atPath: logFile.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        // append mode, so the server and anything it runs never overwrite each other's lines
        let fd = open(logFile.path, O_WRONLY | O_APPEND)
        guard fd >= 0 else { return nil }
        let h = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        h.write("\n--- \(Date().formatted(date: .abbreviated, time: .standard)): starting the server\n".data(using: .utf8)!)
        return h
    }

    // MARK: is it up?

    var token: String {
        ((try? String(contentsOf: root.appendingPathComponent("data/token"), encoding: .utf8)) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// GET a JSON object. `status` is 0 when nothing listens on the port, -1 when something does but didn't answer.
    func get(_ path: String, _ done: @escaping (_ status: Int, _ json: [String: Any]) -> Void) {
        var r = URLRequest(url: base.appendingPathComponent(path), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10)
        r.setValue(token, forHTTPHeaderField: "X-Agent-Token")
        URLSession.shared.dataTask(with: r) { data, response, error in
            let refused = (error as? URLError)?.code == .cannotConnectToHost
            let status = (response as? HTTPURLResponse)?.statusCode ?? (refused ? 0 : -1)
            let json = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async { done(status, json ?? [:]) }
        }.resume()
    }

    var checking = false
    func check() {
        guard !checking, !quitting else { return }
        checking = true
        get("api/activity") { [self] status, json in
            checking = false
            guard !quitting else { return }
            if status == 200, let s = json["scrape"] as? [String: Any] {
                misses = 0
                sawExternal = server == nil
                scrape = (Date(timeIntervalSince1970: (s["next_at"] as? Double ?? 0) / 1000), s["running"] as? Bool ?? false)
                state = server == nil ? .external : .running
                if openWhenReady { openWhenReady = false; openDashboard() }
                return
            }
            if status == -1 { return }                 // busy: keep what we knew
            scrape = nil
            if status > 0 {                            // someone answers, but it isn't this agent
                if server == nil { state = .portTaken }
                return
            }
            misses += 1
            if server != nil { state = .starting; return }
            if case .failed = state { return }
            guard wanted else { state = .stopped; return }
            state = .starting
            // a server in a terminal restarts itself when its code changes: give it time to come back
            if !sawExternal || misses >= 6 { sawExternal = false; startServer() }
        }
    }

    // MARK: the dashboard

    @objc func openDashboard() {
        guard state == .running || state == .external else {
            if state == .portTaken { return fail("Another program is using port \(port).") }
            openWhenReady = true
            if state != .starting { wanted = true; quickExits = 0; state = .starting; check() }
            return
        }
        guard let chrome = NSWorkspace.shared.urlForApplication(withBundleIdentifier: chromeID) else {
            NSWorkspace.shared.open(base)              // no Chrome: at least show it
            return
        }
        let running = !NSRunningApplication.runningApplications(withBundleIdentifier: chromeID).isEmpty
        DispatchQueue.global().async {
            if running && self.focusOpenDashboard() { return }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
            p.arguments = ["-na", chrome.path, "--args", "--app=\(base.absoluteString)/"]
            try? p.run()
        }
    }

    /// Bring a dashboard that's already open to the front (macOS asks once whether the app may control Chrome).
    func focusOpenDashboard() -> Bool {
        let script = """
        tell application id "\(chromeID)"
          repeat with w in windows
            set n to 0
            repeat with t in tabs of w
              set n to n + 1
              if URL of t starts with "\(base.absoluteString)/" and URL of t does not contain "/files/" and URL of t does not contain "/resume/" and URL of t does not contain "/shots/" then
                set active tab index of w to n
                set index of w to 1
                activate
                return "found"
              end if
            end repeat
          end repeat
        end tell
        return "none"
        """
        let p = Process(), out = Pipe()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", script]
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return false }
        let said = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        p.waitUntilExit()
        return said.contains("found")
    }

    // MARK: menus

    func buildMenus() {
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self
        for line in [statusLine, scrapeLine, countLine] { line.isEnabled = false; menu.addItem(line) }
        menu.addItem(.separator())
        menu.addItem(entry("Open Dashboard", #selector(openDashboard), "d"))
        menu.addItem(.separator())
        menu.addItem(toggleItem)
        menu.addItem(restartItem)
        menu.addItem(entry("Show Log", #selector(showLog), "l"))
        menu.addItem(entry("Copy Pairing Token", #selector(copyToken)))
        menu.addItem(.separator())
        menu.addItem(loginItem)
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit Co-op Agent", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
        item.menu = menu

        // the menu bar at the top of the screen when the app is in front
        let bar = NSMenu(), appItem = NSMenuItem(), appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Co-op Agent", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(entry("Open Dashboard", #selector(openDashboard), "d"))
        appMenu.addItem(entry("Show Log", #selector(showLog), "l"))
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Co-op Agent", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        bar.addItem(appItem)
        NSApp.mainMenu = bar
    }

    func menuWillOpen(_ menu: NSMenu) {
        refresh()
        guard state == .running || state == .external else { return }
        get("api/status") { [self] status, j in
            guard status == 200 else { return }
            counts = "Sent today: \(j["today"] as? Int ?? 0) of \(j["cap"] as? Int ?? 0) · Waiting for you: \(j["waiting_you"] as? Int ?? 0)"
            refresh()
        }
    }

    func refresh() {
        let (text, symbol): (String, String) = switch state {
        case .starting: ("Starting…", "circle.dotted")
        case .running: ("Running", "checkmark.circle.fill")
        case .external: ("Running (started outside the app)", "checkmark.circle.fill")
        case .stopped: ("Stopped", "pause.circle")
        case .portTaken: ("Port \(port) is used by another program", "exclamationmark.circle")
        case .failed: ("Not running: see the log", "exclamationmark.circle")
        }
        let up = state == .running || state == .external
        statusLine.title = text
        item.button?.image = NSImage(systemSymbolName: symbol, accessibilityDescription: "Co-op Agent: \(text)")
        item.button?.toolTip = "Co-op Agent: \(text)"
        countLine.title = counts
        countLine.isHidden = !up || counts.isEmpty
        toggleItem.title = server != nil || up ? "Stop Server" : "Start Server"
        toggleItem.isEnabled = state != .external && state != .portTaken     // only ever stops its own
        restartItem.isEnabled = server != nil
        loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
        drawScrape()
    }

    func drawScrape() {
        guard let s = scrape else { scrapeLine.isHidden = true; return }
        let left = Int(s.next.timeIntervalSinceNow)
        scrapeLine.isHidden = !s.running && left <= 0
        scrapeLine.title = s.running ? "Scraping…" : left >= 3600
            ? String(format: "Next scrape in %d:%02d:%02d", left / 3600, left % 3600 / 60, left % 60)
            : String(format: "Next scrape in %d:%02d", left / 60, left % 60)
    }

    @objc func toggleServer() {
        if server != nil {
            wanted = false
            stopServer { self.state = .stopped }
        } else {
            wanted = true
            quickExits = 0
            state = .starting
            check()
        }
    }

    @objc func restartServer() {
        wanted = false                       // so its exit isn't taken for a crash
        stopServer { self.wanted = true; self.quickExits = 0; self.startServer() }
    }

    @objc func showLog() {
        if !FileManager.default.fileExists(atPath: logFile.path) { openLog()?.closeFile() }
        NSWorkspace.shared.open(logFile)
    }

    @objc func copyToken() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(token, forType: .string)
    }

    @objc func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() }
            else { try SMAppService.mainApp.register() }
        } catch {
            SMAppService.openSystemSettingsLoginItems()     // macOS wants you to allow it there
        }
        refresh()
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
// Quit, logout and `kill` all stop the server too
signal(SIGTERM, SIG_IGN)
let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
// not straight from the handler: terminate() waits there, and would block the main queue it waits on
term.setEventHandler { RunLoop.main.perform { NSApp.terminate(nil) } }
term.resume()
let awake = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep, reason: "Running the co-op agent server")
app.run()
