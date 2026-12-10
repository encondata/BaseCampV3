import Foundation
@testable import ServerSherpa_Kiosk

private let unset = ApiError(status: 500, code: "unset", detail: [:])

/// A KioskApi whose answers are set per test (Android `FakeKioskApi`). Every
/// member records its name in `calls`; unset results throw `unset`.
final class FakeKioskApi: KioskApi, @unchecked Sendable {
    private let lock = NSLock()
    private var _calls: [String] = []
    private var _heartbeats: [HeartbeatIn] = []
    private var _scanBatches: [KioskScanBatchIn] = []
    private var _finished: [String] = []

    var loginResult: @Sendable () throws -> SessionData = { throw ApiError(status: 401, code: "invalid_credentials") }
    var moveLoginResult: @Sendable (String) throws -> SessionData = { _ in throw ApiError(status: 401, code: "invalid_credentials") }
    var heartbeatResult: @Sendable (HeartbeatIn) throws -> HeartbeatResult = { HeartbeatResult(deviceId: "d1", name: $0.name, registration: "ok") }
    var systemStatusResult: @Sendable () throws -> SystemStatus = { SystemStatus() }
    var pairCreated: @Sendable () throws -> PairCreated = { throw unset }
    var pollResult: @Sendable () throws -> PairPoll = { PairPoll(status: .pending, session: nil) }
    var setupOptionsResult: @Sendable () throws -> SetupOptions = { SetupOptions() }
    var submitSetupResult: @Sendable (KioskSetupIn) throws -> KioskSetupResult = { _ in throw unset }
    /// Awaited after `setupOptions` is recorded and its answer is read, before it is returned (a test holds the call open).
    var setupOptionsGate: (@Sendable () async -> Void)?
    /// The same for `submitSetup`, after its body is recorded.
    var submitSetupGate: (@Sendable () async -> Void)?
    var assets: @Sendable () async throws -> KioskAssetsSync = { throw unset }
    var people: @Sendable () async throws -> KioskPeopleSync = { throw unset }
    var containers: @Sendable () async throws -> KioskContainersSync = { throw unset }
    var trucks: @Sendable () async throws -> KioskTrucksSync = { throw unset }
    /// The /kiosk/sync/assets body; when nil, `assets()` encoded (Android's fake does the same).
    var assetsRaw: (@Sendable () async throws -> String)?
    var templatesRaw: @Sendable () async throws -> String = { #"{"initiative_id":"i1","generated_at":"now","templates":[]}"# }
    var fonts: @Sendable () async throws -> KioskLabelFonts = { KioskLabelFonts() }
    var fontContent: @Sendable (String) async throws -> Data = { _ in throw ApiError(status: 404, code: "font_not_found") }
    var postScansResult: @Sendable (KioskScanBatchIn) async throws -> KioskScanBatchOut = { KioskScanBatchOut(accepted: $0.scans.map(\.clientScanId)) }
    var rfidResult: @Sendable (String, KioskRfidEnrollIn) throws -> KioskRfidEnroll = { id, b in KioskRfidEnroll(assetId: id, rfidTag: b.rfidTag) }
    /// When set, `postRfidEnroll` awaits this before answering (holds a POST in flight).
    var rfidGate: (@Sendable () async -> Void)?
    /// When set, these await before answering (hold a status read / clock-in / image fetch in flight).
    var statusGate: (@Sendable (String) async -> Void)?
    var clockInGate: (@Sendable () async -> Void)?
    var imageGate: (@Sendable (String) async -> Void)?
    var pollGate: (@Sendable () async -> Void)?
    var signOutGate: (@Sendable () async -> Void)?
    /// When set, `heartbeat` awaits this after the server's answer is made and before handing it
    /// back (an answer held on its way to the kiosk).
    var heartbeatGate: (@Sendable () async -> Void)?
    var statusResult: @Sendable (String) throws -> KioskTimeclockStatus = { _ in throw unset }
    var clockInResult: @Sendable (ClockInIn) throws -> KioskTimeclockStatus = { _ in throw unset }
    var clockOutResult: @Sendable (ClockOutIn) throws -> KioskTimeclockStatus = { _ in throw unset }
    var imageResult: @Sendable (String) throws -> Data = { _ in throw unset }
    var stationKeyResult: @Sendable (String) async throws -> String = { _ in throw unset }
    /// `GET /auth/me`. Unset, the server refuses to say (401), as Android's fake does.
    var meResult: @Sendable () async throws -> MeInfo = { throw ApiError(status: 401, code: "not_authenticated") }

    // Asset Lookup. Unset, each throws Android's fake answer (404 not_found). Their calls are
    // recorded as "lookupAssets:<value>", "assetDetail:<id>" and "assetScans:<id>" (as Android's).
    var lookupAssetsResult: @Sendable (String, String) async throws -> KioskLookupResult = { _, _ in throw ApiError(status: 404, code: "not_found") }
    var assetDetailResult: @Sendable (String, String) async throws -> KioskAssetDetail = { _, _ in throw ApiError(status: 404, code: "not_found") }
    var assetScansResult: @Sendable (String, String, Int) async throws -> [AssetScanRow] = { _, _, _ in throw ApiError(status: 404, code: "not_found") }
    /// When set, every Asset Lookup call awaits this (with its recorded name) before answering:
    /// holds a lookup, open or scan-history read in flight.
    var lookupGate: (@Sendable (String) async -> Void)?

    // Rolodex. Options default to empty and duplicates to no matches; the rest throw `unset`.
    var rolodexWorkersResult: @Sendable () async throws -> RolodexList = { throw unset }
    var rolodexWorkerResult: @Sendable (String) async throws -> RolodexDetail = { _ in throw unset }
    var rolodexOptionsResult: @Sendable () async throws -> RolodexOptions = { RolodexOptions() }
    var rolodexDuplicatesResult: @Sendable (RolodexDuplicatesIn) async throws -> [RolodexMatch] = { _ in [] }
    var rolodexCreateResult: @Sendable (RolodexCreateIn) async throws -> RolodexDetail = { _ in throw unset }
    var rolodexUpdateResult: @Sendable (String, RolodexPatch) async throws -> RolodexDetail = { _, _ in throw unset }
    var rolodexPhotoResult: @Sendable (String, Data) async throws -> RolodexPhotoOut = { _, _ in throw unset }
    // Biometric sign-in. The challenge defaults to Android's "nothing enrolled" answer.
    var bioEnrollChallengeResult: @Sendable (String) async throws -> String = { _ in throw unset }
    var bioEnrollResult: @Sendable (BiometricIosEnrollIn) async throws -> BiometricEnrollOut = { _ in throw unset }
    var bioChallengeResult: @Sendable (String) async throws -> BiometricChallengeOut = { _ in throw ApiError(status: 404, code: "no_biometric") }
    var bioSignInResult: @Sendable (String, String, String) async throws -> SessionData = { _, _, _ in throw unset }
    var bioForgetResult: @Sendable (String) async throws -> Void = { _ in }
    /// Every body `biometricEnroll` was called with, in order.
    var bioEnrollBodies: [BiometricIosEnrollIn] { lock.lock(); defer { lock.unlock() }; return _bioEnrollBodies }
    private var _bioEnrollBodies: [BiometricIosEnrollIn] = []

    /// When set, every Rolodex call awaits this (with its name, as in `calls`) before
    /// answering: holds a save, create or upload in flight.
    var rolodexGate: (@Sendable (String) async -> Void)?

    /// Every body `rolodexDuplicates` / `rolodexCreate` was called with, in order.
    var rolodexDuplicateBodies: [RolodexDuplicatesIn] { lock.lock(); defer { lock.unlock() }; return _rolodexDuplicateBodies }
    private var _rolodexDuplicateBodies: [RolodexDuplicatesIn] = []
    var rolodexCreateBodies: [RolodexCreateIn] { lock.lock(); defer { lock.unlock() }; return _rolodexCreateBodies }
    private var _rolodexCreateBodies: [RolodexCreateIn] = []
    /// Every `rolodexUpdate` (id, patch) and `rolodexPhoto` (id, bytes), in order.
    var rolodexPatches: [(id: String, patch: RolodexPatch)] { lock.lock(); defer { lock.unlock() }; return _rolodexPatches }
    private var _rolodexPatches: [(id: String, patch: RolodexPatch)] = []
    var rolodexPhotos: [(id: String, jpeg: Data)] { lock.lock(); defer { lock.unlock() }; return _rolodexPhotos }
    private var _rolodexPhotos: [(id: String, jpeg: Data)] = []

    var calls: [String] { lock.lock(); defer { lock.unlock() }; return _calls }
    var heartbeats: [HeartbeatIn] { lock.lock(); defer { lock.unlock() }; return _heartbeats }
    /// Heartbeat answers handed back to the caller (answered or thrown).
    var heartbeatsAnswered: Int { lock.lock(); defer { lock.unlock() }; return _heartbeatsAnswered }
    private var _heartbeatsAnswered = 0
    /// Every body `postScans` was called with, in order.
    var scanBatches: [KioskScanBatchIn] { lock.lock(); defer { lock.unlock() }; return _scanBatches }

    /// Every body `submitSetup` was called with, in order.
    var submitSetupBodies: [KioskSetupIn] { lock.lock(); defer { lock.unlock() }; return _submitSetupBodies }
    private var _submitSetupBodies: [KioskSetupIn] = []

    /// The `serial` and `tz` each status read was sent with, in order.
    var statusQueries: [(serial: String?, tz: String?)] { lock.lock(); defer { lock.unlock() }; return _statusQueries }
    private var _statusQueries: [(serial: String?, tz: String?)] = []

    /// The status reads and image fetches that have returned (answered or thrown), in order.
    var finished: [String] { lock.lock(); defer { lock.unlock() }; return _finished }

    /// The calls whose body ran on the main thread. A member body runs where its caller runs
    /// (nonisolated async), as URLSessionKioskApi's JSON decoding does.
    var mainThreadCalls: [String] { lock.lock(); defer { lock.unlock() }; return _mainThreadCalls }
    private var _mainThreadCalls: [String] = []

    private func record(_ name: String) {
        let onMain = pthread_main_np() != 0
        lock.lock(); _calls.append(name); if onMain { _mainThreadCalls.append(name) }; lock.unlock()
    }
    private func finish(_ name: String) { lock.lock(); _finished.append(name); lock.unlock() }

    func login(email: String, password: String) async throws -> SessionData { record("login"); return try loginResult() }
    func moveLogin(password: String) async throws -> SessionData { record("moveLogin"); return try moveLoginResult(password) }
    func logout(_ credentials: SignOutCredentials) async { record("logout") }
    func systemStatus() async throws -> SystemStatus { record("status"); return try systemStatusResult() }
    func createPairRequest(serial: String, name: String) async throws -> PairCreated { record("pair"); return try pairCreated() }
    func pollPair(code: String, pollToken: String) async throws -> PairPoll { record("poll"); await pollGate?(); return try pollResult() }
    func heartbeat(_ body: HeartbeatIn) async throws -> HeartbeatResult {
        lock.lock(); _calls.append("heartbeat"); _heartbeats.append(body); lock.unlock()
        let answer = Result { try heartbeatResult(body) }
        await heartbeatGate?()
        lock.withLock { _heartbeatsAnswered += 1 }
        return try answer.get()
    }
    func signOut(serial: String, credentials: SignOutCredentials) async { record("signOut"); await signOutGate?() }
    func me() async throws -> MeInfo { record("me"); return try await meResult() }
    func setupOptions() async throws -> SetupOptions {
        record("setupOptions")
        // The answer is read first, so a held call keeps the answer it had when it started.
        let answer = Result { try setupOptionsResult() }
        await setupOptionsGate?()
        return try answer.get()
    }
    func submitSetup(_ body: KioskSetupIn) async throws -> KioskSetupResult {
        lock.lock(); _submitSetupBodies.append(body); lock.unlock()
        record("submitSetup")
        let answer = Result { try submitSetupResult(body) }
        await submitSetupGate?()
        return try answer.get()
    }
    func syncAssets(initiativeId: String) async throws -> KioskAssetsSync { record("syncAssets"); return try await assets() }
    func syncPeople() async throws -> KioskPeopleSync { record("syncPeople"); return try await people() }
    func syncContainers(initiativeId: String) async throws -> KioskContainersSync { record("syncContainers"); return try await containers() }
    func syncTrucks(initiativeId: String) async throws -> KioskTrucksSync { record("syncTrucks"); return try await trucks() }
    func assetsSyncRaw(initiativeId: String) async throws -> String {
        record("syncAssets")
        if let assetsRaw { return try await assetsRaw() }
        return String(decoding: try KioskJSON.encoder.encode(try await assets()), as: UTF8.self)
    }
    func labelTemplatesRaw(initiativeId: String) async throws -> String { record("labelTemplates"); return try await templatesRaw() }
    func labelFonts(initiativeId: String) async throws -> KioskLabelFonts { record("labelFonts"); return try await fonts() }
    func labelFontContent(id: String, initiativeId: String) async throws -> Data { record("fontContent:\(id)"); return try await fontContent(id) }
    func postScans(_ body: KioskScanBatchIn) async throws -> KioskScanBatchOut {
        lock.lock(); _calls.append("postScans"); _scanBatches.append(body); lock.unlock()
        return try await postScansResult(body)
    }
    func postRfidEnroll(assetId: String, _ body: KioskRfidEnrollIn) async throws -> KioskRfidEnroll { record("rfid"); await rfidGate?(); return try rfidResult(assetId, body) }
    func timeclockStatus(personId: String, serial: String?, tz: String?) async throws -> KioskTimeclockStatus {
        lock.lock(); _statusQueries.append((serial, tz)); lock.unlock()
        record("timeclockStatus"); await statusGate?(personId)
        defer { finish("timeclockStatus:\(personId)") }
        return try statusResult(personId)
    }
    func clockIn(_ body: ClockInIn) async throws -> KioskTimeclockStatus { record("clockIn"); await clockInGate?(); return try clockInResult(body) }
    func clockOut(_ body: ClockOutIn) async throws -> KioskTimeclockStatus { record("clockOut"); return try clockOutResult(body) }
    func issueStationKey(serial: String) async throws -> String { record("issueStationKey"); return try await stationKeyResult(serial) }
    func lookupAssets(serial: String, value: String) async throws -> KioskLookupResult {
        let name = "lookupAssets:\(value)"
        record(name); await lookupGate?(name); return try await lookupAssetsResult(serial, value)
    }
    func assetDetail(serial: String, assetId: String) async throws -> KioskAssetDetail {
        let name = "assetDetail:\(assetId)"
        record(name); await lookupGate?(name); return try await assetDetailResult(serial, assetId)
    }
    func assetScans(serial: String, assetId: String, limit: Int) async throws -> [AssetScanRow] {
        let name = "assetScans:\(assetId)"
        record(name); await lookupGate?(name); return try await assetScansResult(serial, assetId, limit)
    }
    func rolodexWorkers() async throws -> RolodexList {
        record("rolodexWorkers"); await rolodexGate?("rolodexWorkers"); return try await rolodexWorkersResult()
    }
    func rolodexWorker(id: String) async throws -> RolodexDetail {
        record("rolodexWorker"); await rolodexGate?("rolodexWorker"); return try await rolodexWorkerResult(id)
    }
    func rolodexOptions() async throws -> RolodexOptions {
        record("rolodexOptions"); await rolodexGate?("rolodexOptions"); return try await rolodexOptionsResult()
    }
    func rolodexDuplicates(_ body: RolodexDuplicatesIn) async throws -> [RolodexMatch] {
        lock.withLock { _rolodexDuplicateBodies.append(body) }
        record("rolodexDuplicates"); await rolodexGate?("rolodexDuplicates"); return try await rolodexDuplicatesResult(body)
    }
    func rolodexCreate(_ body: RolodexCreateIn) async throws -> RolodexDetail {
        lock.withLock { _rolodexCreateBodies.append(body) }
        record("rolodexCreate"); await rolodexGate?("rolodexCreate"); return try await rolodexCreateResult(body)
    }
    func rolodexUpdate(id: String, patch: RolodexPatch) async throws -> RolodexDetail {
        lock.withLock { _rolodexPatches.append((id, patch)) }
        record("rolodexUpdate"); await rolodexGate?("rolodexUpdate"); return try await rolodexUpdateResult(id, patch)
    }
    func rolodexPhoto(id: String, jpeg: Data) async throws -> RolodexPhotoOut {
        lock.withLock { _rolodexPhotos.append((id, jpeg)) }
        record("rolodexPhoto"); await rolodexGate?("rolodexPhoto"); return try await rolodexPhotoResult(id, jpeg)
    }
    func biometricEnrollChallenge(serial: String) async throws -> String {
        record("bioEnrollChallenge"); return try await bioEnrollChallengeResult(serial)
    }
    func biometricEnroll(_ body: BiometricIosEnrollIn) async throws -> BiometricEnrollOut {
        lock.withLock { _bioEnrollBodies.append(body) }
        record("bioEnroll"); return try await bioEnrollResult(body)
    }
    func biometricChallenge(serial: String) async throws -> BiometricChallengeOut {
        record("bioChallenge"); return try await bioChallengeResult(serial)
    }
    func biometricSignIn(keyId: String, challenge: String, signature: String) async throws -> SessionData {
        record("bioSignIn"); return try await bioSignInResult(keyId, challenge, signature)
    }
    func biometricForget(serial: String) async throws {
        record("bioForget"); try await bioForgetResult(serial)
    }
    func fetchImage(url: String) async throws -> Data {
        record("image"); await imageGate?(url)
        defer { finish("image:\(url)") }
        return try imageResult(url)
    }
}

/// A SessionRefresher whose answers are set per test (Android `FakeRefresher`).
final class FakeRefresher: SessionRefresher, @unchecked Sendable {
    private let lock = NSLock()
    private var _cleared = 0
    private var _stored: SessionData?
    private var _adoptedCookie: PairCookie?
    var refreshResult: @Sendable () -> SessionData? = { nil }

