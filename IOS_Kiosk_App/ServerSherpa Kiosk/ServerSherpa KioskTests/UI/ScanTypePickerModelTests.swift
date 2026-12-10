import Testing
import Foundation
@testable import ServerSherpa_Kiosk

/// A call counter the gates share across tasks.
private final class CallCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    func next() -> Int { lock.lock(); defer { lock.unlock() }; n += 1; return n }
}

@MainActor
struct ScanTypePickerModelTests {
    private let api = FakeKioskApi()
    private let prefs = KioskPrefs(defaults: freshDefaults())
    private let identity: Identity
    private let store: KioskStore

    private static let both = SetupOptions(scanTypes: [SetupOptionScanType(key: "pre_stage", label: "Pre-stage", color: "#abc"),
                                                       SetupOptionScanType(key: "packed", label: "Packed", color: "#0a0")])
    private static let onlyPreStage = SetupOptions(scanTypes: [SetupOptionScanType(key: "pre_stage", label: "Pre-stage", color: "#abc")])

    init() throws {
        identity = Identity(prefs: prefs, secrets: MemorySecretStore())
        store = KioskStore(modelContainer: try KioskSchema.inMemoryContainer())
        prefs.setupSelection = KioskSetupSelection(initiativeId: "i1", initiativeName: "Move A", siteId: "s1", siteName: "Dock 4", siteRole: "source",
                                                   scanStatus: "pre_stage", scanLabel: "Pre-stage", labelKind: "front")
        prefs.setupState = .complete
        let options = Self.both
        api.setupOptionsResult = { options }
    }

    private func makeModel() -> ScanTypePickerModel { ScanTypePickerModel(api: api, prefs: prefs, identity: identity) }

    private func acceptSetup() {
        api.submitSetupResult = { KioskSetupResult(deviceId: "d", initiativeId: $0.initiativeId, initiativeName: "Move A", siteId: $0.siteId, siteName: "Dock 4", siteRole: "source", scanStatus: $0.scanStatus, scanStatusLabel: "Packed") }
    }

    /// A gate that holds a call until `release()`; a release before the call is kept.
    private func hold() -> (gate: @Sendable () async -> Void, release: () -> Void) {
        let (stream, continuation) = AsyncStream<Void>.makeStream()
        return ({ for await _ in stream { break } }, { continuation.yield() })
    }

    @Test func openReadsTheCurrentTypeAndLoadsTheList() async {
        let model = makeModel()
        model.open()
        #expect(model.current == "pre_stage")
        #expect(model.options == nil)
        #expect(!model.loadError)
        await waitUntil { model.options != nil }
        #expect(model.options?.map(\.key) == ["pre_stage", "packed"])
        #expect(api.calls == ["setupOptions"])
    }

    @Test func aFailedLoadShowsTheErrorAndRetryLoadsAgain() async {
        api.setupOptionsResult = { throw ApiError(status: 0, code: "network") }
        let model = makeModel()
        model.open()
        await waitUntil { model.loadError }
        #expect(model.loadError)
        #expect(model.options == nil)
        let options = Self.both
        api.setupOptionsResult = { options }
        model.load()
        #expect(!model.loadError)
        #expect(model.options == nil)
        await waitUntil { model.options != nil }
        #expect(model.options?.count == 2)
        #expect(api.calls.filter { $0 == "setupOptions" }.count == 2)
    }

    @Test func aSupersededLoadNeverLands() async throws {
        let (first, release) = hold()
        let calls = CallCounter()
        let a = Self.onlyPreStage, b = Self.both
        api.setupOptionsResult = { calls.next() == 1 ? a : b }
        let counter = CallCounter()
        api.setupOptionsGate = { if counter.next() == 1 { await first() } }
        let model = makeModel()
        model.open()
        await waitUntil { api.calls.count == 1 }
        model.load()
        await waitUntil { model.options?.count == 2 }
        #expect(model.options?.count == 2)
        release()
        try await Task.sleep(for: .milliseconds(50))
        #expect(model.options?.count == 2)
    }

    @Test func pickingTheCurrentTypeClosesWithNoCall() {
        let model = makeModel()
        model.open()
        model.pick("pre_stage")
        #expect(model.done)
        #expect(model.saving == nil)
        #expect(!api.calls.contains("submitSetup"))
    }

    @Test func pickingAnotherTypeSavesServerFirstThenTheDevice() async {
        acceptSetup()
        let (gate, release) = hold()
        api.submitSetupGate = gate
        let model = makeModel()
        model.open()
        model.pick("packed")
        await waitUntil { api.calls.contains("submitSetup") }
        #expect(model.saving == "packed")
        #expect(prefs.setupSelection?.scanStatus == "pre_stage")
        #expect(!model.done)
        #expect(api.submitSetupBodies == [KioskSetupIn(serial: identity.current.serial, initiativeId: "i1", siteId: "s1", scanStatus: "packed")])
        #expect(api.submitSetupBodies.first?.stationType == nil)
        release()
        await waitUntil { model.done }
        #expect(model.done)
        #expect(model.saving == nil)
        #expect(prefs.setupSelection?.scanStatus == "packed")
        #expect(prefs.setupSelection?.scanLabel == "Packed")
        #expect(prefs.setupSelection?.labelKind == "front")
        #expect(prefs.setupSelection?.initiativeId == "i1")
        #expect(prefs.setupSelection?.siteId == "s1")
        #expect(prefs.setupState == .complete)
        #expect(!api.calls.contains("syncAssets"))
    }

