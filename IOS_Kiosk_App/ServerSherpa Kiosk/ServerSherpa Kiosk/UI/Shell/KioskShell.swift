import SwiftUI
import UIKit

// MARK: - What the shell shows (pure, tested)

enum FooterStatus: Equatable { case good, bad }

/// A footer entry. `value` renders as a labeled pair; `status` renders the
/// label alone in green or red, with `detail` behind a long press.
struct FooterItem: Equatable {
    let label: String
    var value: String? = nil
    var status: FooterStatus? = nil
    var detail: String? = nil
    var accent = false
    /// The Scanning page's Scan item: a button that opens the Scan type card.
    var opensScanTypes = false
}

/// kiosk/src/layout/KioskShell.tsx's footer: Mode · Version · Move · Site · Scan · Data Sync · Dev mode.
@MainActor func footerItems(selection: KioskSetupSelection?, sync: SyncStatus, devMode: Bool, version: String,
                 kioskMove: KioskMove? = nil, scanPicker: Bool = false) -> [FooterItem] {
    var items = [FooterItem(label: "Mode", value: "iOS"), FooterItem(label: "Version", value: version)]
    if let move = selection?.initiativeName ?? kioskMove?.name { items.append(FooterItem(label: "Move", value: move)) }
    if let selection {
        items.append(FooterItem(label: "Site", value: selection.siteName))
        // a Time Clock station has no scan type ("No move" / "No site" are its names)
        if !selection.scanLabel.isEmpty {
            items.append(FooterItem(label: "Scan", value: scanPicker ? selection.scanLabel + " ▾" : selection.scanLabel,
                                    opensScanTypes: scanPicker))
        }
    }
    items.append(FooterItem(label: "Data Sync", status: sync.phase == .done ? .good : .bad, detail: syncDetail(sync)))
    if devMode { items.append(FooterItem(label: "Dev mode", value: "On", accent: true)) }
    return items
}

/// The Scan type card is offered only while the Scanning page is on top.
func scanTypePickerAvailable(path: [Route]) -> Bool { path.last == .scan }

@MainActor private func syncDetail(_ sync: SyncStatus) -> String {
    if sync.phase == .running { return "Downloading move data…" }
    if sync.phase == .error { return "Last sync failed (\(sync.error ?? "unknown")) — re-sync from Kiosk Setup" }
    guard let assets = sync.assets else { return "No move data on this kiosk — sync it from Kiosk Setup" }
    var parts = ["\(assets) assets", "\(sync.people ?? 0) people", "\(sync.containers ?? 0) containers"]
    if let trucks = sync.trucks { parts.append("\(trucks) trucks") }
    let synced = sync.syncedAt.map { " · synced \(Sync.formatSyncedAt($0))" } ?? ""
    return parts.joined(separator: " · ") + synced
}

/// Who is on the kiosk: a move session names the move.
func personLabel(_ session: SessionData) -> String {
    session.kioskMove.map { "Kiosk · \($0.name)" } ?? session.person.displayName
}

/// The time clock owns the whole screen (its own header and footer), so the
/// shell's top bar and footer step aside while it is on top.
func shellHidesChrome(path: [Route]) -> Bool { path.last == .timeclock }

/// The top bar's section title for the screen on top (the Rolodex's worker page reads "Rolodex").
func shellTitle(_ route: Route?) -> String? { route.map { feature($0.featureId).title } }

/// The shell's "‹ Home" control shows only on a pushed screen.
func showsBackButton(pathCount: Int) -> Bool { pathCount > 0 }

func modeChipText(isPad: Bool) -> String { isPad ? "KIOSK · IPAD" : "KIOSK · IPHONE" }

func signOutMessage(waiting: Int) -> String {
    var text = "Whoever uses this kiosk next has to sign in again."
    if waiting == 1 {
        text += " One scan here hasn't reached the portal yet; it waits on this kiosk until someone signs in."
    } else if waiting > 1 {
        text += " \(waiting) scans here haven't reached the portal yet; they wait on this kiosk until someone signs in."
    }
    return text
}

private func registrationTone(_ state: RegistrationState) -> ChipTone {
    switch state {
    case .ok: .green
    case .soon: .amber
    case .expired: .red
    case .none: .slate
    }
}

/// "Session ends Dec 10, 2026 at 20:11": the date as `locale` writes it, the time on a 24-hour clock.
func sessionEndsText(_ iso: String, timeZone: TimeZone = .current, locale: Locale = .current) -> String? {
    let plain = ISO8601DateFormatter()
    let frac = ISO8601DateFormatter()
    frac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    guard let date = plain.date(from: iso) ?? frac.date(from: iso) else { return nil }
    let day = date.formatted(Date.FormatStyle(date: .abbreviated, time: .omitted, locale: locale, timeZone: timeZone))
    return "Session ends \(day) at \(KioskClock.time(date, timeZone: timeZone))"
}

