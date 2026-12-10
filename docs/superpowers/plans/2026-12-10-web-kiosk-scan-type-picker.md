# Web Kiosk Scan Type Picker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the web kiosk's Scanning page, the footer's `SCAN <type> ▾` opens a "Scan type"
dialog that saves a new scan type to the server first (`POST /kiosk/setup`), then to the kiosk's
saved setup, with no re-download.

**Architecture:**
- **The logic.** `lib/scanTypePicker.ts` holds the web scan-type list rule, shared with Kiosk
  Setup, and the save (server first, then `writeKioskSetup`).
- **The dialog.** `components/ScanTypeDialog.tsx` is the kiosk modal with its states. It also
  exports a React context that says whether the picker is open.
- **The shell.** `layout/KioskShell.tsx` turns the footer's Scan item into a button on `/scan` in
  web mode, owns the dialog, and provides that context.
- **The page.** `pages/Scan.tsx` reads the context and takes focus back into the scan box when the
  dialog closes.

**Tech Stack:** React 18 + TypeScript 5.6, Vite 5, vitest 3 + @testing-library/react +
user-event, jsdom. Styles: kiosk `src/styles/kiosk.css`, plus the shared
`portal/src/styles/chrome.css` (the kiosk loads it).

**Spec:** `docs/superpowers/specs/2026-12-10-web-kiosk-scan-type-picker-design.md`. Android
reference: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/scan/ScanTypeDialog.kt`
and `ScanTypePickerViewModel.kt`.

## Global Constraints

- **Web kiosk only.**
  - The picker exists only when `isLaptop()` (`lib/platform.ts`) is false. A laptop's footer is
    unchanged.
  - A Label Station (laptop only) therefore never gets it.
- **Scanning page only.** The Scan item is a button only when `location.pathname === '/scan'`.
- **Exact copy.** It uses straight apostrophes, as in the existing kiosk code, and the ellipsis
  character `…`. Add no other text: no eyebrow, no description, no ✕ close button.
  - Dialog title (and its `aria-label`): `Scan type`
  - Buttons: `Cancel`, `Retry`
  - `Loading scan types…`
  - `Couldn't load the scan types.`
  - `Couldn't change the scan type ({code}). Try again.`
  - `Saving…`
  - The footer value: `<scanLabel> ▾`. That is a space, then U+25BE.
- **American English** spelling in copy, comments and commit messages (color, behavior).
- **Light and dark.** Every screen follows the theme. Use only theme tokens (`var(--surface)`,
  `var(--surface-2)`, `var(--text-dark)`, `var(--text-mute)`, `var(--accent)`,
  `var(--paper-line)`, `var(--c-red)`). The only literal color allowed is the scan type's own dot
  color, from the server.
- **Modals have rounded corners.** Use `.modal-card` with `.modal-head` as its first child and
  `.modal-foot` as its last, as `components/ClearSetupModal.tsx` does. The rounding rule in
  `chrome.css` depends on that structure.
- **Buttons never sit behind a scroll.** Only the list scrolls. Cancel sits in `.modal-foot`,
  outside it.
- **Scrollbars are themed.**
  - A scroll box with `border-radius` must join every `:is(...)` list of rounded scroll boxes in
    `portal/src/styles/chrome.css`. There are 5 of those lists.
  - The guardrail that checks this is `portal/src/styles/roundedScrollbars.test.ts`.
- **Commands.** Kiosk tests run from `kiosk/`: `npx vitest run <path>`.
  - Run everything in the foreground. Never background a test run.
  - `kiosk/node_modules` is a symlink to the main checkout's copy. Never run `npm install`.
- **Commits.** Every commit message ends with a blank line and then
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A barcode scanner (keyboard wedge) types and presses Enter while the dialog is open.**
   - Expected: no type is picked, the dialog stays open and no POST goes out, because the dialog's
     card has focus rather than a row.
   - Test: Task 2.
2. **Two quick taps on two different rows.**
   - Expected: only one `POST /kiosk/setup`, because every row is disabled from the first tap.
   - Test: Task 2.
3. **The dialog unmounts while a save is in flight.** KioskShell remounts as routes change.
   - Expected: the save still writes the saved setup, and nothing throws.
   - Tests: Task 1 (the save is not tied to the component) and Task 2 (unmount mid-save).
4. **The saved setup is cleared while a save is in flight** (Clear Setup from the portal).
   - Expected: it stays cleared.
   - Test: Task 1.
