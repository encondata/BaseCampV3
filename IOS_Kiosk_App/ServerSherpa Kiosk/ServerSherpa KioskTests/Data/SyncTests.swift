import Testing
import Foundation
@testable import ServerSherpa_Kiosk

@MainActor
struct SyncTests {
    private let api: FakeKioskApi
    private let store: KioskStore

    init() throws {
        api = FakeKioskApi()
        // Android's fake answers every sync endpoint with an empty list by default.
        api.assets = { KioskAssetsSync(initiativeId: "i1", initiativeName: "Move A", generatedAt: "now") }
        api.people = { KioskPeopleSync(generatedAt: "now") }
        api.containers = { KioskContainersSync(initiativeId: "i1", generatedAt: "now") }
        api.trucks = { KioskTrucksSync(initiativeId: "i1", generatedAt: "now") }
        store = KioskStore(modelContainer: try KioskSchema.inMemoryContainer())
    }

    private func sync() -> Sync { Sync(api: api, store: store, clock: { 1_700_000_000_000 }) }

    private func assets(_ rows: [KioskAssetRow]) -> @Sendable () async throws -> KioskAssetsSync {
        { KioskAssetsSync(initiativeId: "i1", initiativeName: "Move A", generatedAt: "now", assets: rows) }
    }

    @Test func successReplacesTablesAndWritesMeta() async throws {
        api.assets = assets([KioskAssetRow(id: "a1", assetId: "A-1", makeModel: "X"), KioskAssetRow(id: "a2", assetId: "A-2", makeModel: "Y")])
        api.people = { KioskPeopleSync(generatedAt: "now", people: [KioskPersonRow(id: "p1", displayName: "Tina T", firstName: "Tina", lastName: "T")]) }
        let s = sync()
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        let st = s.status
        #expect(st.phase == .done); #expect(st.assets == 2); #expect(st.people == 1); #expect(st.containers == 0); #expect(st.trucks == 0)
        #expect(st.syncedAt == "2023-11-14T22:13:20Z")
        #expect(st.error == nil)
        #expect(try await store.counts().assets == 2)
        let meta = try await store.meta()
        #expect(meta?.initiativeName == "Move A"); #expect(meta?.assets == 2)
        #expect(s.rosterVersion == 1)
        // A second sync with fewer assets replaces, not appends.
        api.assets = assets([KioskAssetRow(id: "a9", assetId: "A-9", makeModel: "Z")])
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        #expect(try await store.assets().map(\.id) == ["a9"])
        #expect(s.rosterVersion == 2)
    }

    @Test func successCountsComeFromAllFourTables() async throws {
        api.assets = assets([KioskAssetRow(id: "a1")])
        api.people = { KioskPeopleSync(generatedAt: "now", people: [KioskPersonRow(id: "p1", displayName: "A"), KioskPersonRow(id: "p2", displayName: "B")]) }
        api.containers = { KioskContainersSync(initiativeId: "i1", generatedAt: "now", containers: [KioskContainerRow(id: "c1", name: "C1"), KioskContainerRow(id: "c2", name: "C2"), KioskContainerRow(id: "c3", name: "C3")]) }
        api.trucks = { KioskTrucksSync(initiativeId: "i1", generatedAt: "now", trucks: [KioskTruckRow(id: "t1", name: "T1")]) }
        let s = sync()
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        let parts = zip(SyncPart.names, [1, 2, 3, 1, 0, 0]).map { SyncPart(name: $0, state: .done, count: $1) }
        #expect(s.status == SyncStatus(phase: .done, assets: 1, people: 2, containers: 3, trucks: 1, syncedAt: "2023-11-14T22:13:20Z", error: nil, parts: parts))
        #expect(try await store.meta() == SyncMeta(initiativeId: "i1", initiativeName: "Move A", assets: 1, people: 2, containers: 3, trucks: 1, syncedAt: "2023-11-14T22:13:20Z"))
        #expect(Set(api.calls) == ["syncAssets", "syncPeople", "syncContainers", "syncTrucks", "labelTemplates", "labelFonts"])
    }

    @Test func failedFetchLeavesTablesAndReportsCode() async throws {
        api.assets = assets([KioskAssetRow(id: "a1", assetId: "A-1", makeModel: "X")])
        let s = sync()
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        let metaBefore = try await store.meta()
        api.people = { throw ApiError(status: 0, code: "network") }
        await s.runNow(initiativeId: "i1", initiativeName: "Move B")
        #expect(s.status.phase == .error)
        #expect(s.status.error == "network")
        #expect(s.status.assets == 1)          // previous counts kept
        #expect(try await store.counts().assets == 1)
        #expect(try await store.meta() == metaBefore)
        #expect(s.rosterVersion == 1)
    }

    @Test func nonApiFailureReportsUnknownError() async {
        struct Boom: Error {}
        api.trucks = { throw Boom() }
        let s = sync()
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        #expect(s.status.phase == .error)
        #expect(s.status.error == "unknown_error")
        #expect(s.status.assets == nil)
    }

    @Test func runStartsInTheBackground() async {
        api.assets = assets([KioskAssetRow(id: "a1")])
        let s = sync()
        s.run(initiativeId: "i1", initiativeName: "Move A")
        await waitUntil { s.status.phase == .done }
        #expect(s.status.assets == 1)
    }