    @Test func aFailedSaveKeepsTheOldTypeAndShowsTheCode() async {
        api.submitSetupResult = { _ in throw ApiError(status: 410, code: "bad_initiative") }
        let model = makeModel()
        model.open()
        model.pick("packed")
        await waitUntil { model.saveError == "bad_initiative" }
        #expect(model.saveError == "bad_initiative")
        #expect(model.saving == nil)
        #expect(!model.done)
        #expect(prefs.setupSelection?.scanStatus == "pre_stage")
        acceptSetup()
        model.pick("packed")
        #expect(model.saveError == nil)
        await waitUntil { model.done }
        #expect(model.done)
    }

    @Test func aNonApiErrorReadsUnknownError() async {
        api.submitSetupResult = { _ in throw URLError(.timedOut) }
        let model = makeModel()
        model.open()
        model.pick("packed")
        await waitUntil { model.saveError != nil }
        #expect(model.saveError == "unknown_error")
    }

    @Test func aSecondPickWhileSavingIsIgnored() async {
        acceptSetup()
        let (gate, release) = hold()
        api.submitSetupGate = gate
        let model = makeModel()
        model.open()
        model.pick("packed")
        model.pick("pre_stage")
        await waitUntil { api.calls.contains("submitSetup") }
        #expect(api.calls.filter { $0 == "submitSetup" }.count == 1)
        #expect(model.saving == "packed")
        #expect(!model.done)                    // the current-type pick did not close the card mid-save
        model.pick("packed")
        for _ in 0..<20 { await Task.yield() }
        #expect(api.calls.filter { $0 == "submitSetup" }.count == 1)
        #expect(model.saving == "packed")
        #expect(!model.done)
        release()
        await waitUntil { model.done }
    }

    @Test func aSetupClearedMidCallIsNotWrittenBack() async {
        acceptSetup()
        let (gate, release) = hold()
        api.submitSetupGate = gate
        let model = makeModel()
        model.open()
        model.pick("packed")
        await waitUntil { api.calls.contains("submitSetup") }
        prefs.setupSelection = nil
        release()
        await waitUntil { model.done }
        #expect(model.done)
        #expect(prefs.setupSelection == nil)
    }

    @Test func aSaveFinishesAfterTheModelIsLetGo() async {
        acceptSetup()
        let (gate, release) = hold()
        api.submitSetupGate = gate
        var model: ScanTypePickerModel? = makeModel()
        model?.open()
        model?.pick("packed")
        await waitUntil { api.calls.contains("submitSetup") }
        model = nil
        release()
        await waitUntil { prefs.setupSelection?.scanStatus == "packed" }
        #expect(prefs.setupSelection?.scanStatus == "packed")
    }

    @Test func openStartsCleanAfterAFailure() async {
        api.submitSetupResult = { _ in throw ApiError(status: 410, code: "bad_initiative") }
        let model = makeModel()
        model.open()
        model.pick("packed")
        await waitUntil { model.saveError != nil }
        acceptSetup()
        model.open()
        #expect(model.saveError == nil)
        #expect(model.options == nil)
        #expect(!model.done)
        #expect(model.current == "pre_stage")
        await waitUntil { model.options != nil }
        #expect(model.options?.count == 2)
    }

    @Test func aScanAfterAChangeIsQueuedWithTheNewType() async throws {
        let asset = KioskAssetRow(id: "a1", assetId: "A-1", name: "Rack", rfid: "000000000000000000100348", serialNumber: "SN1", makeModel: "Dell")
        try await store.replaceRoster(assets: [asset], people: [], containers: [], trucks: [],
                                      meta: SyncMeta(initiativeId: "i1", initiativeName: "Move A", assets: 1, people: 0, containers: 0, trucks: 0, syncedAt: "now"))
        let outbox = Outbox(store: MemoryOutboxStore(), api: api, serial: { "kiosk-ios-test" }, backgroundTask: NoBackgroundTasking())
        let vm = ScanViewModel(store: store, sync: Sync(api: api, store: store), outbox: outbox, prefs: prefs, flash: FlashController(), sound: nil)
        await vm.loadRoster()
        acceptSetup()
        let model = makeModel()
        model.open()
        model.pick("packed")
        await waitUntil { model.done }
        await vm.onScan("A-1")
        #expect(outbox.snapshot.rows.first?.scanStatus == "packed")
    }
}