5. **The current scan type isn't in the web list** (the portal set an RFID type).
   - Expected: no row has a ✓, and picking a row saves normally.
   - Test: Task 2.

---

### Task 1: Scan type list rule and the server-first save

**Files:**
- Create: `kiosk/src/lib/scanTypePicker.ts`
- Create: `kiosk/src/lib/scanTypePicker.test.ts`
- Modify: `kiosk/src/pages/KioskSetup.tsx`. Lines ~111-113 hold `WEB_HIDDEN_SCAN_STATUS`; lines
  ~200-208 hold `hasRfid` and the `scanTypes` filter.

**Interfaces:**
- Consumes:
  - From `lib/api`: `getSetupOptions`, `submitKioskSetup(body)`, `ApiError(status, code)`,
    `SetupOptionScanType`.
  - From `lib/kioskSetup`: `readKioskSetup()`, `writeKioskSetup(sel): boolean`,
    `KioskSetupSelection`.
  - From `lib/identity`: `getIdentity().serial`.
- Produces:
  - `hasRfid(t: { label: string }): boolean`: true when the label contains "rfid", any case.
  - `webScanTypes(types: SetupOptionScanType[]): SetupOptionScanType[]`: drops `hasRfid` types and
    the key `'active'`, and keeps the server's order.
  - `saveScanType(key: string): Promise<KioskSetupSelection | null>`:
    - It POSTs, then writes. It resolves to the written selection, or `null` when the saved setup
      was cleared in the meantime.
    - It rejects with an `ApiError` on failure, and the saved setup is then unchanged.

- [ ] **Step 1: Write the failing tests** in `scanTypePicker.test.ts` (`// @vitest-environment jsdom`).
  - **Mocks.** `vi.mock('./api', …)` keeps `ApiError` real and mocks `submitKioskSetup`. Seed the
    saved setup with `writeKioskSetup(SETUP)`, where `SETUP` is:
    - `initiativeId: 'init-1'`, `initiativeName: 'Acme DC Move'`
    - `siteId: 'site-1'`, `siteName: 'Cage 12'`, `siteRole: 'source'`
    - `scanStatus: 'packed'`, `scanLabel: 'Packed'`

    Clear `localStorage` in `afterEach`.
  - **The list rule.**
    - `webScanTypes drops Active and every type with RFID in its label, keeping order`:
      - Input: `active`/Active, `packed`/Packed, `rfid_1`/`RFID 1 - Cage Exit`, `staged`/Staged,
        `x`/`Rfid lower`.
      - Expected keys: `['packed', 'staged']`.
  - **The request.**
    - `saveScanType posts the saved move and site with the new key`:
      `submitKioskSetup` is called once with
      `{ serial: getIdentity().serial, initiative_id: 'init-1', site_id: 'site-1', scan_status: 'staged' }`.
  - **Success.**
    - `on success it writes the answer's move, site, role and scan type, keeping the rest`:
      - The mock resolves to `scan_status: 'staged'`, `scan_status_label: 'Staged'`,
        `site_name: 'Cage 12A'`, and everything else unchanged.
      - `readKioskSetup()` then equals `{ ...SETUP, siteName: 'Cage 12A', scanStatus: 'staged', scanLabel: 'Staged' }`,
        and the promise resolves to that same object.
    - `a missing label falls back to the key`: with `scan_status_label: null`, the stored
      `scanLabel` is `'staged'`.
  - **Failure.**
    - `on failure the old type stays and the ApiError rejects`:
      - The mock rejects with `new ApiError(422, 'bad_initiative')`.
      - Expected: `await expect(saveScanType('staged')).rejects.toMatchObject({ code: 'bad_initiative' })`,
        and `readKioskSetup()?.scanStatus === 'packed'`.
  - **The setup changes while saving.**
    - `a setup cleared while saving stays cleared`: the mock calls `clearKioskSetup()` before
      resolving. Expected: it resolves `null`, and `readKioskSetup()` is `null`.
    - `a refused write rejects storage_error`: spy `Storage.prototype.setItem` to throw after the
      seed. Expected: `rejects.toMatchObject({ code: 'storage_error' })`.
    - `with no saved setup it rejects no_setup and posts nothing`: clear first. Expected: it
      rejects with `{ code: 'no_setup' }`, and `submitKioskSetup` is never called.

- [ ] **Step 2: Run the tests to see them fail.**
  - Run: `npx vitest run src/lib/scanTypePicker.test.ts`
  - Expected: FAIL, because the module isn't found.

