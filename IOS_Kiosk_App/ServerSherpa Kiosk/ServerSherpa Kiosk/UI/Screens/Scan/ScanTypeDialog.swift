import SwiftUI

extension EnvironmentValues {
    /// True while the shell's Scan type card is open: the Scanning page's scan box lets go of focus.
    @Entry var scanTypePickerOpen = false
}

/// The save-error line, exact copy.
func scanTypeSaveErrorText(_ code: String) -> String { "Couldn't change the scan type (\(code)). Try again." }

/// The Scan type card (Android `ScanTypeDialog`): Kiosk Setup's scan types, centered over a dimmed
/// screen. The shell draws it over its top bar, page and footer. A tap saves a type (server
/// first) and closes the card once the save lands.
struct ScanTypeDialog: View {
    let model: ScanTypePickerModel
    let onClose: () -> Void
    @Environment(\.kioskPalette) private var palette

    var body: some View {
        ZStack {
            Color.black.opacity(0.4)
                .ignoresSafeArea()
                .contentShape(Rectangle())
                .onTapGesture { if model.saving == nil { onClose() } }
                .accessibilityHidden(true)
            card.padding(24)
        }
        .onAppear { FirstResponder.resign() }
        .onChange(of: model.done) { _, done in if done { onClose() } }
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Scan type").font(KioskType.headline).foregroundStyle(palette.text)
            // Above the list, so a failed tap on a low row still shows why.
            KioskToast(text: model.saveError.map(scanTypeSaveErrorText), error: true)
            // A short list hugs its rows; a long one scrolls, and Cancel below it never scrolls away.
            ViewThatFits(in: .vertical) {
                list
                ScrollView { list }
            }
            HStack {
                Spacer(minLength: 0)
                SecondaryButton("Cancel", enabled: model.saving == nil) { onClose() }
            }
        }
        .padding(20)
        .frame(maxWidth: 420, alignment: .leading)
        .background(palette.paper, in: RoundedRectangle(cornerRadius: 16))
        .overlay(RoundedRectangle(cornerRadius: 16).stroke(palette.paperLine, lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isModal)
        .accessibilityAction(.escape) { if model.saving == nil { onClose() } }
    }

    private var list: some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.options == nil && !model.loadError {
                Text("Loading scan types…").font(KioskType.bodyMedium).foregroundStyle(palette.textMute)
            } else if model.loadError {
                KioskToast(text: "Couldn't load the scan types.", error: true)
                SecondaryButton("Retry") { model.load() }
            } else {
                ForEach(model.options ?? [], id: \.key) { row($0) }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func row(_ option: SetupOptionScanType) -> some View {
        Button { model.pick(option.key) } label: {
            HStack(spacing: 10) {
                Circle().fill(Color(cssHex: option.color)).frame(width: 14, height: 14)
                Text(model.saving == option.key ? "Saving…" : option.label).foregroundStyle(palette.text)
                Spacer(minLength: 8)
                if option.key == model.current { Text("✓").foregroundStyle(palette.accent) }
            }
            .font(KioskType.bodyLarge)
            .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(model.saving != nil)
        .accessibilityIdentifier("scan-type-row-\(option.key)")
    }
}