// MARK: - The shell

/// kiosk/src/layout/KioskShell.tsx: ink top bar, the page, one-line mono footer.
struct KioskShell<Content: View>: View {
    @Binding var path: [Route]
    @ViewBuilder let content: () -> Content

    @Environment(KioskAuth.self) private var auth
    @Environment(Identity.self) private var identity
    @Environment(Heartbeat.self) private var heartbeat
    @Environment(KioskPrefs.self) private var prefs
    @Environment(KioskConfig.self) private var config
    @Environment(Sync.self) private var sync
    @Environment(Outbox.self) private var outbox
    @Environment(\.kioskPalette) private var palette
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.verticalSizeClass) private var verticalSizeClass
    @Environment(\.container) private var container
    @State private var confirmSignOut = false
    /// The Scan type card's model; non-nil while the card is open (a new one each opening).
    @State private var scanTypePicker: ScanTypePickerModel?

    private var session: SessionData? {
        if case .authed(let s) = auth.state { return s }
        return nil
    }

    var body: some View {
        let chrome = !shellHidesChrome(path: path)
        VStack(spacing: 0) {
            if chrome { topBar }
            content()
                .environment(\.scanTypePickerOpen, scanTypePicker != nil)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .overlay(alignment: .bottom) { ToastHost().padding(.bottom, 12) }
            if chrome { footer }
        }
        // Over the top bar and the footer too, so "‹ Home" can't be tapped while it is open.
        .overlay {
            if let model = scanTypePicker {
                ScanTypeDialog(model: model) { scanTypePicker = nil }
            }
        }
        // The card follows the page: once the Scanning page is no longer on top it closes (a save
        // already sent finishes on its own).
        .onChange(of: path) { _, path in
            if !scanTypePickerAvailable(path: path) { scanTypePicker = nil }
        }
        .background(palette.paper2)
        .statusBarHidden(true)
        .alert("Sign out of this kiosk?", isPresented: $confirmSignOut) {
            Button("Sign out", role: .destructive) { Task { await auth.logout() } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(signOutMessage(waiting: outbox.snapshot.counts.queued + outbox.snapshot.counts.failed))
        }
    }

    // MARK: top bar

    private var topBar: some View {
        Group {
            if sizeClass == .compact && verticalSizeClass == .compact {
                // A phone on its side has the width for one row, as on an iPad, and none of the
                // height to spare once the on-screen keyboard is up: one row when it fits.
                ViewThatFits(in: .horizontal) {
                    regularRow(showChip: true, showTitle: true)
                    regularRow(showChip: false, showTitle: true)
                    regularRow(showChip: false, showTitle: false)
                    // Off Prod the environment badge takes the room: the wordmark gives way
                    // (the logo stays) before the bar becomes two rows.
                    regularRow(showChip: false, showTitle: false, showWordmark: false)
                    compactRows
                }
            } else if sizeClass == .compact {
                compactRows
            } else {
                // Drops the mode chip, then the screen title, before anything else gives way;
                // the last fallback lets the person's name truncate.
                ViewThatFits(in: .horizontal) {
                    regularRow(showChip: true, showTitle: true)
                    regularRow(showChip: false, showTitle: true)
                    regularRow(showChip: false, showTitle: false)
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.ink.ignoresSafeArea(edges: .top))
    }

    /// A phone's two rows: the brand and "‹ Home", then the kiosk's name and the person.
    private var compactRows: some View {
        VStack(alignment: .leading, spacing: 8) {
            // A phone is too narrow for the chip and a long screen title beside "‹ Home"
            // (Asset Lookup pushed the bar off both edges): they give way, chip first.
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) { brand(showChip: true, showTitle: true); backButton }
                HStack(spacing: 10) { brand(showChip: false, showTitle: true); backButton }
                HStack(spacing: 10) { brand(showChip: false, showTitle: false); backButton }
            }
            HStack(spacing: 10) { kioskName; Spacer(minLength: 0); userItems }
        }
    }

    private func regularRow(showChip: Bool, showTitle: Bool, showWordmark: Bool = true) -> some View {
        HStack(spacing: 12) {
            brand(showChip: showChip, showTitle: showTitle, showWordmark: showWordmark)
            backButton
            Spacer(minLength: 8)
            kioskName
            userItems
        }
    }

    private func brand(showChip: Bool, showTitle: Bool, showWordmark: Bool = true) -> some View {
        HStack(spacing: 8) {
            Image("Logo").resizable().scaledToFit().frame(width: 26, height: 26).accessibilityHidden(true)
            if showWordmark {
                (Text("Server").foregroundStyle(palette.snow) + Text("Sherpa").foregroundStyle(palette.accent))
                    .font(KioskType.sans(17, .semibold))
                    .lineLimit(1)
                    .fixedSize()
            }
            // Not on Prod: which environment this kiosk is on.
            EnvironmentBadge()
            if showChip { Text(modeChipText(isPad: UIDevice.current.userInterfaceIdiom == .pad))
                .font(KioskType.mono(10)).tracking(1)
                .foregroundStyle(palette.snow.opacity(0.7))
                .padding(.horizontal, 7).padding(.vertical, 2)
                .overlay(Capsule().stroke(palette.inkLine, lineWidth: 1))
                .lineLimit(1)
                .fixedSize() }
            if showTitle, let title = shellTitle(path.last) {
                Text(title)
                    .font(KioskType.sans(15, .medium))
                    .foregroundStyle(palette.snow)
                    .lineLimit(1)
                    .fixedSize()
            }
        }
    }

    @ViewBuilder private var backButton: some View {
        if showsBackButton(pathCount: path.count) {
            Button { path.removeAll() } label: {
                HStack(spacing: 4) {
                    Image(systemName: "chevron.left").font(.system(size: 14, weight: .semibold))
                    Text("Home").font(KioskType.sans(15, .medium))
                }
                .foregroundStyle(palette.snow)
                .padding(.horizontal, 6)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Home")
        }
    }

    private var kioskName: some View {
        Button {
            if case .settings = path.last { return }
            path.append(.settings(.thisKiosk))
        } label: {
            Text(identity.current.name)
                .font(KioskType.mono(13))
                .foregroundStyle(palette.snow)
                .lineLimit(1)
                .frame(minHeight: 44)
        }
        .buttonStyle(.plain)
        .accessibilityHint("This kiosk")
    }

    @ViewBuilder private var userItems: some View {
        if let session {
            HStack(spacing: 10) {
                if let registration = heartbeat.registration {
                    KioskChip(text: registration.label, tone: registrationTone(registration)).fixedSize()
                }
                Text(personLabel(session))
                    .font(KioskType.bodySmall)
                    .foregroundStyle(Tokens.darkTextMute)
                    .lineLimit(1)
                    .contextMenu {
                        if let ends = sessionEndsText(session.sessionExpiresAt) { Text(ends) }
                    }
                SecondaryButton("Sign out", borderColor: palette.inkLine, foreground: palette.snow) { confirmSignOut = true }
                    .fixedSize()
            }
        }
    }

    // MARK: footer

    private var footer: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            // The handler is always passed, so a Scan item ending in " ▾" is never inert.
            ShellFooterLine(items: footerItems(selection: prefs.setupSelection, sync: sync.status, devMode: prefs.devMode,
                                               version: config.kioskVersion, kioskMove: session?.kioskMove,
                                               scanPicker: scanTypePickerAvailable(path: path)),
                            onScanTypes: { openScanTypes() })
        }
        .background(palette.paper.ignoresSafeArea(edges: .bottom))
        .overlay(alignment: .top) { Rectangle().fill(palette.paperLine).frame(height: 1) }
    }

    /// The footer's Scan item: a new model each opening, which reads the saved type and loads the list.
    private func openScanTypes() {
        let model = ScanTypePickerModel(api: container.api, prefs: prefs, identity: identity)
        model.open()
        scanTypePicker = model
    }
}