- [ ] **Step 3: Implement `lib/scanTypePicker.ts`.**
  - **`saveScanType(key)`:**
    - It reads the setup at call time. With no setup, or an empty `initiativeId` or `siteId`, it
      throws `new ApiError(0, 'no_setup')`.
    - After the answer it re-reads the setup. If it is `null`, it returns `null`.
    - Otherwise it writes `{ ...now }` overlaid with the answer:
      - `initiativeId`/`initiativeName`, `siteId`/`siteName` and `siteRole`, each falling back to
        `now`'s value when the answer has null.
      - `scanStatus = r.scan_status ?? key`
      - `scanLabel = r.scan_status_label || r.scan_status || key`
    - A `false` from `writeKioskSetup` throws `new ApiError(0, 'storage_error')`.
  - **Module doc comment:** "server first, like Kiosk Setup; never syncs (same move and site)".

- [ ] **Step 4: Point Kiosk Setup at the shared rule.**
  - In `pages/KioskSetup.tsx`, import `hasRfid` and `webScanTypes`. Delete the local
    `WEB_HIDDEN_SCAN_STATUS` and `hasRfid`, along with their comment lines.
  - The web branch of `scanTypes` becomes `webScanTypes(options.scan_types)`. Reader stations keep
    `options.scan_types.filter(hasRfid)`. Nothing else changes.

- [ ] **Step 5: Run the new tests and Kiosk Setup's.**
  - Run: `npx vitest run src/lib/scanTypePicker.test.ts src/pages/KioskSetup.test.tsx src/pages/KioskSetup.rfid.test.tsx src/pages/KioskSetup.dock.test.tsx src/pages/KioskSetup.timeclock.test.tsx`
  - Expected: all PASS.

- [ ] **Step 6: Commit.**
  - `git add kiosk/src/lib/scanTypePicker.ts kiosk/src/lib/scanTypePicker.test.ts kiosk/src/pages/KioskSetup.tsx`
  - `git commit -m "feat(kiosk): scan type picker's list rule and server-first save"`, with the
    Co-Authored-By line.

---

### Task 2: The Scan type dialog

**Files:**
- Create: `kiosk/src/components/ScanTypeDialog.tsx`
- Create: `kiosk/src/components/ScanTypeDialog.test.tsx`
- Modify: `kiosk/src/styles/kiosk.css`. Add a `/* ── scan type picker ── */` block after the
  footer block (~line 360).
- Modify: `portal/src/styles/chrome.css`. Add `.stp-list` to each of the 5 rounded-scroll
  `:is(...)` lists.

**Interfaces:**
- Consumes:
  - From Task 1: `webScanTypes` and `saveScanType`.
  - From `lib/api`: `getSetupOptions(): Promise<SetupOptions>` and `ApiError`.
  - From `lib/kioskSetup`: `useKioskSetup()` (the live current type, for the ✓).
- Produces:
  - `export default function ScanTypeDialog({ onClose }: { onClose: () => void })`
  - `export const ScanTypePickerOpenContext: React.Context<boolean>`, created with
    `createContext(false)`. Task 3 provides it, and Task 4 reads it.

**Markup.** Class names are pinned for the CSS and the tests.
- `div.modal-scrim` > `div.modal-card.reports-modal-card.rgm-card.stp-card`. The card has
  `role="dialog"`, `aria-modal="true"`, `aria-label="Scan type"` and `tabIndex={-1}`, and is
  focused on mount.
  - `div.modal-head` holds `h3` "Scan type".
  - `div.modal-body.stp-body` holds, in order:
    - the save error, when there is one: `p.form-error[role=alert]`;
    - then exactly one of:
      - while loading: `p.page-hint` "Loading scan types…";
      - after a load failure: `p.form-error[role=alert]` "Couldn't load the scan types." plus
        `button.mini-btn` "Retry";
      - otherwise `div.stp-list` of rows.
  - `div.modal-foot` holds `button.mini-btn` "Cancel".
- Each row is `button.stp-row[type=button]` with `aria-current="true"` on the current type. Inside:
  - `span.stp-dot` (inline `background: color`);
  - `span.stp-label` (the label, or "Saving…" on the row being saved);
  - on the current type only, `span.stp-check` "✓".

**CSS** (`kiosk.css`):
- **The card.** `.stp-card`: `width: min(420px, 96vw)`, `display: flex`,
  `flex-direction: column`, `overflow: hidden`, `max-height: 88vh`.
