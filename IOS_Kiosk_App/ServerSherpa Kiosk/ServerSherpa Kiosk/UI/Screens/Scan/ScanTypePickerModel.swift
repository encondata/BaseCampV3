import Foundation
import Observation

/// Changes the scan type of the setup Kiosk Setup saved: the server first (through Kiosk
/// Setup's own save, same move and site), then the device. It never touches the setup state
/// and never syncs, since the move and site are unchanged. Android `ScanTypePickerViewModel`.
@MainActor @Observable
final class ScanTypePickerModel {
    /// nil while loading.
    private(set) var options: [SetupOptionScanType]?
    private(set) var loadError = false
    /// The saved setup's scan type, read by open().
    private(set) var current: String?
    /// The key being saved.
    private(set) var saving: String?
    /// The last failed save's API error code ("unknown_error" for a non-ApiError).
    private(set) var saveError: String?
    /// The card closes: a save landed, or the current type was picked.
    private(set) var done = false

    @ObservationIgnored private let api: KioskApi
    @ObservationIgnored private let prefs: KioskPrefs
    @ObservationIgnored private let identity: Identity
    /// Each load bumps it; a load whose number is no longer the latest never lands.
    @ObservationIgnored private var generation = 0

    init(api: KioskApi, prefs: KioskPrefs, identity: Identity) {
        self.api = api
        self.prefs = prefs
        self.identity = identity
    }

    /// Resets every field, reads the current type from the saved setup, then loads the list.
    func open() {
        options = nil
        loadError = false
        saving = nil
        saveError = nil
        done = false
        current = prefs.setupSelection?.scanStatus
        load()
    }

    /// A newer load supersedes an older one, so a late answer never lands over the newer list.
    func load() {
        generation += 1
        let mine = generation
        options = nil
        loadError = false
        Task { @MainActor [weak self, api] in
            do {
                let answer = try await api.setupOptions().scanTypes
                guard let self, self.generation == mine else { return }
                self.options = answer
            } catch {
                guard let self, self.generation == mine else { return }
                self.loadError = true
            }
        }
    }

    /// Ignored while saving. The current type just closes the card; any other is saved on the
    /// server first, then on the device.
    func pick(_ key: String) {
        guard saving == nil else { return }
        if key == current { done = true; return }
        guard let sel = prefs.setupSelection, !sel.initiativeId.isEmpty, !sel.siteId.isEmpty else { return }
        saving = key
        saveError = nil
        let body = KioskSetupIn(serial: identity.current.serial, initiativeId: sel.initiativeId, siteId: sel.siteId, scanStatus: key)
        // The task outlives the card (it holds no strong reference to the model): once the server
        // has the new type the device must follow, or the two would disagree.
        Task { @MainActor [weak self, api, prefs] in
            do {
                let r = try await api.submitSetup(body)
                // One read and write: a setup cleared meanwhile stays cleared.
                if var now = prefs.setupSelection {
                    now.initiativeId = r.initiativeId ?? now.initiativeId
                    now.initiativeName = r.initiativeName ?? now.initiativeName
                    now.siteId = r.siteId ?? now.siteId
                    now.siteName = r.siteName ?? now.siteName
                    now.siteRole = r.siteRole ?? now.siteRole
                    now.scanStatus = r.scanStatus ?? now.scanStatus
                    now.scanLabel = r.scanStatusLabel ?? now.scanLabel
                    prefs.setupSelection = now
                }
                self?.saving = nil
                self?.done = true
            } catch {
                self?.saving = nil
                self?.saveError = (error as? ApiError)?.code ?? "unknown_error"
            }
        }
    }
}