/// The footer's one mono line.
struct ShellFooterLine: View {
    let items: [FooterItem]
    /// Tapping an item with opensScanTypes. nil draws every item as text.
    var onScanTypes: (() -> Void)? = nil
    @Environment(\.kioskPalette) private var palette

    var body: some View {
        HStack(spacing: 8) {
            ForEach(Array(items.enumerated()), id: \.offset) { index, item in
                if index > 0 { Text("·").foregroundStyle(palette.textMute).accessibilityHidden(true) }
                footItem(item)
            }
        }
        .font(KioskType.mono(11))
        .padding(.horizontal, 14).padding(.vertical, 6)
    }

    @ViewBuilder private func footItem(_ item: FooterItem) -> some View {
        if let status = item.status {
            Text(item.label.uppercased())
                .foregroundStyle(status == .good ? ChipTone.green.text : ChipTone.red.text)
                .contextMenu { if let detail = item.detail { Text(detail) } }
                .accessibilityValue(item.detail ?? "")
        } else if item.opensScanTypes, let onScanTypes {
            Button(action: onScanTypes) { valuePair(item) }
                .buttonStyle(.plain)
                .contentShape(Rectangle().inset(by: -10))
                .accessibilityIdentifier("foot-scan")
        } else {
            valuePair(item)
        }
    }

    private func valuePair(_ item: FooterItem) -> some View {
        HStack(spacing: 4) {
            Text(item.label.uppercased()).foregroundStyle(palette.textMute)
            Text(item.value ?? "").foregroundStyle(item.accent ? palette.accent : palette.text)
        }
    }
}
