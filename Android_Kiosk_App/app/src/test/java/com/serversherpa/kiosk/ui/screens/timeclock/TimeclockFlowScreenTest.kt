package com.serversherpa.kiosk.ui.screens.timeclock

import android.app.Application
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Looper
import android.view.View
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.test.core.app.ApplicationProvider
import com.google.mlkit.common.sdkinternal.MlKitContext
import kotlin.concurrent.thread
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performKeyInput
import androidx.compose.ui.test.pressKey
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.serversherpa.kiosk.ui.screens.timeclock.screens.NameFit
import com.serversherpa.kiosk.ui.screens.timeclock.screens.nameFit
import java.time.Duration
import kotlin.math.roundToInt
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.robolectric.Shadows.shadowOf
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.getBoundsInRoot
import androidx.compose.ui.test.performImeAction
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.input.ScanEvent
import com.serversherpa.kiosk.input.ScanSource
import com.serversherpa.kiosk.input.nfc.CardContent
import com.serversherpa.kiosk.input.nfc.FakeNfcCard
import com.serversherpa.kiosk.input.nfc.FakeNfcCards
import com.serversherpa.kiosk.input.nfc.NfcCards
import com.serversherpa.kiosk.input.nfc.NfcState
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.model.KioskTimeclockPerson
import com.serversherpa.kiosk.core.model.KioskTimeclockStatus
import com.serversherpa.kiosk.core.model.TodayEntry
import com.serversherpa.kiosk.core.settings.DEFAULT_APPEARANCE
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.components.kioskViewModel
import com.serversherpa.kiosk.ui.screens.timeclock.flow.FakeTcBackend
import com.serversherpa.kiosk.ui.screens.timeclock.flow.TcMode
import com.serversherpa.kiosk.ui.screens.timeclock.flow.TcStep
import com.serversherpa.kiosk.ui.screens.timeclock.flow.TimeclockFlowViewModel
import com.serversherpa.kiosk.ui.screens.timeclock.screens.ChooseAction
import com.serversherpa.kiosk.ui.screens.timeclock.screens.ClockOutSummary
import com.serversherpa.kiosk.ui.screens.timeclock.screens.ConfirmPerson
import kotlinx.coroutines.flow.flowOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@OptIn(ExperimentalTestApi::class)
@RunWith(RobolectricTestRunner::class)
/** A tablet-sized window, so every step fits without scrolling. */
@Config(sdk = [34], qualifiers = "w800dp-h1280dp")
class TimeclockFlowScreenTest {
    @get:Rule val compose = createComposeRule()