    @Test func supersededRunDoesNotOverwriteNewerRun() async throws {
        let gate = TickGate()
        let first = LockedFlag(true)
        api.assets = {
            if first.value {
                first.value = false
                try await gate.sleep(.zero)   // the older run stalls here
                return KioskAssetsSync(initiativeId: "old", initiativeName: "Old", generatedAt: "now", assets: [KioskAssetRow(id: "old1"), KioskAssetRow(id: "old2")])
            }
            return KioskAssetsSync(initiativeId: "new", initiativeName: "New", generatedAt: "now", assets: [KioskAssetRow(id: "new1")])
        }
        let s = sync()
        let older = Task { await s.runNow(initiativeId: "old", initiativeName: "Old") }
        await waitUntil { !first.value }
        await s.runNow(initiativeId: "new", initiativeName: "New")
        #expect(s.status.phase == .done); #expect(s.status.assets == 1)
        await gate.tick()
        await older.value
        #expect(s.status.phase == .done); #expect(s.status.assets == 1)
        #expect(try await store.assets().map(\.id) == ["new1"])
        #expect(try await store.meta()?.initiativeName == "New")
    }

    @Test func supersededFailureDoesNotOverwriteNewerRun() async throws {
        let gate = TickGate()
        let first = LockedFlag(true)
        api.people = {
            if first.value {
                first.value = false
                try await gate.sleep(.zero)
                throw ApiError(status: 0, code: "network")
            }
            return KioskPeopleSync(generatedAt: "now")
        }
        let s = sync()
        let older = Task { await s.runNow(initiativeId: "i1", initiativeName: "Move A") }
        await waitUntil { !first.value }
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        await gate.tick()
        await older.value
        #expect(s.status.phase == .done)
        #expect(s.status.error == nil)
    }

    @Test func hydrateReadsMetaAndClearEmptiesMoveTablesOnly() async throws {
        api.assets = assets([KioskAssetRow(id: "a1", assetId: "A-1", makeModel: "X")])
        await sync().runNow(initiativeId: "i1", initiativeName: "Move A")
        try await store.outboxUpsert([OutboxMachine.newRow(EnqueueInput(scannedValue: "A-1", scanType: "barcode", asset: nil, siteId: "s", initiativeId: "i", scanStatus: "x"), clientScanId: "c1", seq: 1, nowMs: 0)])
        let fresh = sync()
        #expect(fresh.status.phase == .idle)
        await fresh.hydrate()
        #expect(fresh.status.phase == .done); #expect(fresh.status.assets == 1)
        #expect(fresh.status.syncedAt == "2023-11-14T22:13:20Z")
        try await fresh.clearLocalData()
        #expect(fresh.status == SyncStatus())
        #expect(fresh.rosterVersion == 1)
        #expect(try await store.counts().assets == 0)
        #expect(try await store.meta() == nil)
        #expect(try await store.outboxAll().count == 1)
    }

    /// The label builder follows the sync off the main actor: the current status first, then
    /// every change, in order (no phase is skipped), on each follower's own stream.
    @Test(.timeLimit(.minutes(1)))
    func statusUpdatesStartWithTheCurrentStatusAndFollowEveryPhase() async throws {
        api.assets = assets([KioskAssetRow(id: "a1", assetId: "A-1", makeModel: "X")])
        let s = sync()
        let first = s.statusUpdates()
        let second = s.statusUpdates()
        await s.runNow(initiativeId: "i1", initiativeName: "Move A")
        try await s.clearLocalData()
        for stream in [first, second] {
            var phases: [SyncPhase] = []
            for await status in stream {
                if phases.last != status.phase { phases.append(status.phase) }
                if phases.count == 4 { break }
            }
            #expect(phases == [.idle, .running, .done, .idle])
        }
        // A follower that joins later starts from the status as it is now.
        var late = s.statusUpdates().makeAsyncIterator()
        #expect(await late.next() == SyncStatus())
    }

    /// A sync still waiting on the (old) server when the local data is cleared, as an environment
    /// switch's Reset app does, stores nothing when its answer lands.
    @Test func aSyncInFlightWhenTheDataIsClearedStoresNothing() async throws {
        let hold = HoldGate()
        api.assets = {
            await hold.wait()
            return KioskAssetsSync(initiativeId: "i1", initiativeName: "Move A", generatedAt: "now", assets: [KioskAssetRow(id: "a1", assetId: "A-1")])
        }
        let s = sync()
        let run = Task { await s.runNow(initiativeId: "i1", initiativeName: "Move A") }
        #expect(await waitUntil { api.calls.contains("syncAssets") })
        try await s.clearLocalData()
        await hold.open()
        await run.value

        #expect(try await store.assets().isEmpty)
        #expect(try await store.meta() == nil)
        #expect(s.status == SyncStatus())
        #expect(s.rosterVersion == 1)                                    // the clear's, no replace after it
    }

    @Test func hydrateWithoutMetaStaysIdle() async {
        let s = sync()
        await s.hydrate()
        #expect(s.status.phase == .idle)
    }

    @Test func formatSyncedAtShowsTheTimeAloneOnA24HourClock() {
        let utc = TimeZone(identifier: "UTC")!
        #expect(Sync.formatSyncedAt("2023-11-14T22:13:20Z", timeZone: utc) == "22:13")
        #expect(Sync.formatSyncedAt("2023-11-14T09:05:00.123Z", timeZone: utc) == "09:05")
        #expect(Sync.formatSyncedAt("2023-11-14T00:00:00Z", timeZone: utc) == "00:00")
        #expect(Sync.formatSyncedAt("2023-11-14T12:30:00Z", timeZone: utc) == "12:30")
        #expect(Sync.formatSyncedAt("not a date") == "not a date")
    }
}
