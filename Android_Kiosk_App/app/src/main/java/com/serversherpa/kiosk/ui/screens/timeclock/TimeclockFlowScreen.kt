package com.serversherpa.kiosk.ui.screens.timeclock

import android.os.SystemClock
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.key.utf16CodePoint
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.changedToDown
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.input.camera.CameraScanSheet
import com.serversherpa.kiosk.input.nfc.CardContent
import com.serversherpa.kiosk.input.nfc.NfcReaderEffect
import com.serversherpa.kiosk.ui.components.CameraIcon
import com.serversherpa.kiosk.ui.components.LocalSledScanGuard
import com.serversherpa.kiosk.ui.screens.timeclock.flow.TcStep
import com.serversherpa.kiosk.ui.screens.timeclock.flow.TimeclockFlowViewModel
import com.serversherpa.kiosk.ui.screens.timeclock.flow.firstNameOf
import com.serversherpa.kiosk.ui.screens.timeclock.screens.AllSet
import com.serversherpa.kiosk.ui.screens.timeclock.screens.BadgeQuestion
import com.serversherpa.kiosk.ui.screens.timeclock.screens.ChooseAction
import com.serversherpa.kiosk.ui.screens.timeclock.screens.ClockOutSummary
import com.serversherpa.kiosk.ui.screens.timeclock.screens.ConfirmPerson
import com.serversherpa.kiosk.ui.screens.timeclock.screens.EnterName
import com.serversherpa.kiosk.ui.screens.timeclock.screens.NameFit
import com.serversherpa.kiosk.ui.screens.timeclock.screens.rememberNameFit
import com.serversherpa.kiosk.ui.screens.timeclock.screens.PrintingBadge
import com.serversherpa.kiosk.ui.screens.timeclock.screens.TcBackButton
import com.serversherpa.kiosk.ui.screens.timeclock.screens.TcColors
import com.serversherpa.kiosk.ui.screens.timeclock.screens.TcShell
import com.serversherpa.kiosk.ui.screens.timeclock.screens.VerifyBadge
import com.serversherpa.kiosk.ui.screens.timeclock.screens.Welcome
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.delay

/**
 * The guided time clock on screen, in either mode: the shell, the step's screen, and the inputs
 * the view model needs — scans from the [com.serversherpa.kiosk.input.ScanBus] (DataWedge and the
 * camera sheet), NFC card taps (the phone is held in reader mode while this is shown), hardware
 * keys on Welcome (a reader that types like a keyboard; on Enter Your Name the search box is a
 * real text field with the system keyboard), and every touch or key for the idle countdown. Both
 * typed routes go through [LocalSledScanGuard]. All state is the view model's.
 *
 * Station mode (Task 4) passes [onSettings] for the gear on Welcome, and [paused] / [keyMissing]
 * when the station key is lapsed or missing; Welcome then takes nobody.
 */
