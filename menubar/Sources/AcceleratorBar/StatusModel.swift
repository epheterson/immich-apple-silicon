import Foundation

// Reads accelerator truth directly: pidfiles, the ML service's /ping, and the
// installed VERSION/config. No daemons, no IPC; the same sources the CLI uses.
enum ServiceState: Equatable {
    case running, stopped, degraded

    var label: String {
        switch self {
        case .running: return "Running"
        case .stopped: return "Stopped"
        case .degraded: return "Degraded"
        }
    }
}

enum MLEngine: Equatable, Sendable {
    case native, python, unknown

    var badge: String {
        switch self {
        case .native: return "NATIVE"
        case .python: return "PYTHON"
        case .unknown: return "-"
        }
    }
}

/// One Immich processing queue's completion, as the dashboard reports it.
struct QueueProgress: Equatable, Identifiable {
    let key: String
    let label: String
    let done: Int
    let total: Int

    var id: String { key }
    var fraction: Double { total > 0 ? min(Double(done) / Double(total), 1) : 0 }
    var complete: Bool { total > 0 && done >= total }
    /// Clamped: done can briefly exceed total because the asset-total and
    /// per-stage-done counts are taken by separate queries and the library can
    /// change between them. "-3 remaining" is not a thing to show anyone.
    var remaining: Int { max(total - done, 0) }
}

/// Something only a person can fix, from the two files the watch loop writes:
/// notice.json (macOS waiting on a permission, say) and paused.json (why it
/// stopped the worker). Same wording as attention() in common.py.
struct Attention: Equatable, Sendable {
    var reason: String
    var title: String
    var action: String
    /// The System Settings pane that fixes it, when there is one.
    var settingsURL: URL?

