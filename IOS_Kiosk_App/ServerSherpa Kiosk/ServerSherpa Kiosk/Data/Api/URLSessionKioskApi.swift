import Foundation

/// Redirects that leave the original origin (scheme, host, port; default ports
/// normalized): a credentialed request (Authorization or Cookie), a request with a
/// body or anything but a GET is not followed, so its 3xx comes back as the answer
/// (a non-2xx `ApiError`). A credential-less GET (a presigned image) still follows,
/// with any Cookie/Authorization stripped. Same-origin redirects are untouched.
final class RedirectGuard: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(Self.decide(request, original: task.originalRequest ?? task.currentRequest))
    }

    /// The request to follow, or nil to stop at the redirect.
    static func decide(_ request: URLRequest, original: URLRequest?) -> URLRequest? {
        guard let target = request.url else { return nil }
        if sameOrigin(original?.url, target) { return request }
        let method = (original?.httpMethod ?? "GET").uppercased()
        let hasBody = original?.httpBody != nil || original?.httpBodyStream != nil
        let credentialed = original?.value(forHTTPHeaderField: "Authorization") != nil
            || original?.value(forHTTPHeaderField: "Cookie") != nil
        if method != "GET" || hasBody || credentialed { return nil }
        var copy = request
        copy.setValue(nil, forHTTPHeaderField: "Cookie")
        copy.setValue(nil, forHTTPHeaderField: "Authorization")
        return copy
    }

    /// Same scheme, host and port (an absent port is the scheme's default).
    static func sameOrigin(_ a: URL?, _ b: URL?) -> Bool {
        guard let a, let b else { return false }
        func port(_ u: URL) -> Int? { u.port ?? (u.scheme?.lowercased() == "https" ? 443 : u.scheme?.lowercased() == "http" ? 80 : nil) }
        return a.scheme?.lowercased() == b.scheme?.lowercased()
            && a.host?.lowercased() == b.host?.lowercased()
            && port(a) == port(b)
    }
}

final class URLSessionKioskApi: KioskApi {
    private let apiUrl: @Sendable () async -> String
    private let session: URLSession
    private let sessionStore: SessionStore
    private let cookies: RefreshCookie

    init(apiUrl: @escaping @Sendable () async -> String, session: URLSession, sessionStore: SessionStore, cookies: RefreshCookie) {
        self.apiUrl = apiUrl
        self.session = session
        self.sessionStore = sessionStore
        self.cookies = cookies
    }