@Composable
fun TimeclockFlowScreen(
    vm: TimeclockFlowViewModel,
    onSettings: (() -> Unit)? = null,
    paused: Boolean = false,
    keyMissing: Boolean = false,
) {
    val container = LocalAppContainer.current
    val guard = LocalSledScanGuard.current
    val ui by vm.state.collectAsStateWithLifecycle()
    var camera by rememberSaveable { mutableStateOf(false) }
    val step = ui.step
    val welcomeOff = step == TcStep.WELCOME && paused
    val typing = (step == TcStep.WELCOME || step == TcStep.NAME) && !welcomeOff
    val takesInput by rememberUpdatedState(typing)
    // Welcome has no visible box: the root catches a reader's keystrokes there. On Enter Your
    // Name the search box is a real text field, so it gets them (and the system keyboard's).
    val welcomeKeys = step == TcStep.WELCOME && !welcomeOff
    val catchesKeys by rememberUpdatedState(welcomeKeys)

    LaunchedEffect(vm) { container.scanBus.events.collect { if (takesInput) vm.onScan(it.value) } }
    // A card tapped on the phone's NFC: read on the NFC thread, handed to the view model on the
    // main thread. Never onto the scan bus, so no other screen hears it. Stopping reader mode
    // doesn't wait for a callback already under way, so the hand-off runs only while this screen
    // is still shown and resumed; a tap that arrives as it pauses or leaves is dropped. A card
    // taken closes the camera sheet, as a camera scan does, so a card nobody owns shows its
    // red flash and message rather than hiding them under the sheet.
    val context = LocalContext.current
    val mainExecutor = remember(context) { ContextCompat.getMainExecutor(context) }
    val lifecycleOwner = LocalLifecycleOwner.current
    val active = remember { AtomicBoolean(true) }
    DisposableEffect(Unit) { onDispose { active.set(false) } }
    NfcReaderEffect(container.nfc) { card ->
        val text = (card.content as? CardContent.Text)?.value
        mainExecutor.execute {
            val live = active.get() && lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)
            if (live && takesInput) {
                camera = false
                vm.onCard(text)
            }
        }
    }

    // A full-screen dialog: it floats over the flow rather than replacing it. The sheet is a
    // dialog, so reader mode and the scan bus still reach the flow under it: a card taken closes
    // it (above), and once a scan moves the flow off Welcome / Enter Your Name, the sheet closes.
    if (camera) CameraScanSheet(onScan = { container.scanBus.publish(it) }, onDismiss = { camera = false }, qrOnly = true)
    LaunchedEffect(typing) { if (!typing) camera = false }

    BackHandler(enabled = ui.hasBack) { vm.back() }

    // Off Enter Your Name the flow root holds focus: on Welcome a reader's keystrokes land there,
    // and on every other step a hardware key still reaches onPreviewKeyEvent (idle activity).
    val focus = remember { FocusRequester() }
    // Enter Your Name: the search box takes focus and the system keyboard comes up when the step
    // opens, and again once the camera sheet has closed and the main window has focus back (a
    // show() while the dialog still holds the window is lost); leaving the step hides it.
    val nameFocus = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current
    val windowFocused = LocalWindowInfo.current.isWindowFocused
    LaunchedEffect(step, camera, windowFocused, ui.looking) {
        if (camera) return@LaunchedEffect
        if (step == TcStep.NAME) {
            if (!windowFocused) return@LaunchedEffect
            delay(50); runCatching { nameFocus.requestFocus() }; keyboard?.show()
        } else {
            keyboard?.hide()
            delay(50); runCatching { focus.requestFocus() }
        }
    }
    val fit = if (step == TcStep.NAME) rememberNameFit() else NameFit.ROOMY

    TcShell(
        modifier = Modifier
            .pointerInput(vm) {
                awaitPointerEventScope {
                    while (true) {
                        val e = awaitPointerEvent(PointerEventPass.Initial)
                        if (e.changes.any { it.changedToDown() }) vm.onActivity()
                    }
                }
            }
            .onPreviewKeyEvent { e ->
                if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
                vm.onActivity()
                if (!catchesKeys) return@onPreviewKeyEvent false
                val query = vm.state.value.query
                when (e.key) {
                    // A code the sled's scanner already delivered: cleared, not searched again.
                    Key.Enter, Key.NumPadEnter -> {
                        if (query.isBlank() || guard.acceptTyped(query, SystemClock.elapsedRealtime())) vm.onSearch() else vm.onType("")
                        true
                    }
                    Key.Backspace -> { vm.onType(query.dropLast(1)); true }
                    else -> {
                        val cp = e.utf16CodePoint
                        if (cp >= 32 && !e.isCtrlPressed && !e.isAltPressed) {
                            guard.noteTyping(SystemClock.elapsedRealtime())
                            vm.onType(query + String(Character.toChars(cp)))
                            true
                        } else false
                    }
                }
            }
            .focusRequester(focus)
            .focusable()
            .testTag("tc-flow"),
        onSettings = if (onSettings != null && step == TcStep.WELCOME) onSettings else null,
        back = if (ui.hasBack && fit.back) ({ TcBackButton(enabled = !ui.busy) { vm.back() } }) else null,
        fixed = step == TcStep.NAME,
        header = fit.header,
        compactTop = fit.compact,
    ) {
        val status = ui.flow.status
        when (step) {
            TcStep.WELCOME -> Welcome(
                paused = paused, keyMissing = keyMissing, message = ui.shownMessage,
                onScan = { if (container.hasCamera) camera = true },
                onName = { vm.enterName() },
            )
            // The search box goes through the guard like a scan box (ruling 3): a sled that types
            // a code and also sends it through its scanner, whose copy the bus above hands to
            // onScan, acts once. A code the scanner already delivered is cleared, not searched.
            TcStep.NAME -> EnterName(
                query = ui.query,
                onQueryChange = { next ->
                    if (next.length > vm.state.value.query.length) guard.noteTyping(SystemClock.elapsedRealtime())
                    vm.onType(next)
                },
                onSearch = {
                    val query = vm.state.value.query
                    if (query.isBlank() || guard.acceptTyped(query, SystemClock.elapsedRealtime())) vm.onSearch() else vm.onType("")
                },
                results = ui.results, noMatches = ui.noMatches, message = ui.shownMessage,
                disabled = ui.looking, onPick = vm::pick, focusRequester = nameFocus, fit = fit,
                trailing = if (container.hasCamera) ({
                    IconButton(onClick = { camera = true }, enabled = !ui.looking) {
                        Icon(CameraIcon, contentDescription = "Scan with the camera", tint = TcColors.Amber, modifier = Modifier.size(28.dp))
                    }
                }) else null,
            )
            TcStep.CONFIRM -> if (status != null) ConfirmPerson(status.person, onYes = vm::confirmYes, onNo = vm::confirmNo)
            TcStep.ACTION -> if (status != null) ChooseAction(
                status, busy = ui.busy, notice = ui.flow.notice, error = ui.flow.error,
                onIn = vm::chooseIn, onOut = vm::chooseOut, onRetry = vm::retry,
            )
            TcStep.CLOCK_OUT -> if (status != null) ClockOutSummary(status, busy = ui.busy, error = ui.flow.error, onConfirm = vm::confirmClockOut, onRetry = vm::retry)
            TcStep.BADGE -> BadgeQuestion(onNew = vm::badgeNew, onExisting = vm::badgeExisting)
            TcStep.PRINTING -> PrintingBadge()
            TcStep.VERIFY -> VerifyBadge(onContinue = vm::verifyContinue)
            TcStep.DONE -> AllSet(firstNameOf(status?.person), onDone = vm::done)
        }
    }
}