- **The body.** `.stp-body`: `display: flex`, `flex-direction: column`, `gap: 10px`,
  `min-height: 0`, `flex: 1 1 auto`.
- **The list.** `.stp-list`: `overflow-y: auto`, `min-height: 0`, `border-radius: 12px`, and
  `margin: 0 -8px` so the row hover lines up with the head text.
- **A row.** `.stp-row`:
  - Layout: `display: flex`, `align-items: center`, `gap: 10px`, `width: 100%`,
    `min-height: 48px`, `padding: 0 8px`.
  - Reset: `border: 0`, `border-radius: 10px`, `background: transparent`,
    `color: var(--text-dark)`, `font: inherit`, `text-align: left`, `cursor: pointer`.
  - Hover and focus-visible: `background: var(--surface-2)`.
  - Disabled: `opacity: .55` and `cursor: default`.
- **The dot.** `.stp-dot`: 14px circle, `flex: none`.
- **The label.** `.stp-label`: `flex: 1`.
- **The ✓.** `.stp-check`: `color: var(--accent)`, `font-weight: 600`.

**Behavior.** Each of these is pinned by a test below.
- **Loading.** It loads on mount, and Retry loads again. A load superseded by a newer one never
  lands.
- **Saving.** Clicking the current type calls `onClose()` with no POST. Clicking another sets
  `saving = key` and calls `saveScanType(key)`:
  - On success it calls `onClose()`.
  - On an `ApiError` it shows `Couldn't change the scan type (${code}). Try again.`. Any other
    error shows as `unknown_error`.
  - While saving, every row and Cancel are `disabled`, and both Escape and a mousedown on the
    scrim itself are ignored.
- **Escape** (a `keydown` listener on `document`) and a scrim mousedown call `onClose()` when
  nothing is saving.
- **After unmount**, no state is set: guard with an `alive` ref. The save promise is left to
  finish on its own.

- [ ] **Step 1: Write the failing tests** in `ScanTypeDialog.test.tsx` (`// @vitest-environment jsdom`).
  - **Mocks and seed.** Mock `../lib/api` (keeping `ApiError` real) with `getSetupOptions` and
    `submitKioskSetup`.
    - `getSetupOptions` resolves to `scan_types` for `packed`/Packed/#2f9e44,
      `staged`/Staged/#1971c2, `active`/Active/#868e96 and `rfid_1`/RFID 1 - Cage Exit/#e8590c.
    - Seed the setup from Task 1 (current type `packed`).
  - **Loading and the list.**
    - `shows Loading scan types… then the web list with a check on the current type`:
      - The rows are Packed and Staged only.
      - The Packed row has `aria-current="true"` and contains ✓.
      - The Staged row has no ✓.
    - `a failed load shows the error and Retry loads again`: first call rejects, second resolves.
      Click Retry, and the Staged row appears.
  - **Picking.**
    - `tapping the current type closes with no save`: `onClose` called once, `submitKioskSetup`
      never called.
    - `picking another type saves it, shows Saving…, disables everything, then closes`:
      - `submitKioskSetup` returns a deferred promise.
      - After clicking Staged, its row reads "Saving…", every `.stp-row` and Cancel are disabled,
        and Escape and a scrim mousedown don't call `onClose`.
      - Resolve it with `scan_status: 'staged'` and `scan_status_label: 'Staged'`. Then
        `onClose` is called once and `readKioskSetup()?.scanStatus === 'staged'`.
    - `a failed save keeps the old type and shows the code`:
      - The mock rejects with `new ApiError(0, 'network')`.
      - Expected: the alert reads "Couldn't change the scan type (network). Try again.", rows and
        Cancel are enabled again, `onClose` isn't called, and the stored scan type is still
        `packed`.
  - **Closing.**
    - `Cancel, Escape and a scrim mousedown each close it`: three renders, one `onClose` each.
  - **Review Focus cases.**
    - `a scanner's keystrokes and Enter neither pick nor close` (Review Focus 1):
      - After the list shows, `document.activeElement` is the `[role=dialog]` card.
      - `await user.keyboard('SN-4242{Enter}')`, then expect no `submitKioskSetup` call, no
        `onClose`, and the dialog still present.
    - `two quick taps send one save` (Review Focus 2): click Staged and then Packed while the
      first save is pending. `submitKioskSetup` is called once.
    - `unmounting mid-save still writes the setup` (Review Focus 3): click Staged, `unmount()`,
      resolve, and await. Then `readKioskSetup()?.scanStatus === 'staged'`.
    - `a current type outside the web list shows no check and picking still saves` (Review
      Focus 5):
      - Seed the scan type `rfid_1`.
      - No row has `aria-current`, and no ✓ shows.
      - Clicking Staged calls `submitKioskSetup` with `scan_status: 'staged'`.