    let sessionEnded: AsyncStream<Void>
    private let continuation: AsyncStream<Void>.Continuation

    init() { (sessionEnded, continuation) = AsyncStream.makeStream(of: Void.self, bufferingPolicy: .bufferingNewest(1)) }

    var cleared: Int { lock.lock(); defer { lock.unlock() }; return _cleared }
    var stored: SessionData? { lock.lock(); defer { lock.unlock() }; return _stored }
    var adoptedCookie: PairCookie? { lock.lock(); defer { lock.unlock() }; return _adoptedCookie }

    func refresh() async -> SessionData? { refreshResult() }
    func store(_ data: SessionData) async { lock.lock(); _stored = data; lock.unlock() }
    func adopt(_ data: SessionData, cookie: PairCookie?) async { lock.lock(); _stored = data; _adoptedCookie = cookie; lock.unlock() }
    func clear() async { lock.lock(); _cleared += 1; _stored = nil; _adoptedCookie = nil; lock.unlock() }
    func signOutLocally() async -> SignOutCredentials {
        lock.lock(); defer { lock.unlock() }
        let credentials = SignOutCredentials(apiUrl: "https://api.test", accessToken: _stored?.accessToken, refreshCookie: _adoptedCookie?.value)
        _cleared += 1; _stored = nil; _adoptedCookie = nil
        return credentials
    }
    func emitSessionEnded() { continuation.yield() }
}

func fakeSession(roles: [String] = ["worker"], maxRank: Int = 20, mustChange: Bool = false, kioskMove: KioskMove? = nil,
                 personId: String = "p1") -> SessionData {
    SessionData(
        accessToken: "tok", expiresIn: 900, sessionExpiresAt: "2026-09-16T00:00:00Z",
        person: PersonOut(id: personId, firstName: "Tina", lastName: "T", displayName: "Tina T"),
        roles: roles, mustChangePassword: mustChange, perms: ["kiosk": ["view": true]], maxRank: maxRank, kioskMove: kioskMove
    )
}

func testSelection(initiativeId: String) -> KioskSetupSelection {
    KioskSetupSelection(initiativeId: initiativeId, initiativeName: "Move", siteId: "s1", siteName: "HQ", siteRole: "source", scanStatus: "pre_stage", scanLabel: "Pre-stage")
}

/// Polls `condition` on the main actor until it holds, checking after every
/// yield (about 1 ms apart), for at most `timeout`. Returns whether it held.
/// For positive waits only: a check that something did NOT happen asserts a
/// waiter/pending count instead of waiting for nothing.
@MainActor @discardableResult
func waitUntil(timeout: Duration = .seconds(3), _ condition: @MainActor () -> Bool) async -> Bool {
    let clock = ContinuousClock()
    let deadline = clock.now + timeout
    while clock.now < deadline {
        if condition() { return true }
        await Task.yield()
        try? await Task.sleep(for: .milliseconds(1))
    }
    return condition()
}

/// `waitUntil` for a condition that has to be awaited (an actor's state).
@discardableResult
func waitUntilAsync(timeout: Duration = .seconds(3), _ condition: () async -> Bool) async -> Bool {
    let clock = ContinuousClock()
    let deadline = clock.now + timeout
    while clock.now < deadline {
        if await condition() { return true }
        await Task.yield()
        try? await Task.sleep(for: .milliseconds(1))
    }
    return await condition()
}

/// A hand-cranked sleeper: each `sleep` parks until the test's `tick()` resumes it.
/// Nothing is banked: `tick()` waits for a sleeper to be registered, then resumes
/// the oldest one. A canceled sleeper removes only its own entry, synchronously,
/// so `waiterCount` is exact the moment `cancel()` returns.
final class TickGate: @unchecked Sendable {
    private let lock = NSLock()
    private var waiters: [(id: Int, cont: CheckedContinuation<Void, Error>)] = []
    private var canceled: Set<Int> = []
    private var nextId = 0