    /// Both files are small, local and written by us: reading them cannot
    /// block on the NAS, which is the situation this exists to report.
    ///
    /// ACCEL_ATTENTION_DIR points it elsewhere, so `render menu` can draw each
    /// case without writing into a live install's data directory.
    static func read(from dir: URL = ProcessInfo.processInfo.environment["ACCEL_ATTENTION_DIR"]
        .map { URL(fileURLWithPath: $0) } ?? Paths.dataDir) -> Attention? {
        func load(_ name: String) -> [String: Any]? {
            guard let data = try? Data(contentsOf: dir.appendingPathComponent(name)),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            else { return nil }
            return obj
        }
        let privacy = "x-apple.systempreferences:com.apple.preference.security?"
        if let n = load("notice.json") {
            let who = (n["who"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "Python"
            switch n["reason"] as? String {
            case "media-permission":
                return Attention(
                    reason: "media-permission",
                    title: "macOS is waiting for permission to read the library",
                    action: "Click Allow on the prompt on this Mac\u{2019}s screen, or turn on "
                        + "\u{201C}\(who)\u{201D} in Privacy & Security \u{203A} Files & Folders.",
                    settingsURL: URL(string: privacy + "Privacy_FilesAndFolders"))
            case "local-network":
                return Attention(
                    reason: "local-network",
                    title: "macOS is blocking the connection to the database",
                    action: "Turn on \u{201C}\(who)\u{201D} in Privacy & Security \u{203A} Local Network.",
                    settingsURL: URL(string: privacy + "Privacy_LocalNetwork"))
            default:
                break
            }
        }
        if let pz = load("paused.json") {
            let detail = (pz["detail"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "?"
            switch pz["reason"] as? String {
            case "library-unreachable":
                return Attention(
                    reason: "library-unreachable",
                    title: "Worker paused: the library is not reachable",
                    action: "It starts again on its own when \(detail) is back.",
                    settingsURL: nil)
            case "backend-unreachable":
                return Attention(
                    reason: "backend-unreachable",
                    title: "Worker paused: \(detail) not answering",
                    action: "It starts again on its own when they are back.",
                    settingsURL: nil)
            default:
                break
            }
        }
        return nil
    }
}

struct Snapshot: Equatable {
    var attention: Attention?
    var workerUp = false
    var mlUp = false          // process alive
    var mlHealthy = false     // /ping answered
    var mlEngine: MLEngine = .unknown
    var dashboardUp = false
    var version = ""
    var immichVersion = ""
    var immichURL = ""       // the URL the worker connects to (from config)
    var externalDomain = ""  // Immich's configured public domain, if any
    var jobsActive = 0       // jobs the worker is running right now
    var jobsWaiting = 0      // jobs queued behind them
    var dashboardPort = 8420 // where the accelerator dashboard is served
    // Which components the user has turned on. A disabled component is hidden
    // entirely rather than shown red: "off because I said so" and "off because
    // it broke" are different facts and must not look the same.
    var workerEnabled = true
    var mlEnabled = true
    var dashboardEnabled = true
    var immichReachable = false // Immich answered on immich_url
    // Set while the ML service is fetching a model (the largest are several GB
    // and take minutes, during which Immich's jobs fail and retry).
    var downloadingModel = ""
    var downloadDone = 0
    var downloadTotal = 0
    // nil = not checked this cycle (the key is only exercised while the worker
    // is up). Distinguishing that from false matters: a stopped worker must not
    // make a perfectly good key look rejected.
    var apiKeyValid: Bool?
    /// Per-queue completion, populated only when the dashboard is serving.
    ///
    /// The dashboard is an enrichment here, never a dependency: 1.8.0 made the
    /// menu bar work with the dashboard switched off, and reading this from it
    /// must not quietly undo that. Empty means "we could not ask", and the
    /// panel falls back to the aggregate it computes from Immich directly.
    var queues: [QueueProgress] = []

    // What "Open Immich" should launch: the public domain the user set in
    // Immich when present, otherwise the local URL the accelerator connects to.
    var openImmichURL: String {
        externalDomain.isEmpty ? immichURL : externalDomain
    }

    // The worker is actively chewing through jobs (drives the amber icon).
    var processing: Bool { jobsActive > 0 }

    // Health is judged only against the components that actually process
    // photos, and only those the user turned on. Judging a disabled component
    // would leave an ML-only box amber forever for missing a worker it was told
    // not to run, which is the fastest way to teach someone to ignore the icon.
    //
    // The dashboard is deliberately excluded even when enabled: it is a way to
    // look at the work, not a way to do it. A wedged dashboard (or an OrbStack
    // process squatting port 8420) must not make a perfectly healthy install
    // report degraded. The Dashboard row still shows its own real state.
    var overall: ServiceState {
        var wanted = 0, healthy = 0
        if workerEnabled { wanted += 1; if workerUp { healthy += 1 } }
        if mlEnabled { wanted += 1; if mlHealthy { healthy += 1 } }

        // Nothing that processes photos is enabled. Note this is NOT the same
        // as "every component is off": a dashboard-only install lands here too,
        // and .stopped is still the honest answer, because from the point of
        // view of getting work done nothing is running. The Dashboard row
        // reports its own state separately.
        if wanted == 0 { return .stopped }

        // Every process up is not the same as working: a service whose reads
        // are held by a macOS prompt looks perfectly healthy from here. The
        // icon is the only part of this app most people ever see, so it has to
        // carry that too.
        if healthy == wanted { return attention == nil ? .running : .degraded }
        // Something is enabled and not healthy. Distinguish "not started yet"
        // from "started and broken", counting the dashboard as a sign of life
        // even though it does not count toward health.
        let anyAlive = workerUp || mlUp || dashboardUp
        return anyAlive ? .degraded : .stopped
    }
}

// The result of the blocking pidfile/ps/config probes, gathered off the main
// actor. Sendable (only value types) so it can cross back to the MainActor.
struct ProcessProbe: Sendable {
    var attention: Attention?
    var workerUp = false
    var mlUp = false
    var mlEngine: MLEngine = .unknown
    var dashboardUp = false
    var version = ""
    var immichVersion = ""
    var immichURL = ""
    var dashboardPort = 8420
    var workerEnabled = true
    var mlEnabled = true
    var dashboardEnabled = true
    var mlPort = 3003
    var apiKey = ""
}

// Filesystem locations shared by the model and actions (not actor-isolated).
enum Paths {
    static let dataDir = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".immich-accelerator")
    /// The Homebrew prefix this install lives under. The single answer that
    /// Actions.brew, Actions.cli and optDir are all derived from.
    ///
    /// There were three of these, and they did not agree. Two picked the first
    /// prefix containing the accelerator; `brew` picked the first brew binary
    /// that exists. On a machine with both, an accelerator under /usr/local
    /// was managed with the ARM brew, which has never heard of it, so every
    /// upgrade and every `brew services` call went to the wrong Homebrew.
    ///
    /// The accelerator's own location decides. Only when it is not installed
    /// yet does the question become which brew is present, since that is the
    /// one that will install it.
    ///
    /// Computed, not stored: installing from this app is a supported flow, and
    /// a `static let` captured "not installed" at first read and kept it until
    /// relaunch, leaving the UI on the not-installed screen after a successful
    /// install. Two `stat` calls per access.
    static var brewPrefix: String {
        for prefix in ["/opt/homebrew", "/usr/local"]
        where FileManager.default.isExecutableFile(
            atPath: "\(prefix)/opt/immich-accelerator/bin/immich-accelerator") {
            return prefix
        }
        for prefix in ["/opt/homebrew", "/usr/local"]
        where FileManager.default.isExecutableFile(atPath: "\(prefix)/bin/brew") {
            return prefix
        }
        return "/opt/homebrew"
    }
    static var optDir: URL { URL(fileURLWithPath: "\(brewPrefix)/opt/immich-accelerator") }
    static let configFile = dataDir.appendingPathComponent("config.json")

    // Is the accelerator CLI installed (via Homebrew)?
    static var isInstalled: Bool {
        FileManager.default.fileExists(atPath: optDir.appendingPathComponent("bin/immich-accelerator").path)
    }

    // Has the accelerator been set up (config.json written by `setup`)?
    static var isConfigured: Bool {
        FileManager.default.fileExists(atPath: configFile.path)
    }
}

@MainActor
final class StatusModel: ObservableObject {
    // One shared instance so the menu bar, the app delegate (first-run), and
    // the onboarding/settings windows all read the same live state.
    static let shared = StatusModel()

    @Published var snap = Snapshot()
    @Published var lastMLTest: String?
    @Published var busy = false

    private var timer: Timer?
    /// How many refreshes are awaiting their probes. The timer skips a tick
    /// while any is in flight rather than stacking a pass on top of a slow one:
    /// the probes have timeouts up to 6s and the panel polls every 3s, so
    /// without this a wedged endpoint would let ticks pile up.
    ///
    /// A count, not a flag. Six call sites refresh directly (the panel,
    /// Settings, onboarding, and startPolling's immediate kick), none of which
    /// consult this, so a single bool would be cleared by whichever overlapping
    /// pass returned first and the timer would start stacking again.
    private var inFlight = 0
    /// Ordering for those overlapping passes: each refresh takes a ticket, and
    /// a pass whose ticket is older than what has already been published drops
    /// its result. Without this a slow refresh could land a snapshot captured
    /// seconds earlier on top of a fresh one, which is exactly what happens
    /// right after a toggle, when an action-driven refresh races the poller.
    private var refreshTicket = 0
    private var publishedTicket = 0
    /// Set while the panel is open. Gates the one probe expensive enough that
    /// polling it in the background is a real cost to the user's Immich
    /// server, not just to us.
    var wantsQueueDetail = false
    /// Whether the queue rows on screen came from this opening of the panel.
    /// Asking only once the panel opened made the rows land a second or two
    /// after it did, growing the panel under the pointer. Now the last known
    /// rows show at once, dimmed, and come up to full strength when this
    /// opening's answer lands.
    @Published var queuesFresh = false
    /// Background asks happen only at launch and when Immich's jobs go idle,
    /// so the rows a closed panel keeps are the final state of the last run
    /// rather than a mid-run snapshot. Never on a timer: each ask is a
    /// seconds-long aggregate on the user's Immich database.
    private var askedQueuesSinceLaunch = false
    private var wasBusy = false

    /// Whether this pass should ask for queue detail. Pure, so it is testable.
    nonisolated static func shouldFetchQueues(
        panelOpen: Bool, askedSinceLaunch: Bool, wasBusy: Bool, busy: Bool
    ) -> Bool {
        panelOpen || !askedSinceLaunch || (wasBusy && !busy)
    }

    /// The panel opened or closed. Opening marks the rows on screen as stale
    /// until this opening's own answer arrives.
    func setPanelOpen(_ open: Bool) {
        wantsQueueDetail = open
        if open { queuesFresh = false }
    }

    init() {
        // Background cadence from launch so the menu-bar icon is accurate before
        // the panel is first opened; the panel bumps this to 3s while visible.
        startPolling(interval: 15)
    }

    func startPolling(interval: TimeInterval = 3) {
        timer?.invalidate()
        // Register in .common modes, not the default .scheduledTimer (.default
        // only): while the MenuBarExtra panel is open the run loop is in
        // event-tracking mode, and a .default-mode timer stops firing, so the
        // panel would freeze on whatever it showed when it opened.
        let t = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.inFlight == 0 else { return }
                await self.refresh()
            }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        Task { await refresh() }
    }

    func stopPolling() { timer?.invalidate(); timer = nil }

    func refresh() async {
        inFlight += 1
        refreshTicket += 1
        let ticket = refreshTicket
        defer { inFlight -= 1 }
        // The pidfile/ps/config probes fork subprocesses and touch the disk;
        // run them off the main actor so a poll never hitches the UI thread.
        let p = await Task.detached(priority: .utility) { Self.probeProcesses() }.value

        var s = Snapshot()
        s.attention = p.attention
        s.workerUp = p.workerUp
        s.mlUp = p.mlUp
        s.mlEngine = p.mlEngine
        s.dashboardUp = p.dashboardUp
        s.version = p.version
        s.immichVersion = p.immichVersion
        s.immichURL = p.immichURL
        s.dashboardPort = p.dashboardPort
        s.workerEnabled = p.workerEnabled
        s.mlEnabled = p.mlEnabled
        s.dashboardEnabled = p.dashboardEnabled

        // The three network probes are independent (each has its own timeout),
        // so run them concurrently: a slow/unreachable service costs the max
        // latency, not the sum.
        async let domain = Self.externalDomain(base: p.immichURL)
        async let healthy = p.mlEnabled ? Self.ping(port: p.mlPort) : false
        async let jobs = Self.jobCounts(base: p.immichURL, apiKey: p.apiKey)
        async let reachable = Self.serverReachable(base: p.immichURL)
        // Every pass while the panel is open; closed, only as often as
        // shouldFetchQueues allows. /api/status is the most expensive thing
        // this app can ask for: a full aggregate over Immich's asset table
        // through a spawned psql (measured ~1.4s cold on a 174k-asset library)
        // plus a jobs API call, behind a cache shorter than our background
        // poll. Asking on every 15s background poll would put that query on
        // the user's Immich database forever, to compute rows nobody is
        // looking at.
        //
        // Not asked: nil, meaning "did not ask", so the last values survive
        // and are on screen the instant the panel opens. No dashboard: [], because
        // "nowhere to ask" really is no queue data, and keeping rows from
        // before it was switched off would show numbers nothing refreshes.
        let busyNow = snap.jobsActive + snap.jobsWaiting > 0
        let panelOpen = wantsQueueDetail
        let askQueues = Self.shouldFetchQueues(
            panelOpen: panelOpen, askedSinceLaunch: askedQueuesSinceLaunch,
            wasBusy: wasBusy, busy: busyNow)
        wasBusy = busyNow
        if askQueues && p.dashboardUp { askedQueuesSinceLaunch = true }
        async let queues: [QueueProgress]? = !p.dashboardUp ? []
            : (askQueues ? Self.queueProgress(port: p.dashboardPort) : nil)
        async let fetching = p.mlUp ? Self.downloadProgress(port: p.mlPort) : nil
        s.externalDomain = await domain
        s.mlHealthy = await healthy
        if let f = await fetching {
            s.downloadingModel = f.model
            s.downloadDone = f.done
            s.downloadTotal = f.total
        }
        let counts = await jobs
        s.jobsActive = counts.active
        s.jobsWaiting = counts.waiting
        s.immichReachable = await reachable
        s.apiKeyValid = counts.authed
        // nil means the dashboard did not answer in time. Keep what we last
        // knew: a slow poll is not news, and dropping the rows for one cycle
        // resizes the panel under the user's pointer.
        let answered = await queues
        s.queues = answered ?? snap.queues

        // A pass that started later has already published: its snapshot is
        // newer than ours by construction, so leave it alone.
        guard ticket > publishedTicket else { return }
        publishedTicket = ticket
        snap = s
        // Fresh only if the panel was open when this pass asked and is still
        // open now: an answer to a background ask is not this opening's.
        if panelOpen && wantsQueueDetail && answered != nil { queuesFresh = true }
    }

    // Whether a component is switched on. Mirrors __main__._component_enabled:
    // absent means enabled, and an explicit key beats the legacy "ml_only"
    // preset so a box can be switched back without hand-editing config.json.
    /// The named positions and the switches each one sets.
    ///
    /// A copy of ENCODING_PRESETS in __main__.py, which is authoritative. It
    /// exists only so the pane can render without shelling out on every
    /// redraw. A hygiene test parses this table and the one in SettingsView
    /// and fails if either drifts from the Python one, because they already
    /// drifted once and shipped a control that matched nothing.
    nonisolated static let encodingPresets: [(name: String, switches: [String: Bool])] = [
        ("software", ["IMMICH_ACCEL_HW_DECODE": false,
                      "IMMICH_ACCEL_HW_VIDEO": false,
                      "IMMICH_ACCEL_HW_AUDIO": false,
                      "IMMICH_ACCEL_HW_TONEMAP": false]),
        ("hardware", ["IMMICH_ACCEL_HW_DECODE": true,
                      "IMMICH_ACCEL_HW_VIDEO": true,
                      "IMMICH_ACCEL_HW_AUDIO": true,
                      "IMMICH_ACCEL_HW_TONEMAP": false]),
    ]

    /// Switches that are off unless asked for, because they change output.
    nonisolated static let encodingDefaultOff: Set<String> = ["IMMICH_ACCEL_HW_AUDIO", "IMMICH_ACCEL_HW_TONEMAP"]

    /// Whether one switch reads as on.
    ///
    /// Truthiness follows the default and mirrors ffmpeg-wrapper.sh exactly:
    /// trimmed at both ends and lowercased, a default-on switch off only for
    /// an explicit off word, a default-off switch on only for an explicit on
    /// word, and anything unrecognised keeping the default.
    nonisolated static func encodingSwitchOn(_ name: String, _ config: [String: Any]) -> Bool {
        let defaultOn = !encodingDefaultOff.contains(name)
        guard let env = config["env"] as? [String: Any], let raw = env[name] else {
            return defaultOn
        }
        let value = String(describing: raw)
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        return defaultOn
            ? !["0", "false", "no"].contains(value)
            : ["1", "true", "yes"].contains(value)
    }

    /// Which position the switches currently spell, or "custom".
    ///
    /// Derived, never stored: a stored name goes stale the moment a switch is
    /// flipped from the CLI or overridden in the environment.
    nonisolated static func encodingPreset(_ config: [String: Any]) -> String {
        for preset in encodingPresets
        where preset.switches.allSatisfy({ encodingSwitchOn($0.key, config) == $0.value }) {
            return preset.name
        }
        return "custom"
    }

    nonisolated static func componentEnabled(_ name: String, _ config: [String: Any]) -> Bool {
        if let explicit = config[name] as? Bool { return explicit }
        if (config["ml_only"] as? Bool) == true { return name != "worker" }
        return true
    }

    // Blocking pidfile/ps/config probes, gathered off the main actor. Confirms
    // the ML engine and that the tracked dashboard pid is really ours (not a
    // foreign process a mis-adopted pidfile points at, e.g. OrbStack).
    nonisolated static func probeProcesses() -> ProcessProbe {
        var p = ProcessProbe()
        p.attention = Attention.read()
        p.workerUp = pidAlive("worker") != nil
        if let mlPid = pidAlive("ml") {
            p.mlUp = true
            let cmd = command(of: mlPid)
            if cmd.contains("immich-ml-native") { p.mlEngine = .native }
            else if cmd.contains("python") { p.mlEngine = .python }
        }
        if let dashPid = pidAlive("dashboard") {
            p.dashboardUp = command(of: dashPid).contains("immich_accelerator")
        }
        p.version = readVersion()
        let config = readConfig()
        p.immichVersion = config["version"] as? String ?? ""
        p.immichURL = config["immich_url"] as? String ?? ""
        p.dashboardPort = (config["dashboard_port"] as? Int) ?? 8420
        p.workerEnabled = componentEnabled("worker", config)
        p.mlEnabled = componentEnabled("ml", config)
        p.dashboardEnabled = componentEnabled("dashboard", config)
        p.mlPort = (config["ml_port"] as? Int) ?? 3003
        p.apiKey = (p.workerUp ? config["api_key"] as? String : nil) ?? ""
        return p
    }

    /// Per-queue completion from the accelerator's own dashboard API.
    ///
    /// We already compute this server-side for the web dashboard and have never
    /// read it here, so the panel showed one aggregate number while the data
    /// for five real progress bars sat one HTTP call away.
    ///
    /// Returns nil when we could not ask, which is not the same as "no queues"
    /// and must not be rendered as one. This endpoint runs real SQL against
    /// Immich's database behind a 5s cache: on a 174k-asset library it answers
    /// in ~20ms warm and ~1.4s cold, so a 3s poll pays the cold cost about
    /// every other time and a load spike pushes it past any tight timeout.
    /// Treating that as "no data" blanked the rows, and the panel visibly
    /// shrank and regrew every few seconds. The caller keeps the last good
    /// answer instead (see refresh).
    nonisolated static func queueProgress(port: Int) async -> [QueueProgress]? {
        guard let url = URL(string: "http://127.0.0.1:\(port)/api/status")
        else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 6
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let progress = root["progress"] as? [String: Any]
        else { return nil }

        // Fixed order and our own labels: the API keys are storage names, and
        // the order they serialize in is not a thing to show a person.
        let order = [
            ("thumbnails", "Thumbnails"), ("clip", "Search"),
            ("faces", "Faces"), ("ocr", "Text"), ("video", "Video"),
        ]
        return order.compactMap { key, label in
            guard let e = progress[key] as? [String: Any],
                  let total = (e["total"] as? NSNumber)?.intValue, total > 0,
                  let done = (e["done"] as? NSNumber)?.intValue
            else { return nil }
            return QueueProgress(key: key, label: label, done: done, total: total)
        }
    }

    // Sum active/waiting across all of Immich's job queues so the menu bar can
    // show whether the worker is busy and how deep the backlog is. Immich
    // authenticates /api/jobs with the x-api-key header (key lives in config).
    // Never call this without a key: an unauthenticated /api/jobs is a
    // guaranteed 401, and polling one every few seconds would fill the user's
    // Immich log for no benefit. `authed` is nil when we did not ask.
    nonisolated static func jobCounts(base: String, apiKey: String)
        async -> (active: Int, waiting: Int, authed: Bool?) {
        guard !base.isEmpty, !apiKey.isEmpty, let url = URL(string: "\(base)/api/jobs")
        else { return (0, 0, nil) }
        var req = URLRequest(url: url)
        req.timeoutInterval = 3
        req.setValue(apiKey, forHTTPHeaderField: "x-api-key")
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse else { return (0, 0, nil) }
        // 200 means the key was accepted; 401/403 means it was rejected. Any
        // other status says nothing about the key, so leave it unknown.
        guard http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return (0, 0, [401, 403].contains(http.statusCode) ? false : nil) }
        var active = 0, waiting = 0
        for (_, value) in obj {
            guard let queue = value as? [String: Any],
                  let counts = queue["jobCounts"] as? [String: Any] else { continue }
            active += (counts["active"] as? Int) ?? 0
            waiting += (counts["waiting"] as? Int) ?? 0
        }
        return (active, waiting, true)
    }

    // Is Immich itself up? Unauthenticated and independent of the worker, so
    // "Immich reachable" stays correct while the accelerator is stopped.
    nonisolated static func serverReachable(base: String) async -> Bool {
        guard !base.isEmpty, let url = URL(string: "\(base)/api/server/ping")
        else { return false }
        var req = URLRequest(url: url)
        req.timeoutInterval = 3
        guard let (_, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse else { return false }
        return http.statusCode == 200
    }

    // Immich's public domain (set in admin settings), used so "Open Immich"
    // opens the address the user actually reaches Immich at rather than the
    // internal IP the worker connects to. Empty when unset or unreachable.
    nonisolated static func externalDomain(base: String) async -> String {
        guard !base.isEmpty, let url = URL(string: "\(base)/api/server/config") else { return "" }
        var req = URLRequest(url: url)
        req.timeoutInterval = 2
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let domain = obj["externalDomain"] as? String
        else { return "" }
        return domain
    }

    // MARK: - probes

    nonisolated static func pidAlive(_ name: String) -> Int32? {
        let f = Paths.dataDir.appendingPathComponent("pids/\(name).pid")
        guard let text = try? String(contentsOf: f, encoding: .utf8) else { return nil }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        guard let pid = Int32(lines.first?.trimmingCharacters(in: .whitespaces) ?? ""),
              kill(pid, 0) == 0
        else { return nil }
        // Guard against PID reuse: the accelerator writes the process start time
        // (`ps -o lstart`) on the pidfile's second line. If the PID has been
        // recycled to a different process (e.g. OrbStack squatting the dashboard
        // port), the start times won't match and this isn't really our process.
        let storedStart = lines.count > 1 ? lines[1].trimmingCharacters(in: .whitespaces) : ""
        if !storedStart.isEmpty {
            let actualStart = psField(pid, "lstart=")
            if !actualStart.isEmpty && !sameStart(actualStart, storedStart) { return nil }
        }
        return pid
    }

    /// Do these two `ps` start times describe the same process?
    ///
    /// The CLI's `_same_start_time`, in Swift, and it has to stay that way:
    /// the two read the same pidfiles, so a rule that holds on one side and
    /// not the other means the app and `status` disagree about whether the
    /// service is running.
    ///
    /// Pinning LC_ALL=C above fixes what *we* read. It does nothing for what
    /// is already stored, which for any pidfile written before 1.16 is
    /// whatever the writer's locale produced, and comparing those byte for
    /// byte turns an intermittent mismatch into a guaranteed one. So: equal is
    /// the same process; parseable as the C form and different is genuinely a
    /// different process; anything else was written before the pin, by a
    /// locale we are not going to parse, and is accepted. The CLI restamps
    /// such a file in the C form on its next read, and `watch` reads
    /// constantly, so the tolerance is short-lived in practice.
    nonisolated static func sameStart(_ actual: String, _ stored: String) -> Bool {
        if actual == stored { return true }
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "EEE MMM d HH:mm:ss yyyy"
        // ps pads a single-digit day with a second space ("Sat Aug  2").
        let collapsed = stored.split(separator: " ", omittingEmptySubsequences: true)
            .joined(separator: " ")
        return fmt.date(from: collapsed) == nil
    }

    nonisolated static func command(of pid: Int32) -> String { psField(pid, "command=") }

    // One `ps` field for a pid, e.g. "command=" or "lstart=". Reads before
    // waiting (pipe-buffer deadlock discipline; see Actions.run).
    nonisolated static func psField(_ pid: Int32, _ field: String) -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/ps")
        p.arguments = ["-p", "\(pid)", "-o", field]
        // LC_ALL=C, because ps formats lstart through the caller's locale and
        // this is compared byte for byte against a pidfile the CLI now writes
        // under C. Without it, an app launched with a LANG set reads
        // "Tue 25 Aug" against a stored "Tue Aug 25" and reports a running
        // worker as stopped. Same defect as #169, in the sibling
        // implementation.
        p.environment = ProcessInfo.processInfo.environment
            .merging(["LC_ALL": "C"]) { _, new in new }
        let out = Pipe()
        p.standardOutput = out
        try? p.run()
        let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        p.waitUntilExit()
        return text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // What a long model fetch is doing, so the ML row can explain a stall that
    // would otherwise look like a broken service. nil when nothing is fetching.
    nonisolated static func downloadProgress(port: Int) async -> (model: String, done: Int, total: Int)? {
        guard let url = URL(string: "http://127.0.0.1:\(port)/health") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 2
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let d = obj["downloading"] as? [String: Any],
              let model = d["model"] as? String,
              let done = d["files_done"] as? Int,
              let total = d["files_total"] as? Int
        else { return nil }
        return (model, done, total)
    }

    nonisolated static func ping(port: Int) async -> Bool {
        guard let url = URL(string: "http://127.0.0.1:\(port)/ping") else { return false }
        var req = URLRequest(url: url)
        req.timeoutInterval = 2
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse else { return false }
        return http.statusCode == 200 && String(data: data, encoding: .utf8) == "pong"
    }

    nonisolated static func readVersion() -> String {
        let f = Paths.optDir.appendingPathComponent("libexec/VERSION")
        return (try? String(contentsOf: f, encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    nonisolated static func readConfig() -> [String: Any] {
        let f = Paths.dataDir.appendingPathComponent("config.json")
        guard let data = try? Data(contentsOf: f),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return [:] }
        return obj
    }

    // One-shot textual status for headless verification (see App.swift "status").
    @MainActor
    static func textStatus() async -> String {
        let model = StatusModel()
        await model.refresh()
        let s = model.snap
        return """
        version=\(s.version)
        worker=\(s.workerUp)
        ml_up=\(s.mlUp) ml_healthy=\(s.mlHealthy) engine=\(s.mlEngine.badge)
        dashboard=\(s.dashboardUp)
        immich=\(s.immichVersion) url=\(s.immichURL)
        overall=\(s.overall.label)
        """
    }
}
