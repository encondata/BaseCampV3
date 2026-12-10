import Foundation
import SwiftUI
import Testing
import UIKit
@testable import ServerSherpa_Kiosk

/// A count of the card's closes, read after the run loop turns.
@MainActor private final class CloseCounter {
    var n = 0
}

/// The Scan type card (Android `ScanTypeDialog`): its save-error line, a render in every state
/// (a smoke test; the layout is checked in the simulator), and closing once a save lands.
@MainActor
struct ScanTypeDialogTests {
    private let api = FakeKioskApi()
    private let prefs = KioskPrefs(defaults: freshDefaults())
    private let identity: Identity

    private static let setup = KioskSetupSelection(initiativeId: "i1", initiativeName: "Move A", siteId: "s1", siteName: "Dock 4", siteRole: "source",
                                                   scanStatus: "pre_stage", scanLabel: "Pre-stage", labelKind: "front")

    init() {
        identity = Identity(prefs: prefs, secrets: MemorySecretStore())
        prefs.setupSelection = Self.setup
        prefs.setupState = .complete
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

    /// The current type first, then eleven more: more than a phone on its side shows at once.
    private static let twelve = SetupOptions(scanTypes: [SetupOptionScanType(key: "pre_stage", label: "Pre-stage", color: "#abc")]
        + (1...11).map { SetupOptionScanType(key: "type_\($0)", label: "Type \($0)", color: "#0a0") })

    private static let both = SetupOptions(scanTypes: [SetupOptionScanType(key: "pre_stage", label: "Pre-stage", color: "#abc"),
                                                       SetupOptionScanType(key: "packed", label: "Packed", color: "#0a0")])

    /// The card in a key, visible window the size of an iPhone 16 on its side.
    private func host(_ model: ScanTypePickerModel, palette: KioskPalette, onClose: @escaping () -> Void) -> UIWindow {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 852, height: 393))
        let host = UIHostingController(rootView: ScanTypeDialog(model: model, onClose: onClose).environment(\.kioskPalette, palette))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        return window
    }

    private func layout(_ window: UIWindow) {
        window.rootViewController?.view.setNeedsLayout()
        window.rootViewController?.view.layoutIfNeeded()
    }

    @Test func theSaveErrorLineIsExact() {
        #expect(scanTypeSaveErrorText("bad_site") == "Couldn't change the scan type (bad_site). Try again.")
    }

    @Test func theCardRendersInEveryState() async {
        for palette in [KioskPalette.dark, .light] {
            // Each pass starts on Pre-stage (the last pass's save wrote another type).
            prefs.setupSelection = Self.setup
            let closes = CloseCounter()
            let model = makeModel()

            // Loading: the list's answer held (a failure, once let go).
            let (loadGate, releaseLoad) = hold()
            api.setupOptionsResult = { throw ApiError(status: 0, code: "network") }
            api.setupOptionsGate = loadGate
            model.open()
            let window = host(model, palette: palette) { closes.n += 1 }
            #expect(model.options == nil)
            #expect(!model.loadError)
            layout(window)

            // A load error.
            releaseLoad()
            await waitUntil { model.loadError }
            #expect(model.loadError)
            layout(window)

            // Twelve types: more than fit, so the list scrolls.
            api.setupOptionsGate = nil
            let twelve = Self.twelve
            api.setupOptionsResult = { twelve }
            model.load()
            await waitUntil { model.options?.count == 12 }
            #expect(model.options?.count == 12)
            layout(window)

            // A failed save: the red line above the list.
            api.submitSetupResult = { _ in throw ApiError(status: 410, code: "bad_site") }
            model.pick("type_3")
            await waitUntil { model.saveError == "bad_site" }
            #expect(model.saveError == "bad_site")
            layout(window)

            // Saving, held: the row reads "Saving…".
            acceptSetup()
            let (saveGate, releaseSave) = hold()
            api.submitSetupGate = saveGate
            let sent = api.submitSetupBodies.count
            model.pick("type_5")
            await waitUntil { api.submitSetupBodies.count == sent + 1 }
            #expect(model.saving == "type_5")
            layout(window)

            #expect(closes.n == 0)
            // Let the save land only once the card is gone, so it can't close the card.
            window.isHidden = true
            window.rootViewController = nil
            releaseSave()
            await waitUntil { model.done }
            api.submitSetupGate = nil
        }
    }

    @Test func theCardClosesWhenASaveLands() async {
        let both = Self.both
        api.setupOptionsResult = { both }
        acceptSetup()
        let closes = CloseCounter()
        let model = makeModel()
        model.open()
        let window = host(model, palette: .light) { closes.n += 1 }
        await waitUntil { model.options != nil }
        model.pick("packed")
        await waitUntil { closes.n == 1 }
        #expect(closes.n == 1)
        #expect(prefs.setupSelection?.scanStatus == "packed")
        window.isHidden = true
    }
}