    var waiterCount: Int { lock.withLock { waiters.count } }

    func sleep(_ d: Duration) async throws {
        let id = lock.withLock { nextId += 1; return nextId }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
                let already = lock.withLock { () -> Bool in
                    if canceled.remove(id) != nil { return true }
                    waiters.append((id, c))
                    return false
                }
                if already { c.resume(throwing: CancellationError()) }
            }
        } onCancel: {
            let c = lock.withLock { () -> CheckedContinuation<Void, Error>? in
                guard let i = waiters.firstIndex(where: { $0.id == id }) else { canceled.insert(id); return nil }
                return waiters.remove(at: i).cont
            }
            c?.resume(throwing: CancellationError())
        }
    }

    /// Waits (bounded) until at least `n` sleepers are parked.
    @discardableResult
    func waitForSleepers(_ n: Int = 1) async -> Bool {
        await waitUntilAsync { self.waiterCount >= n }
    }

    /// Resumes the oldest parked sleeper, waiting (bounded) for one to park first.
    /// Returns false when none did: a tick is never saved for a later sleeper.
    @discardableResult
    func tick() async -> Bool {
        guard await waitForSleepers(1) else { return false }
        let c = lock.withLock { waiters.isEmpty ? nil : waiters.removeFirst().cont }
        c?.resume()
        return c != nil
    }
}