    @Test fun confirmCardWithoutOptionalFields() {
        val c = testContainer()
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                ConfirmPerson(KioskTimeclockPerson("p9", "Alex Worker"), onYes = {}, onNo = {})
            }
        }
        compose.onNodeWithText("AW").assertIsDisplayed()                 // initials, no photo
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        compose.onNodeWithText("Alex Worker").assertIsDisplayed()
        compose.onNodeWithText("Yes, that's me").assertIsDisplayed()
        compose.onNodeWithText("No, search again").assertIsDisplayed()
        // no empty lines where the job title and Employee ID would go
        assertEquals(0, compose.onAllNodesWithTag("tc-person-meta").fetchSemanticsNodes().size)
        assertEquals(0, compose.onAllNodesWithText("Employee ID", substring = true).fetchSemanticsNodes().size)
    }

    @Test fun confirmCardShowsTheJobTitleAndEmployeeIdWhenSet() {
        val c = testContainer()
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                ConfirmPerson(KioskTimeclockPerson("p1", "Jimmy Henderson", job_title = "Crew lead", external_id = "E-42"), onYes = {}, onNo = {})
            }
        }
        compose.onNodeWithText("JH").assertIsDisplayed()
        compose.onNodeWithText("Crew lead").assertIsDisplayed()
        compose.onNodeWithText("Employee ID E-42").assertIsDisplayed()
    }

    @Test fun onlyTheTileThatFitsCanBeTappedAndAFailedPunchOffersTryAgain() {
        val status = KioskTimeclockStatus(KioskTimeclockPerson("p1", "Jimmy Henderson"), clocked_in = true)
        compose.setContent {
            ChooseAction(status, busy = false, notice = "Your status changed. Please choose again.", error = "Can't reach the portal. Your punch was not recorded. Try again.", onIn = {}, onOut = {}, onRetry = {})
        }
        compose.onNodeWithText("What would you like to do?").assertIsDisplayed()
        compose.onNodeWithTag("tc-tile-in").assertIsNotEnabled()
        compose.onNodeWithTag("tc-tile-out").assertIsEnabled()
        compose.onNodeWithText("Your status changed. Please choose again.").assertIsDisplayed()
        compose.onNodeWithText("Try again").assertIsDisplayed()
    }

    @Test fun clockOutShowsTodaysTotalAndPunches() {
        val status = KioskTimeclockStatus(
            KioskTimeclockPerson("p1", "Jimmy Henderson"), clocked_in = true, today_minutes = 444,
            today_entries = listOf(TodayEntry("2026-10-20T13:00:00Z", "2026-10-20T17:00:00Z", 240), TodayEntry("2026-10-20T17:30:00Z", null, 204)),
        )
        compose.setContent { ClockOutSummary(status, busy = false, error = null, onConfirm = {}, onRetry = {}) }
        compose.onNodeWithText("You've been working for").assertIsDisplayed()
        assertEquals(2, compose.onAllNodesWithText("7h 24m").fetchSemanticsNodes().size)   // the big total and the Total row
        compose.onNodeWithText("now").assertIsDisplayed()                                  // the open shift
        assertEquals(2, compose.onAllNodesWithText("Clock In").fetchSemanticsNodes().size)
        compose.onNodeWithText("Confirm Clock Out").assertIsDisplayed()
    }

    private class Rig(val c: com.serversherpa.kiosk.AppContainer, val vm: TimeclockFlowViewModel, val view: () -> View)

    /** The flow in [mode] (KIOSK opens on Enter Your Name) over [backend], [paused] as a station's
     *  can be, with the phone's NFC [nfc] (none unless told otherwise) and a camera when [camera]
     *  says so (none unless told otherwise). Shown while [shown] says so. */
    private fun rig(
        backend: FakeTcBackend = FakeTcBackend(),
        mode: TcMode = TcMode.KIOSK,
        nfc: NfcCards = FakeNfcCards(),
        paused: Boolean = false,
        camera: Boolean = false,
        shown: () -> Boolean = { true },
    ): Rig {
        if (camera) {
            val app = ApplicationProvider.getApplicationContext<Application>()
            shadowOf(app.packageManager).setSystemFeature(PackageManager.FEATURE_CAMERA_ANY, true)
            MlKitContext.initializeIfNeeded(app)                // the sheet's barcode reader needs it
        }
        val c = testContainer(nfc = nfc)
        val owner = object : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() }
        lateinit var vm: TimeclockFlowViewModel
        lateinit var view: View
        compose.setContent {
            view = LocalView.current
            CompositionLocalProvider(LocalAppContainer provides c, LocalViewModelStoreOwner provides owner) {
                if (shown()) {
                    vm = kioskViewModel { TimeclockFlowViewModel(mode, backend, c.flash, null, flowOf(DEFAULT_APPEARANCE)) }
                    TimeclockFlowScreen(vm, paused = paused)
                }
            }
        }
        compose.waitForIdle()
        return Rig(c, vm) { view }
    }

    /** Simulates the system keyboard: an IME inset of [dp] at the bottom, delivered to the
     *  compose view the way the platform does (Compose's WindowInsets listen there). */
    private fun Rig.showIme(dp: Int) {
        compose.runOnIdle {
            val v = view()
            val px = (dp * v.resources.displayMetrics.density).roundToInt()
            val insets = WindowInsetsCompat.Builder()
                .setInsets(WindowInsetsCompat.Type.ime(), Insets.of(0, 0, 0, px))
                .setVisible(WindowInsetsCompat.Type.ime(), true)
                .build()
            ViewCompat.dispatchApplyWindowInsets(v, insets)
        }
        compose.waitForIdle()
    }

    private val sams = listOf("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India", "Juliet")
        .mapIndexed { i, last -> KioskPersonRow("s$i", "Sam $last", "Sam", last) }

    /** The result rows lying wholly between [top] and [bottom] (dp in the root). */
    private fun rowsFullyWithin(top: Dp, bottom: Dp): Int =
        compose.onAllNodesWithText("Sam ", substring = true).fetchSemanticsNodes().count { n ->
            val b = n.boundsInRoot
            with(compose.density) { b.top.toDp() >= top && b.bottom.toDp() <= bottom }
        }

    private fun checkCompactName(imeDp: Int, minRows: Int) {
        val r = rig(FakeTcBackend().apply { peopleResult = { sams } })
        box.performTextInput("Sa")
        r.showIme(imeDp)
        val screen = compose.onRoot().getBoundsInRoot()
        val keyboardTop = screen.bottom - imeDp.dp
        val boxAt = compose.onNodeWithTag("tc-search-box", useUnmergedTree = true).getBoundsInRoot()
        assertTrue("the box is fully above the keyboard: $boxAt, keyboard at $keyboardTop", boxAt.top >= screen.top && boxAt.bottom <= keyboardTop)
        compose.onNodeWithTag("tc-back").assertDoesNotExist()                     // nothing floats over the results
        val listAt = compose.onNodeWithTag("tc-results").getBoundsInRoot()
        val rows = rowsFullyWithin(listAt.top, keyboardTop)
        assertTrue("at least $minRows whole result rows above the keyboard, saw $rows", rows >= minRows)
    }

    /** A 360×640 dp handheld (TC2x/TC5x class) in portrait with the keyboard up. */
    @Config(qualifiers = "w360dp-h640dp")
    @Test fun aShortPortraitScreenKeepsTheBoxAndTwoResultsAboveTheKeyboard() = checkCompactName(imeDp = 280, minRows = 2)

    /** A phone in landscape (640×360 dp) with the keyboard up: the box stays above it. */
    @Config(qualifiers = "w640dp-h360dp-land")
    @Test fun aPhoneInLandscapeKeepsTheBoxAboveTheKeyboard() = checkCompactName(imeDp = 200, minRows = 2)

    @Test fun theNameLayoutDecision() {
        assertEquals(NameFit.ROOMY, nameFit(640f, 0f))                             // no keyboard
        assertEquals(NameFit(header = true, lead = true, compact = false, back = false), nameFit(1280f, 400f))
        assertEquals(NameFit(header = false, lead = false, compact = true, back = false), nameFit(640f, 280f))
        assertEquals(NameFit(header = false, lead = false, compact = true, back = false), nameFit(360f, 200f))
        assertEquals(NameFit(header = true, lead = false, compact = true, back = false), nameFit(900f, 400f))
    }

    /** Leaving Enter Your Name hands focus back to the flow root, so a hardware key or reader on
     *  Is this you? still reaches it and restarts the idle countdown. */
    @Test fun leavingNameRefocusesTheFlowRootSoKeysStillCountAsActivity() {
        val r = rig()
        box.performTextInput("B-UID-1")
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        compose.mainClock.advanceTimeBy(100)
        compose.onNodeWithTag("tc-flow").assertIsFocused()
        val looper = shadowOf(Looper.getMainLooper())
        looper.idleFor(Duration.ofSeconds(15))
        compose.onNodeWithTag("tc-flow").performKeyInput { pressKey(Key.Spacebar) }
        looper.idleFor(Duration.ofSeconds(15))
        assertEquals(TcStep.CONFIRM, r.vm.state.value.step)                    // 30 s in, but a key at 15 s
        looper.idleFor(Duration.ofSeconds(6))
        assertEquals(TcStep.NAME, r.vm.state.value.step)
    }

    private val box get() = compose.onNodeWithTag("tc-search-text")
    private fun resultCount() = compose.onNodeWithTag("tc-results").fetchSemanticsNode().children.size

    @Test fun theNameBoxIsATextFieldForTheSystemKeyboardAndHasFocus() {
        rig()
        compose.mainClock.advanceTimeBy(100)           // the step's focus request waits a frame or two
        box.assertIsFocused()
        box.performTextInput("Hen")
        box.assertTextEquals("Hen")
    }

    @Test fun typingFiltersTheResults() {
        val r = rig()
        box.performTextInput("t")
        compose.onNodeWithText("Tina Timeclock").assertIsDisplayed()
        compose.onNodeWithText("Jimmy Henderson").assertDoesNotExist()
        box.performTextReplacement("hen")
        compose.onNodeWithText("Jimmy Henderson").assertIsDisplayed()
        compose.onNodeWithText("Tina Timeclock").assertDoesNotExist()
        assertEquals(listOf("p1"), r.vm.state.value.results.map { it.id })
        box.performTextReplacement("nobody")
        compose.onNodeWithText("No one matches that name yet. Keep typing or check the spelling.").assertIsDisplayed()
    }

    @Test fun theImeSearchActionWithASingleHitAutoPicks() {
        val r = rig()
        box.performTextInput("hen jim")
        assertEquals(TcStep.NAME, r.vm.state.value.step)
        box.performImeAction()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
    }

    @Test fun theImeSearchActionWithNoHitSaysSo() {
        rig()
        box.performTextInput("nobody")
        box.performImeAction()
        compose.onNodeWithText("No one matches that name.").assertIsDisplayed()
    }

    @Test fun aScanIntoTheBoxSelectsAtOnce() {
        val r = rig()
        // a reader typing into the box (HID wedge, DataWedge keystrokes): a badge UUID
        box.performTextInput("B-UID-1")
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
    }

    @Test fun anAmbiguousTagInTheBoxWaitsForTheRest() {
        val r = rig()
        box.performTextInput("1003")                    // Tina's tag, and the start of Jimmy's
        assertEquals(TcStep.NAME, r.vm.state.value.step)
        box.performTextInput("48")
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
    }

    @Test fun aScannerOnTheBusStillSelectsOnTheNameStep() {
        val r = rig()
        box.performTextInput("Ji")                      // half-typed, keyboard up
        r.c.scanBus.publish(ScanEvent("B-UID-1", ScanSource.DATAWEDGE))
        compose.waitForIdle()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
    }

    // ---- NFC card taps ----

    /** A tap's callback runs on the NFC thread (here the test's); the screen hands it to the main
     *  thread, so let that run before looking. */
    private fun afterTap() {
        shadowOf(Looper.getMainLooper()).idle()
        compose.waitForIdle()
    }

    @Test fun aCardTapSelectsThePerson() {
        val fake = FakeNfcCards(NfcState.ON)
        val r = rig(nfc = fake)
        fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1")))
        afterTap()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
    }

    @Test fun aBlankCardIsNotFound() {
        val fake = FakeNfcCards(NfcState.ON)
        rig(nfc = fake)
        fake.tap(FakeNfcCard(content = CardContent.Empty))
        afterTap()
        compose.onNodeWithText("We couldn't find that code.").assertIsDisplayed()
    }

    private fun checkNotFound(content: CardContent) {
        val fake = FakeNfcCards(NfcState.ON)
        val backend = FakeTcBackend()
        val r = rig(backend = backend, nfc = fake)
        fake.tap(FakeNfcCard(content = content))
        afterTap()
        compose.onNodeWithText("We couldn't find that code.").assertIsDisplayed()
        assertEquals(TcStep.NAME, r.vm.state.value.step)
        assertEquals(0, backend.calls.count { it.startsWith("status:") })
    }

    /** A card with something other than a badge on it (a transit card, a URL tag). */
    @Test fun aCardWithSomethingElseOnItIsNotFound() = checkNotFound(CardContent.Other)

    /** A card this app can't read (a bank card, a MIFARE Classic). */
    @Test fun aCardThisAppCantReadIsNotFound() = checkNotFound(CardContent.Unsupported)

    /** The camera sheet is a dialog, so the screen stays resumed and reader mode stays on under it:
     *  a card that finds the person closes the sheet rather than leaving it over Is this you?. */
    @Test fun aCardTappedUnderTheCameraClosesIt() {
        val fake = FakeNfcCards(NfcState.ON)
        val r = rig(nfc = fake, camera = true)
        compose.onNodeWithContentDescription("Scan with the camera").performClick()
        compose.onNodeWithText("Torch off").assertExists()                  // the sheet is up
        assertTrue(fake.reading)
        fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1")))
        afterTap()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
        compose.onNodeWithText("Torch off").assertDoesNotExist()            // and gone
    }

    /** A card nobody owns tapped under the camera sheet closes it, as a camera scan of a
     *  stranger's QR does, so the red flash and the message show rather than hiding under it. */
    @Test fun aCardNobodyOwnsTappedUnderTheCameraClosesItAndSaysSo() {
        val fake = FakeNfcCards(NfcState.ON)
        val r = rig(nfc = fake, camera = true)
        compose.onNodeWithContentDescription("Scan with the camera").performClick()
        compose.onNodeWithText("Torch off").assertExists()                  // the sheet is up
        fake.tap(FakeNfcCard(content = CardContent.Empty))
        afterTap()
        compose.onNodeWithText("Torch off").assertDoesNotExist()            // gone
        compose.onNodeWithText("We couldn't find that code.").assertIsDisplayed()
        assertEquals(TcStep.NAME, r.vm.state.value.step)
    }

    /** The tap's callback runs on the NFC binder thread; the view model hears it only once the
     *  main thread runs the hand-off. */
    @Test fun aTapOnTheNfcThreadReachesTheViewModelOnTheMainThread() {
        val fake = FakeNfcCards(NfcState.ON)
        val r = rig(nfc = fake)
        thread { fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1"))) }.join()
        assertEquals(TcStep.NAME, r.vm.state.value.step)                   // not yet: still queued
        assertFalse("the view model heard the tap on the NFC thread", r.vm.state.value.looking)
        afterTap()
        assertEquals(TcStep.CONFIRM, r.vm.state.value.step)
    }

    /** Stopping reader mode doesn't wait for a callback already under way: a tap still queued for
     *  the main thread when the screen leaves is dropped, not handed to the view model. */
    @Test fun aTapStillOnItsWayWhenTheScreenLeavesIsDropped() {
        val fake = FakeNfcCards(NfcState.ON)
        val backend = FakeTcBackend()
        var shown by mutableStateOf(true)
        val r = rig(backend = backend, nfc = fake, shown = { shown })
        thread { fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1"))) }.join()
        assertEquals(TcStep.NAME, r.vm.state.value.step)                   // queued on the main thread
        shown = false
        Snapshot.sendApplyNotifications()
        compose.mainClock.advanceTimeByFrame()                              // recompose, main looper untouched
        assertFalse("the screen has left before the hand-off runs", fake.reading)
        afterTap()
        assertEquals(TcStep.NAME, r.vm.state.value.step)
        assertEquals(0, backend.calls.count { it.startsWith("status:") })
    }

    /** Welcome (the station's: the tile has none) keeps its copy with NFC on, with no new wording
     *  about tapping a card, and a card is taken there. */
    @Test fun theStationWelcomeKeepsItsCopyWithNfcOnAndTakesACard() {
        val fake = FakeNfcCards(NfcState.ON)
        val r = rig(mode = TcMode.STATION, nfc = fake)
        compose.onNodeWithText("Welcome!").assertIsDisplayed()
        compose.onNodeWithText("Scan Your QR Code").assertIsDisplayed()
        compose.onNodeWithText("Scan your code with the reader").assertIsDisplayed()
        compose.onNodeWithText("Enter Your Name").assertIsDisplayed()
        compose.onNodeWithText("Type your name on screen").assertIsDisplayed()
        assertEquals(0, compose.onAllNodesWithText("tap", substring = true, ignoreCase = true).fetchSemanticsNodes().size)
        assertTrue(fake.reading)
        fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1")))
        afterTap()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        assertEquals("p1", r.vm.state.value.flow.status?.person?.id)
    }

    @Test fun aPausedStationIgnoresTaps() {
        val fake = FakeNfcCards(NfcState.ON)
        val backend = FakeTcBackend()
        val r = rig(backend = backend, mode = TcMode.STATION, nfc = fake, paused = true)
        fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1")))
        afterTap()
        assertEquals(TcStep.WELCOME, r.vm.state.value.step)
        assertNull(r.vm.state.value.message)
        assertEquals(0, backend.calls.count { it.startsWith("status:") })
    }

    @Test fun readerModeIsHeldOnlyWhileTheTimeClockIsShown() {
        val fake = FakeNfcCards(NfcState.ON)
        var shown by mutableStateOf(true)
        rig(nfc = fake, shown = { shown })
        assertTrue(fake.reading)
        shown = false
        compose.waitForIdle()
        assertFalse(fake.reading)
        assertEquals(1, fake.stops)
    }

    @Test fun noNfcChangesNothing() {
        val fake = FakeNfcCards()
        rig(nfc = fake)
        compose.onNodeWithText("Enter Your Name").assertIsDisplayed()
        assertEquals(0, fake.starts)
    }

    @Test fun resultsChangingDoesNotMoveTheBox() {
        val crew = listOf("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India", "Juliet")
            .mapIndexed { i, last -> KioskPersonRow("s$i", "Sam $last", "Sam", last) }
        rig(FakeTcBackend().apply { peopleResult = { crew } })
        box.performTextInput("Sa")
        assertEquals(8, resultCount())
        val boxAt = compose.onNodeWithTag("tc-search-box", useUnmergedTree = true).getBoundsInRoot()
        val listAt = compose.onNodeWithTag("tc-results").getBoundsInRoot()
        box.performTextReplacement("Sam Alp")
        assertEquals(1, resultCount())
        assertEquals(boxAt, compose.onNodeWithTag("tc-search-box", useUnmergedTree = true).getBoundsInRoot())
        assertEquals(listAt, compose.onNodeWithTag("tc-results").getBoundsInRoot())
        box.performTextReplacement("Sa")
        assertEquals(8, resultCount())
        assertEquals(boxAt, compose.onNodeWithTag("tc-search-box", useUnmergedTree = true).getBoundsInRoot())
    }

    /** A phone in portrait: typing filters and a result can be picked. (Robolectric does not
     *  measure text, so widths can't be checked here.) */
    @Config(qualifiers = "w360dp-h740dp")
    @Test fun aPhoneSizedScreenStillTypes() {
        val r = rig()
        box.performTextInput("Tina")
        assertEquals("Tina", r.vm.state.value.query)
        compose.onNodeWithText("Tina Timeclock").performClick()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
    }

    @Config(qualifiers = "w1280dp-h800dp-land")
    @Test fun landscapePutsTheResultsBesideTheBox() {
        rig()
        box.performTextInput("t")
        val boxAt = compose.onNodeWithTag("tc-search-box", useUnmergedTree = true).getBoundsInRoot()
        val listAt = compose.onNodeWithTag("tc-results").getBoundsInRoot()
        org.junit.Assert.assertTrue("results right of the box: $boxAt vs $listAt", listAt.left >= boxAt.right)
    }

    /** A rotation recreates the screen; the step, the person and the typed text live in the view
     *  model, so they survive. The screen is torn down completely and composed again in the other
     *  orientation under the same ViewModelStoreOwner (which an Activity keeps across a
     *  configuration change). */
    @Config(qualifiers = "w1280dp-h1280dp")
    @Test fun rotationKeepsTheStep() {
        val c = testContainer()
        val owner = object : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() }
        var shown by mutableStateOf(true)
        var landscape by mutableStateOf(false)
        var built = 0
        val seen = ArrayList<TimeclockFlowViewModel>()
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c, LocalViewModelStoreOwner provides owner) {
                if (shown) {
                    val config = Configuration(LocalConfiguration.current).apply {
                        orientation = if (landscape) Configuration.ORIENTATION_LANDSCAPE else Configuration.ORIENTATION_PORTRAIT
                        screenWidthDp = if (landscape) 1280 else 800
                        screenHeightDp = if (landscape) 800 else 1280
                    }
                    CompositionLocalProvider(LocalConfiguration provides config) {
                        val vm = kioskViewModel { built++; TimeclockFlowViewModel(TcMode.KIOSK, FakeTcBackend(), c.flash, null, flowOf(DEFAULT_APPEARANCE)) }
                        seen += vm
                        TimeclockFlowScreen(vm)
                    }
                }
            }
        }
        fun rotate() { shown = false; compose.waitForIdle(); landscape = !landscape; shown = true; compose.waitForIdle() }

        compose.onNodeWithTag("tc-search-text").performTextInput("Hen")
        compose.onNodeWithTag("tc-search-text").assertTextEquals("Hen")
        rotate()
        compose.onNodeWithText("Enter Your Name").assertIsDisplayed()
        compose.onNodeWithTag("tc-search-text").assertTextEquals("Hen")
        compose.onNodeWithText("Jimmy Henderson").performClick()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        rotate()
        compose.onNodeWithText("Is this you?").assertIsDisplayed()
        compose.onNodeWithText("Jimmy Henderson").assertIsDisplayed()
        compose.onNodeWithText("Yes, that's me").performClick()
        rotate()
        compose.onNodeWithText("What would you like to do?").assertIsDisplayed()
        assertEquals(1, built)
        assertEquals(TcStep.ACTION, seen.last().state.value.flow.step)
        assertSame(seen.first(), seen.last())
    }
}