    /// Ephemeral, with URLSession's cookie handling off: the refresh cookie is
    /// the only cookie the kiosk keeps, and `RefreshCookie` keeps it.
    /// `RedirectGuard` keeps credentials and bodies from following a redirect
    /// to another origin (URLSession would forward custom headers).
    static func makeSession(protocolClasses: [AnyClass]? = nil) -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.httpCookieAcceptPolicy = .never
        config.timeoutIntervalForRequest = 20
        if let protocolClasses { config.protocolClasses = protocolClasses }
        return URLSession(configuration: config, delegate: RedirectGuard(), delegateQueue: nil)
    }

    // MARK: plumbing
    // The static helpers are shared with `URLSessionStationApi`, which builds, runs and
    // parses its requests the same way but never through `authed`.

    typealias Response = (data: Data, http: HTTPURLResponse)

    static func url(_ string: String) throws -> URL {
        guard let url = URL(string: string) else { throw ApiError.network() }
        return url
    }

    static func request(_ url: URL, _ method: String = "GET") -> URLRequest {
        var r = URLRequest(url: url)
        r.httpMethod = method
        return r
    }

    static func request<T: Encodable>(_ url: URL, post body: T) throws -> URLRequest {
        try request(url, "POST", json: body)
    }

    /// `body` as JSON under any method (PATCH, PUT).
    static func request<T: Encodable>(_ url: URL, _ method: String, json body: T) throws -> URLRequest {
        var r = request(url, method)
        r.setValue("application/json; charset=utf-8", forHTTPHeaderField: "Content-Type")
        do {
            r.httpBody = try KioskJSON.encoder.encode(body)
        } catch {
            throw ApiError(status: 0, code: "encode_failed")
        }
        return r
    }

    /// Percent-encodes a path segment or query value (URLEncoder with `+` as `%20`).
    static func q(_ value: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }

    private func execute(_ request: URLRequest) async throws -> Response {
        try await Self.execute(request, on: session)
    }

    /// Runs `request` on `session`: a transport failure is `ApiError.network()`, a canceled call `CancellationError`.
    static func execute(_ request: URLRequest, on session: URLSession) async throws -> Response {
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else { throw ApiError.network() }
            return (data, http)
        } catch let e as ApiError {
            throw e
        } catch {
            // A canceled call (the screen went away) is not "Can't reach the portal".
            if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
                throw CancellationError()
            }
            throw ApiError.network()
        }
    }

    /// Non-2xx → `ApiError` from the body; else the decoded body. A 2xx body
    /// that does not decode reads as `unknown_error` with its status.
    static func parse<T: Decodable>(_ response: Response, as type: T.Type = T.self) throws -> T {
        guard (200..<300).contains(response.http.statusCode) else {
            throw ApiError.from(status: response.http.statusCode, body: response.data)
        }
        do {
            return try KioskJSON.decoder.decode(T.self, from: response.data)
        } catch {
            throw ApiError(status: response.http.statusCode, code: "unknown_error")
        }
    }

    /// Non-2xx → `ApiError` from the body; else the body as UTF-8 text, untouched.
    private static func text(_ response: Response) throws -> String {
        guard (200..<300).contains(response.http.statusCode) else {
            throw ApiError.from(status: response.http.statusCode, body: response.data)
        }
        return String(decoding: response.data, as: UTF8.self)
    }

    /// Unauthenticated call. `build` gets the API base URL.
    private func plain(_ build: (String) throws -> URLRequest) async throws -> Response {
        try await execute(try build(await apiUrl()))
    }

    /// Authenticated call: refresh when stale, bearer header, one refresh + one
    /// retry on 401; a failed refresh or a second 401 ends the session.
    private func authed(_ build: (String) throws -> URLRequest) async throws -> Response {
        if await sessionStore.tokenIsStale() { _ = await sessionStore.refresh() }
        var started = await sessionStore.generation()
        func go() async throws -> Response {
            var request = try build(await apiUrl())
            if let token = await sessionStore.accessToken() {
                request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
            }
            return try await execute(request)
        }
        var response = try await go()
        if response.http.statusCode == 401 {
            let outcome = await sessionStore.refreshOutcome()
            switch outcome {
            case .ok:
                started = await sessionStore.generation()   // the refresh itself stored a new session
                response = try await go()
                if response.http.statusCode == 401 { await sessionStore.notifySessionEnded(cookieRejected: true, ifGeneration: started) }
            case .rejected:
                await sessionStore.notifySessionEnded(cookieRejected: true, ifGeneration: started)
            case .transient:
                await sessionStore.notifySessionEnded(cookieRejected: false, ifGeneration: started)
            case .superseded:
                break   // a sign-in/out happened meanwhile: the 401 belongs to the old session
            }
        }
        return response
    }

    /// A signed-in answer: keep the refresh cookie and the session.
    private func signedIn(_ response: Response) async throws -> SessionData {
        let data: SessionData = try Self.parse(response)
        if let url = response.http.url { cookies.capture(from: response.http, url: url) }
        await sessionStore.store(data)
        return data
    }

    // MARK: auth

    func login(email: String, password: String) async throws -> SessionData {
        let response = try await plain { try Self.request(Self.url("\($0)/auth/login"), post: LoginIn(email: email, password: password)) }
        return try await signedIn(response)
    }

    func moveLogin(password: String) async throws -> SessionData {
        let response = try await plain { try Self.request(Self.url("\($0)/kiosk/move-login"), post: MoveLoginIn(password: password)) }
        return try await signedIn(response)
    }

    func logout(_ credentials: SignOutCredentials) async {
        guard let url = URL(string: "\(credentials.apiUrl)/auth/logout") else { return }
        var request = Self.request(url, "POST")
        if let value = credentials.refreshCookie {
            request.setValue("\(RefreshCookie.name)=\(value)", forHTTPHeaderField: "Cookie")
        }
        _ = try? await execute(request)   // best effort: local state is already gone
    }

    func me() async throws -> MeInfo {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/auth/me")) })
    }

    func systemStatus() async throws -> SystemStatus {
        try Self.parse(await plain { try Self.request(Self.url("\($0)/system/status")) })
    }

    // MARK: pairing

    func createPairRequest(serial: String, name: String) async throws -> PairCreated {
        try Self.parse(await plain { try Self.request(Self.url("\($0)/kiosk/pair"), post: PairCreateIn(serial: serial, name: name)) })
    }

    func pollPair(code: String, pollToken: String) async throws -> PairPoll {
        let response = try await plain { try Self.request(Self.url("\($0)/kiosk/pair/\(Self.q(code))/poll"), post: PairPollIn(pollToken: pollToken)) }
        if response.http.statusCode == 404 { return PairPoll(status: .expired, session: nil) }
        let out: PairPollOut = try Self.parse(response)
        let status = PairStatus.fromWire(out.status)
        // Nothing is kept here: KioskAuth.completePair adopts the session and cookie
        // only if the pair view still wants this answer.
        var cookie: PairCookie?
        if status == .approved, let url = response.http.url,
           let parsed = RefreshCookie.parse(from: response.http, url: url), let value = parsed.value {
            cookie = PairCookie(host: parsed.host, value: value)
        }
        return PairPoll(status: status, session: out.session, cookie: cookie)
    }

    // MARK: heartbeat

    func heartbeat(_ body: HeartbeatIn) async throws -> HeartbeatResult {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/heartbeat"), post: body) })
    }

    /// Not `authed`: no refresh or retry, the session is already gone locally.
    func signOut(serial: String, credentials: SignOutCredentials) async {
        guard var request = try? Self.request(Self.url("\(credentials.apiUrl)/kiosk/sign-out"), post: KioskSignOutIn(serial: serial)) else { return }
        if let token = credentials.accessToken { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        _ = try? await execute(request)
    }

    // MARK: setup & sync

    func setupOptions() async throws -> SetupOptions {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/setup-options?surface=kiosk_app")) })
    }

    func submitSetup(_ body: KioskSetupIn) async throws -> KioskSetupResult {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/setup"), post: body) })
    }

    /// Decodes the same text `assetsSyncRaw` keeps.
    func syncAssets(initiativeId: String) async throws -> KioskAssetsSync {
        let text = try await assetsSyncRaw(initiativeId: initiativeId)
        do {
            return try KioskJSON.decoder.decode(KioskAssetsSync.self, from: Data(text.utf8))
        } catch {
            throw ApiError(status: 200, code: "unknown_error")
        }
    }

    func syncPeople() async throws -> KioskPeopleSync {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/sync/people")) })
    }

    func syncContainers(initiativeId: String) async throws -> KioskContainersSync {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/sync/containers?initiative_id=\(Self.q(initiativeId))")) })
    }

    func syncTrucks(initiativeId: String) async throws -> KioskTrucksSync {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/sync/trucks?initiative_id=\(Self.q(initiativeId))")) })
    }

    // MARK: labels

    func assetsSyncRaw(initiativeId: String) async throws -> String {
        try Self.text(await authed { try Self.request(Self.url("\($0)/kiosk/sync/assets?initiative_id=\(Self.q(initiativeId))")) })
    }

    func labelTemplatesRaw(initiativeId: String) async throws -> String {
        try Self.text(await authed { try Self.request(Self.url("\($0)/kiosk/sync/label-templates?initiative_id=\(Self.q(initiativeId))")) })
    }

    func labelFonts(initiativeId: String) async throws -> KioskLabelFonts {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/labels/fonts?initiative_id=\(Self.q(initiativeId))")) })
    }

    func labelFontContent(id: String, initiativeId: String) async throws -> Data {
        let response = try await authed {
            try Self.request(Self.url("\($0)/kiosk/labels/fonts/\(Self.q(id))/content?initiative_id=\(Self.q(initiativeId))"))
        }
        guard (200..<300).contains(response.http.statusCode) else {
            throw ApiError.from(status: response.http.statusCode, body: response.data)
        }
        return response.data
    }

    // MARK: biometric sign-in

    func biometricEnrollChallenge(serial: String) async throws -> String {
        let out: BiometricEnrollChallengeOut = try Self.parse(await authed {
            try Self.request(Self.url("\($0)/kiosk/biometric/enroll-challenge"), post: BiometricSerialIn(serial: serial))
        })
        return out.nonce
    }

    func biometricEnroll(_ body: BiometricIosEnrollIn) async throws -> BiometricEnrollOut {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/biometric/enroll"), post: body) })
    }

    func biometricChallenge(serial: String) async throws -> BiometricChallengeOut {
        try Self.parse(await plain { try Self.request(Self.url("\($0)/kiosk/biometric/challenge"), post: BiometricSerialIn(serial: serial)) })
    }

    func biometricSignIn(keyId: String, challenge: String, signature: String) async throws -> SessionData {
        let response = try await plain {
            try Self.request(Self.url("\($0)/kiosk/biometric/sign-in"), post: BiometricSignInIn(keyId: keyId, challenge: challenge, signature: signature))
        }
        return try await signedIn(response)
    }

    func biometricForget(serial: String) async throws {
        let response = try await authed { try Self.request(Self.url("\($0)/kiosk/biometric?serial=\(Self.q(serial))"), "DELETE") }
        guard (200..<300).contains(response.http.statusCode) else {
            throw ApiError.from(status: response.http.statusCode, body: response.data)
        }
    }

    // MARK: scans, RFID, timeclock

    func postScans(_ body: KioskScanBatchIn) async throws -> KioskScanBatchOut {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/scans"), post: body) })
    }

    func postRfidEnroll(assetId: String, _ body: KioskRfidEnrollIn) async throws -> KioskRfidEnroll {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/assets/\(Self.q(assetId))/rfid"), post: body) })
    }

    func timeclockStatus(personId: String, serial: String?, tz: String?) async throws -> KioskTimeclockStatus {
        let query = [serial.map { "serial=\(Self.q($0))" }, tz.map { "tz=\(Self.q($0))" }].compactMap { $0 }.joined(separator: "&")
        let suffix = query.isEmpty ? "" : "?\(query)"
        return try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/timeclock/\(Self.q(personId))\(suffix)")) })
    }

    func clockIn(_ body: ClockInIn) async throws -> KioskTimeclockStatus {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/timeclock/clock-in"), post: body) })
    }

    func clockOut(_ body: ClockOutIn) async throws -> KioskTimeclockStatus {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/timeclock/clock-out"), post: body) })
    }

    // MARK: Asset Lookup

    func lookupAssets(serial: String, value: String) async throws -> KioskLookupResult {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/assets/lookup?serial=\(Self.q(serial))&q=\(Self.q(value))")) })
    }

    func assetDetail(serial: String, assetId: String) async throws -> KioskAssetDetail {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/assets/\(Self.q(assetId))?serial=\(Self.q(serial))")) })
    }

    func assetScans(serial: String, assetId: String, limit: Int) async throws -> [AssetScanRow] {
        try Self.parse(await authed {
            try Self.request(Self.url("\($0)/kiosk/assets/\(Self.q(assetId))/scans?serial=\(Self.q(serial))&limit=\(limit)"))
        })
    }

    // MARK: Time Clock station

    func issueStationKey(serial: String) async throws -> String {
        let out: StationKeyOut = try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/station-key"), post: StationKeyIn(serial: serial)) })
        return out.key
    }

    // MARK: Rolodex

    func rolodexWorkers() async throws -> RolodexList {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/rolodex/workers")) })
    }

    func rolodexWorker(id: String) async throws -> RolodexDetail {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/rolodex/workers/\(Self.q(id))")) })
    }

    func rolodexOptions() async throws -> RolodexOptions {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/rolodex/options")) })
    }

    func rolodexDuplicates(_ body: RolodexDuplicatesIn) async throws -> [RolodexMatch] {
        let out: RolodexDuplicatesOut = try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/rolodex/duplicates"), post: body) })
        return out.matches
    }

    func rolodexCreate(_ body: RolodexCreateIn) async throws -> RolodexDetail {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/rolodex/workers"), post: body) })
    }

    func rolodexUpdate(id: String, patch: RolodexPatch) async throws -> RolodexDetail {
        try Self.parse(await authed { try Self.request(Self.url("\($0)/kiosk/rolodex/workers/\(Self.q(id))"), "PATCH", json: patch) })
    }

    /// The body is in-memory `Data`, so URLSession sends a Content-Length (the server
    /// answers 411 without one), and a 401 retry sends the same bytes again.
    func rolodexPhoto(id: String, jpeg: Data) async throws -> RolodexPhotoOut {
        try Self.parse(await authed {
            var r = Self.request(try Self.url("\($0)/kiosk/rolodex/workers/\(Self.q(id))/photo"), "PUT")
            r.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
            r.httpBody = jpeg
            return r
        })
    }

    // MARK: images

    func fetchImage(url: String) async throws -> Data {
        let response = try await execute(Self.request(try Self.url(url)))
        guard (200..<300).contains(response.http.statusCode) else {
            throw ApiError.from(status: response.http.statusCode, body: response.data)
        }
        return response.data
    }
}