- [ ] **Step 2: Run the tests to see them fail.**
  - Run: `npx vitest run src/components/ScanTypeDialog.test.tsx`
  - Expected: FAIL, because the module isn't found.

- [ ] **Step 3: Implement `ScanTypeDialog.tsx` and its CSS** as pinned above. Add `.stp-list`
  to the 5 `:is(...)` lists in `portal/src/styles/chrome.css`, after `.mr-scroll` in each.

- [ ] **Step 4: Run the tests and the CSS guardrails.**
  - From `kiosk/`, run: `npx vitest run src/components/ScanTypeDialog.test.tsx`
  - From `portal/`, run: `npx vitest run src/styles/roundedScrollbars.test.ts src/styles/modalCorners.test.ts`
  - Expected: all PASS.

- [ ] **Step 5: Commit.**
  - `git add kiosk/src/components/ScanTypeDialog.tsx kiosk/src/components/ScanTypeDialog.test.tsx kiosk/src/styles/kiosk.css portal/src/styles/chrome.css`
  - `git commit -m "feat(kiosk): Scan type dialog — server-first pick from Kiosk Setup's web list"`,
    with the Co-Authored-By line.

---

### Task 3: The footer's Scan item opens the dialog

**Files:**
- Modify: `kiosk/src/layout/KioskShell.tsx`
- Modify: `kiosk/src/styles/kiosk.css` (the footer block, ~lines 337-360)
- Test: `kiosk/src/layout/KioskShell.test.tsx` (append)

**Interfaces:**
- Consumes: from Task 2, `ScanTypeDialog` and `ScanTypePickerOpenContext`.
- Produces: `<ScanTypePickerOpenContext.Provider value={pickerOpen}>` around `{children}` inside
  `main.kiosk-main`.

- [ ] **Step 1: Write the failing tests** in `KioskShell.test.tsx`.
  - **Setup.** Reuse the file's existing mocks and render helpers. Mock `getSetupOptions` the way
    the file already mocks other `lib/api` calls: extend its existing `vi.mock('../lib/api', …)`
    if there is one, otherwise add one that keeps the actual module.
  - **On the Scanning page.**
    - `on /scan in web mode the Scan item is a button reading "<label> ▾" that opens the Scan type
      dialog`:
      - Seed a setup with `scanLabel: 'Packed'`.
      - `getByRole('button', { name: /Scan\s*Packed ▾/ })`.
      - Click it, and `findByRole('dialog', { name: 'Scan type' })`.
      - Clicking Cancel removes the dialog.
  - **Everywhere else.**
    - `off /scan the Scan item is plain text with no ▾`: on `/`, the text `Packed` is present, no
      text contains `▾`, and no button is named like `/Scan/`.
    - `a laptop on /scan keeps the plain Scan item`: set `window.__KIOSK_CONFIG__` to laptop mode
      as the file's other laptop tests do, then the same assertions as off `/scan`.
  - **No scan type.**
    - `a setup with no scan type has no Scan item`: a laptop Time Clock setup (`stationType:
      'timeclock'`, empty `scanStatus` and `scanLabel`, `siteRole: 'none'`). The footer has no
      element whose text is `Scan`.

- [ ] **Step 2: Run the tests to see them fail.**
  - Run: `npx vitest run src/layout/KioskShell.test.tsx`
  - Expected: the four new tests FAIL.

- [ ] **Step 3: Implement it in `KioskShell.tsx`.**
  - **The item.** `FootItem` gains `onClick?: () => void`.
    - The Scan item is pushed only when `kioskSetup.scanStatus` is non-empty. Site stays as it is.
    - On `/scan` in web mode (`!laptop`), the item's value is `` `${kioskSetup.scanLabel} ▾` `` and
      `onClick` opens the picker. Otherwise the value is the plain label.
  - **The button.** In the footer map, an item with `onClick` renders as
    `<button type="button" className="kiosk-foot-item kiosk-foot-btn" aria-haspopup="dialog">`
    with the same `<b>`/`<span>` children. Every other item renders as today.
  - **State.** Add `const [pickerOpen, setPickerOpen] = useState(false)`.
    - Render `{pickerOpen && <ScanTypeDialog onClose={() => setPickerOpen(false)} />}` next to
      `<ScanFlash />`.
    - Wrap `{children}` in the context Provider.
- [ ] **Step 4: Add the footer button style** to `kiosk.css`'s footer block.
  - `.kiosk-foot-btn`: `font: inherit`, `color: inherit`, `background: none`, `border: 0`,
    `padding: 0`, `cursor: pointer`, `letter-spacing: inherit`.
  - `.kiosk-foot-btn:hover span` and `.kiosk-foot-btn:focus-visible span`:
    `color: var(--accent)`.
  - `.kiosk-foot-btn:focus-visible`: `outline: 2px solid var(--accent)`, `outline-offset: 2px`,
    `border-radius: 4px`.

- [ ] **Step 5: Run the tests to see them pass.**
  - Run: `npx vitest run src/layout/KioskShell.test.tsx`
  - Expected: all PASS.

- [ ] **Step 6: Commit.**
  - `git add kiosk/src/layout/KioskShell.tsx kiosk/src/layout/KioskShell.test.tsx kiosk/src/styles/kiosk.css`
  - `git commit -m "feat(kiosk): on the web Scanning page, SCAN <type> ▾ in the footer opens the Scan type dialog"`,
    with the Co-Authored-By line.

---

### Task 4: The Scanning page takes focus back, and scans take the new type

**Files:**
- Modify: `kiosk/src/pages/Scan.tsx`
- Test: `kiosk/src/pages/Scan.test.tsx` (append)

**Interfaces:**
- Consumes: from Task 2, `ScanTypePickerOpenContext`.

- [ ] **Step 1: Write the failing tests** in `Scan.test.tsx`, using the file's existing setup,
  assets and outbox wrapper.
  - `focus returns to the scan box when the Scan type dialog closes`:
    - Render `<Scan />` inside `<ScanTypePickerOpenContext.Provider value={open}>`, with a sibling
      `<button>Elsewhere</button>`.
    - Rerender with `open = true`, then focus Elsewhere.
    - Rerender with `open = false`.
    - Expect `document.activeElement` to be `#scan-input`.
  - `a scan after the scan type changes is queued with the new type`:
    - Once the scan box is enabled, `writeKioskSetup({ ...SETUP, scanStatus: 'staged', scanLabel: 'Staged' })`.
    - Type `SN-4242{Enter}`.
    - Expect `outbox.enqueueScan` to have been called last with
      `expect.objectContaining({ scan_status: 'staged' })`, and the page title (`h1`) to read
      `Staged`.

- [ ] **Step 2: Run the tests to see them fail.**
  - Run: `npx vitest run src/pages/Scan.test.tsx`
  - Expected: the focus test FAILS. The second may already pass, because the page reads the live
    setup; it stays as a pin.

- [ ] **Step 3: Implement it in `Scan.tsx`.**
  - `const pickerOpen = useContext(ScanTypePickerOpenContext)`.
  - An effect keeps the previous value in a ref and calls `focusInput()` only when the value goes
    from `true` to `false`.
  - Add one comment line: Scanning's focus reclaimer already stands down while the dialog is open
    (`dialogOpen()`).

- [ ] **Step 4: Run the tests to see them pass.**
  - Run: `npx vitest run src/pages/Scan.test.tsx`
  - Expected: all PASS.

- [ ] **Step 5: Commit.**
  - `git add kiosk/src/pages/Scan.tsx kiosk/src/pages/Scan.test.tsx`
  - `git commit -m "feat(kiosk): Scanning takes focus back when the Scan type dialog closes"`,
    with the Co-Authored-By line.

---

### Task 5: Whole-suite gate (controller)

- [ ] **Step 1: Run the kiosk suite.** In `kiosk/`, run `npx vitest run`. Expected: 0 failed,
  with the file count matching the baseline plus 2 new files.
- [ ] **Step 2: Type-check.** In `kiosk/`, run `npx tsc -b`. Expected: no output, exit 0.
- [ ] **Step 3: Run the portal style guardrails.** In `portal/`, run
  `npx vitest run src/styles`. Expected: all PASS.
- [ ] **Step 4: Check it in the browser** against the dev API, in web mode:
  - Tap `SCAN <type> ▾` and pick another type. The footer and the page title update.
  - The portal's kiosk page shows the new type.
  - The dialog has rounded corners and works in both light and dark.
  - Cancel stays visible on a short window.
