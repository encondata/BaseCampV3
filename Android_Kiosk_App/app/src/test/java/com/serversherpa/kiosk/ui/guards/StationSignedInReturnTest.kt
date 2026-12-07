package com.serversherpa.kiosk.ui.guards

import android.util.Log
import android.view.KeyEvent
import androidx.activity.ComponentDialog
import org.robolectric.shadows.ShadowDialog
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.click
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isFocused
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTouchInput
import androidx.lifecycle.Lifecycle
import com.serversherpa.kiosk.AppContainer
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.STATION_RETURN_LOG_TAG
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskPeopleSync
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.model.RolodexList
import com.serversherpa.kiosk.core.rfid.TriggerEvent
import com.serversherpa.kiosk.core.setup.SetupState
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.FakeStationApi
import com.serversherpa.kiosk.data.api.sessionResponse
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.data.db.ROLODEX_META_KEY
import com.serversherpa.kiosk.data.fakeSession
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.input.ScanEvent
import com.serversherpa.kiosk.input.ScanSource
import com.serversherpa.kiosk.input.nfc.FakeNfcCard
import com.serversherpa.kiosk.input.nfc.FakeNfcCards
import com.serversherpa.kiosk.input.nfc.NfcCards
import com.serversherpa.kiosk.input.nfc.NfcState
import com.serversherpa.kiosk.input.rfid.FakeRfidReader
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.KioskApp
import com.serversherpa.kiosk.ui.screens.rolodex.ROLODEX_OPTIONS
import com.serversherpa.kiosk.ui.screens.rolodex.rolodexDetail
import com.serversherpa.kiosk.ui.screens.rolodex.rolodexRow
import com.serversherpa.kiosk.ui.screens.timeclock.screens.KEY_MISSING_TEXT
import com.serversherpa.kiosk.useApi
import com.serversherpa.kiosk.waitUntilIdlingMain
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.Cookie
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLog
import org.robolectric.shadows.ShadowSystemClock
import java.io.IOException
import java.time.Duration
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/**
 * A signed-in Time Clock station through [KioskApp]: 5 minutes with no touch, key, typing, scan,
 * RFID burst or NFC card signs the person out and lands on Welcome, from any screen, even when the
 * station key can't be had, and the minutes with the screen off count. The return runs one at a
 * time with the Time Clock tile, holds touches while it signs out, and tries again when signing out
 * fails. The count outlives the app's composition, and a launch after the process ended never
 * adopts a station's session. A regular kiosk, and a signed-out station, are left alone.
 *
 * Two clocks: the effects' `delay` runs on [compose]'s mainClock, and the 5 minutes are counted on
 * `SystemClock.elapsedRealtime`, which Robolectric moves only when told. [awake] moves both, as
 * time passes with the screen on; [screenOff] moves only elapsedRealtime, as on a phone asleep.
 */
@OptIn(ExperimentalTestApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w800dp-h1280dp")
class StationSignedInReturnTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private companion object {
        /** The test container's API URL, http://127.0.0.1:1, as an origin. */
        const val ORIGIN = "http://127.0.0.1:1"
        const val FOUR_MINUTES = 240_000L
    }

    private val tina = KioskPersonRow("p1", "Tina Turner", "Tina", "Turner", badge_uid = "BADGE-1")

    /** Holds the sign-out call open until [release] completes, so a test can act while it runs. */
    private class HeldSignOutApi : FakeKioskApi() {
        val release = CompletableDeferred<Unit>()
        override suspend fun signOut(serial: String) { super.signOut(serial); release.await() }
    }

    /** Holds each station-key request open until [release] completes; [tries] counts them. */
    private class HeldIssueApi : FakeKioskApi() {
        val release = CompletableDeferred<Unit>()
        val tries = AtomicInteger()
        override suspend fun issueStationKey(serial: String): String { tries.incrementAndGet(); release.await(); return super.issueStationKey(serial) }
    }

    /** The first sign-out call fails (before anyone is signed out, as a write that throws would);
     *  the ones after it go through. */
    private class SignOutFailsOnceApi : FakeKioskApi() {
        private val failed = AtomicInteger()
        override suspend fun signOut(serial: String) {
            super.signOut(serial)
            if (failed.getAndIncrement() == 0) throw IOException("the sign-out didn't go out")
        }
    }

    private lateinit var c: AppContainer
    private lateinit var api: FakeKioskApi

    /** Whether the app's composition is there: false is an activity that finished (Back on Home, a
     *  swipe from Recents) while the process lives on with the session. */
    private var shown by mutableStateOf(true)

    /** A kiosk with its setup complete (a Time Clock station unless [stationType] says otherwise),
     *  its key [key] stored, and an admin signed in unless [signedIn] is false. The phone's NFC is
     *  [nfc] (none unless told otherwise). */
    private fun kiosk(
        stationType: String? = TIMECLOCK_STATION, key: String? = "k1", signedIn: Boolean = true,
        api: FakeKioskApi = FakeKioskApi(), nfc: NfcCards = FakeNfcCards(),
    ) {
        this.api = api
        val st = FakeStationApi().apply { peopleResult = { listOf(tina) } }
        c = testContainer(api = api, stationApi = st, nfc = nfc)
        runBlocking {
            c.identity.get()
            c.prefs.setSetupSelection(KioskSetupSelection(siteId = "s1", siteName = "Dock 4", siteRole = "other", stationType = stationType))
            c.prefs.setSetupState(SetupState.COMPLETE)
            if (key != null) c.stationKeys.put(key, ORIGIN)
            if (signedIn) c.auth.completePair(fakeSession(roles = listOf("admin"), maxRank = 60)) else c.auth.restore()
        }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { if (shown) KioskApp() } }
    }

    /** The app's composition ends, as when its activity finishes; the process and the session stay. */
    private fun leave() {
        compose.runOnUiThread { shown = false }
        compose.waitForIdle()
        compose.onAllNodesWithTag("tile-SETTINGS").fetchSemanticsNodes().let { assertTrue("Home is gone", it.isEmpty()) }
    }

    /** A new composition of the app over the same process: the activity opened again. The change
     *  is sent at once, so the next frame composes it. */
    private fun comeBack() {
        compose.runOnUiThread { shown = true; Snapshot.sendApplyNotifications() }
    }

    /** A launch after the process ended, with the setup [stationType] saved, the station key and a
     *  refresh cookie stored, and [server] answering `/auth/refresh` with a session (the one the
     *  cookie still holds). The rest of the portal is [api]. */
    private fun coldStart(server: MockWebServer, stationType: String?, api: FakeKioskApi) {
        this.api = api
        c = testContainer(api = api, stationApi = FakeStationApi().apply { peopleResult = { listOf(tina) } })
        val origin = server.url("/").toString().trimEnd('/')
        val login = "$origin/auth/login".toHttpUrl()
        runBlocking {
            c.environments.useApi(origin)
            c.identity.get()
            c.prefs.setSetupSelection(KioskSetupSelection(siteId = "s1", siteName = "Dock 4", siteRole = "other", stationType = stationType))
            c.prefs.setSetupState(SetupState.COMPLETE)
            c.stationKeys.put("k1", origin)
        }
        c.cookieJar.saveFromResponse(login, listOf(Cookie.parse(login, "ss_refresh=abc; Path=/auth")!!))
        c.start()
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskApp() } }
    }

    /** A portal that answers `/auth/refresh` with a session, and nothing else. */
    private fun refreshServer() = MockWebServer().apply {
        dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse =
                if (request.path == "/auth/refresh") sessionResponse() else MockResponse().setResponseCode(404)
        }
        start()
    }

    private fun waitForTag(tag: String) =
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty() }

    private fun waitForText(text: String) =
        compose.waitUntil(5_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }

    private fun waitForGone(tag: String) =
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(tag).fetchSemanticsNodes().isEmpty() }

    /** Signed in at the station, on Home. */
    private fun waitForHome() { waitForTag("tile-SETTINGS"); compose.waitForIdle() }

    /** Back on Welcome, signed out. */
    private fun waitForWelcome() {
        waitForText("Welcome!")
        compose.waitUntilIdlingMain { c.auth.state.value == AuthState.Anon }
        compose.onNodeWithText("Welcome!").assertIsDisplayed()
    }

    /** [ms] pass with the screen on: elapsedRealtime first, then the effects' clock, so a wait
     *  that ends sees the time already passed. */
    private fun awake(ms: Long) {
        ShadowSystemClock.advanceBy(Duration.ofMillis(ms))
        compose.mainClock.advanceTimeBy(ms)
    }

    /** The screen goes off for [ms] and comes back on: the activity stops, the phone sleeps (only
     *  elapsedRealtime moves; a `delay` stands still) and the activity starts again. */
    private fun screenOff(ms: Long) {
        compose.activityRule.scenario.moveToState(Lifecycle.State.CREATED)
        ShadowSystemClock.advanceBy(Duration.ofMillis(ms))
        compose.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
    }

    /** No sign-out lands within a second of real time; a return that fired would be done by then. */
    private fun assertStillSignedIn() {
        val signedOut = runCatching { compose.waitUntilIdlingMain(1_000) { c.auth.state.value !is AuthState.Authed } }.isSuccess
        assertFalse("signed out", signedOut)
        assertFalse("signOut" in api.calls)
    }

    /** A touch on Home's header, where it opens nothing, seen before the clock moves on. */
    private fun touchHome() {
        compose.onAllNodesWithText("What would you like to do?").onFirst().performTouchInput { click() }
        compose.waitForIdle()
    }

    /** A hardware key the way MainActivity.dispatchKeyEvent handles one: noted on the container,
     *  then passed on to the window, where with nothing focused nothing in the app sees it.
     *  MainActivityConfigTest pins that MainActivity does this for every key. */
    private fun hardwareKey(code: Int) {
        compose.runOnUiThread {
            for (action in listOf(KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP)) {
                val key = KeyEvent(action, code)
                c.noteKey(key)
                compose.activity.dispatchKeyEvent(key)
            }
        }
        compose.waitForIdle()
    }

    /** From Home: Tina's Rolodex page, then its Write NFC card dialog, with reader mode on. Her
     *  badge comes from the server's people list. */
    private fun openWriteNfcCard(nfc: FakeNfcCards) {
        val row = rolodexRow(tina.id, "Tina", "Turner")
        api.rolodexWorkersResult = { RolodexList("now", listOf(row)) }
        api.rolodexOptionsResult = { ROLODEX_OPTIONS }
        api.rolodexWorkerResult = { rolodexDetail(row) }
        api.people = { KioskPeopleSync("now", listOf(tina)) }
        compose.onNodeWithTag("tile-ROLODEX").performClick()
        waitForTag("rolodex-row-${tina.id}")
        compose.onNodeWithTag("rolodex-row-${tina.id}").performClick()
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithTag("worker-nfc").assertIsEnabled() }.isSuccess }
        compose.onNodeWithTag("worker-nfc").performClick()
        waitForTag("nfc-write-dialog")
        compose.waitUntilIdlingMain { nfc.reading }
        compose.waitForIdle()
    }

    /** [action] at 4 minutes keeps the person signed in at 5; 5 minutes after it, Welcome. */
    private fun restartsTheCount(action: () -> Unit) {
        awake(FOUR_MINUTES)
        action()
        awake(STATION_SIGNED_IN_RETURN_MS - FOUR_MINUTES + 1_000)
        assertStillSignedIn()                                              // 5 minutes in, but activity at 4
        awake(FOUR_MINUTES)
        waitForWelcome()
    }

    @Test fun fiveQuietMinutesSignOutAndShowWelcome() {
        kiosk()
        waitForHome()
        awake(FOUR_MINUTES)
        assertStillSignedIn()
        awake(STATION_SIGNED_IN_RETURN_MS - FOUR_MINUTES)
        waitForWelcome()
        assertTrue("logout" in api.calls)
        assertEquals(false, "issueStationKey" in api.calls)               // it already had one
        compose.onNodeWithText(KEY_MISSING_TEXT).assertDoesNotExist()
    }

    @Test fun aTouchRestartsTheCount() {
        kiosk()
        waitForHome()
        awake(FOUR_MINUTES)
        touchHome()
        awake(STATION_SIGNED_IN_RETURN_MS - FOUR_MINUTES + 1_000)
        assertStillSignedIn()                                              // 5 minutes in, but a touch at 4
        awake(FOUR_MINUTES)
        waitForWelcome()
    }

    @Test fun aScanRestartsTheCount() {
        kiosk()
        waitForHome()
        awake(FOUR_MINUTES)
        c.scanBus.publish(ScanEvent("BADGE-1", ScanSource.DATAWEDGE))
        compose.waitForIdle()
        awake(STATION_SIGNED_IN_RETURN_MS - FOUR_MINUTES + 1_000)
        assertStillSignedIn()
        awake(FOUR_MINUTES)
        waitForWelcome()
    }

    /** A hardware key (a reader typing as a keyboard) on Home, where nothing has focus: no screen
     *  sees it, but MainActivity notes every key, and that counts. */
    @Test fun aHardwareKeyWithNothingFocusedRestartsTheCount() {
        kiosk()
        waitForHome()
        restartsTheCount {
            assertTrue("nothing has focus", compose.onAllNodes(isFocused()).fetchSemanticsNodes().isEmpty())
            hardwareKey(KeyEvent.KEYCODE_A)
        }
    }

    /** The trigger read through the sled: a burst counts like a scan. */
    @Test fun aRfidBurstRestartsTheCount() {
        kiosk()
        val reader = c.rfidReader as FakeRfidReader
        val bursts = CopyOnWriteArrayList<List<String>>()
        c.scope.launch { c.rfid.bursts.collect { bursts += it } }
        c.rfid.start(); c.rfid.arm()
        waitForHome()
        runBlocking { c.rfid.connectNow() }
        compose.waitForIdle(); Thread.sleep(250); compose.waitForIdle()   // the controller's own scope
        restartsTheCount {
            reader.emitTrigger(TriggerEvent.PRESSED)
            compose.waitUntilIdlingMain { reader.inventoryRunning }
            reader.emitTag("100348")
            Thread.sleep(100)
            reader.emitTrigger(TriggerEvent.RELEASED)
            compose.waitUntilIdlingMain { bursts.isNotEmpty() }
            Thread.sleep(100); compose.waitForIdle()                          // the return's collector, on the main thread
        }
    }

    /** Typing on the system keyboard sends no touch or key the window sees: the Rolodex search
     *  counts what is typed into it. */
    @Test fun typingInTheRolodexSearchRestartsTheCount() {
        kiosk()
        waitForHome()
        compose.onNodeWithTag("tile-ROLODEX").performClick()
        waitForTag("rolodex-search")
        restartsTheCount {
            compose.onNodeWithTag("rolodex-search").performTextInput("Tina")
            compose.waitForIdle()
        }
    }

    /** The Write NFC card dialog takes cards straight from the NFC thread, never through the scan
     *  bus: a card held to the phone there counts. */
    @Test fun aCardInTheWriteNfcCardDialogRestartsTheCount() {
        val nfc = FakeNfcCards(NfcState.ON)
        kiosk(nfc = nfc)
        waitForHome()
        openWriteNfcCard(nfc)
        restartsTheCount {
            val card = FakeNfcCard()
            thread { nfc.tap(card) }.join()                                    // off the main thread, as the NFC thread hands it in
            compose.waitForIdle()
            assertEquals(1, card.written.size)
        }
    }

    /** The dialog is its own window, so the root never sees a touch on its buttons: they count. */
    @Test fun aButtonInTheWriteNfcCardDialogRestartsTheCount() {
        val nfc = FakeNfcCards(NfcState.ON)
        kiosk(nfc = nfc)
        waitForHome()
        openWriteNfcCard(nfc)
        restartsTheCount {
            compose.onNode(hasText("Cancel") and hasAnyAncestor(hasTestTag("nfc-write-dialog"))).performClick()
            waitForGone("nfc-write-dialog")
        }
    }

    /** Back closes the dialog from its own window, which MainActivity never sees: it counts. */
    @Test fun backInTheWriteNfcCardDialogRestartsTheCount() {
        val nfc = FakeNfcCards(NfcState.ON)
        kiosk(nfc = nfc)
        waitForHome()
        openWriteNfcCard(nfc)
        restartsTheCount {
            compose.runOnUiThread { (ShadowDialog.getLatestDialog() as ComponentDialog).onBackPressedDispatcher.onBackPressed() }
            waitForGone("nfc-write-dialog")
        }
    }

    /** Settings has a signed-out station's one-minute return around it: typed text restarts that
     *  count and is passed on to this one. */
    @Test fun typingInSettingsRestartsTheCount() {
        kiosk()
        waitForHome()
        compose.onAllNodesWithText(runBlocking { c.identity.get().name }).onFirst().performClick()
        waitForTag("kiosk-name")
        restartsTheCount {
            compose.onNodeWithTag("kiosk-name").performTextInput("x")
            compose.waitForIdle()
        }
    }

    /** The screen went off and the phone slept through the 5 minutes: waking it signs the person
     *  out at once, without the wait's clock moving, so no touch can restart the count first. */
    @Test fun aStationThatSleptThroughTheFiveMinutesSignsOutAsItWakes() {
        kiosk()
        waitForHome()
        awake(60_000)
        screenOff(4 * STATION_SIGNED_IN_RETURN_MS)
        val woke = compose.mainClock.currentTime
        waitForWelcome()
        assertTrue("signed out as it woke, not by the wait", compose.mainClock.currentTime - woke < 60_000)
        // ON_START and ON_RESUME both find it due: one return all the same.
        val twice = runCatching { compose.waitUntilIdlingMain(1_000) { api.calls.count { it == "logout" } > 1 } }.isSuccess
        assertFalse("returned twice", twice)
        assertTrue("logout" in api.calls)
    }

    /** The return starts with the wake-up itself, not on a frame after it: a touch that landed
     *  before that frame would restart the count inside the last person's session. */
    @Test fun itSignsOutAsItWakesBeforeAnyFrame() {
        kiosk()
        waitForHome()
        awake(60_000)
        compose.mainClock.autoAdvance = false                              // no frame from here
        screenOff(4 * STATION_SIGNED_IN_RETURN_MS)
        compose.waitUntilIdlingMain { c.auth.state.value == AuthState.Anon }
        compose.mainClock.autoAdvance = true
        waitForWelcome()
    }

    /** Woken before the 5 minutes are up: the time asleep counts, so the person is signed out 5
     *  minutes after signing in, not after 5 minutes of screen-on time. */
    @Test fun aStationWokenInTimeCountsTheTimeAsleep() {
        kiosk()
        waitForHome()
        awake(60_000)
        screenOff(120_000)                                                 // 3 minutes in
        assertStillSignedIn()
        awake(120_000 - 1_000)
        assertStillSignedIn()                                              // a second short of 5
        awake(1_000)
        waitForWelcome()
    }

    @Test fun itReturnsFromAnyScreen() {
        kiosk()
        waitForHome()
        compose.onNodeWithTag("tile-ROLODEX").performClick()
        waitForTag("rolodex-search")
        awake(STATION_SIGNED_IN_RETURN_MS)
        waitForWelcome()
        compose.onNodeWithTag("rolodex-search").assertDoesNotExist()

        // Signed in again, Settings › This Kiosk (the kiosk's name in the top bar). Signed out,
        // Settings would stay put for another minute: Welcome now means the return went Home.
        // The sign-out's clean-up ends first: no one signs in again within it, and its touch hold
        // would come back for the instant sign-in below.
        compose.waitUntilIdlingMain { c.stationReturnsUnderWay.value == 0 }
        c.auth.completePair(fakeSession(roles = listOf("admin"), maxRank = 60))
        waitForHome()
        compose.onAllNodesWithText(runBlocking { c.identity.get().name }).onFirst().performClick()
        waitForTag("kiosk-name")
        awake(STATION_SIGNED_IN_RETURN_MS)
        waitForWelcome()
        compose.onNodeWithTag("kiosk-name").assertDoesNotExist()
    }

    @Test fun aMissingKeyIsFetchedFirst() {
        kiosk(key = null)
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        waitForWelcome()
        assertEquals("station-key-1", c.stationKeys.get(ORIGIN))
        assertTrue(api.calls.indexOf("issueStationKey") in 0 until api.calls.indexOf("logout"))
        compose.onNodeWithText(KEY_MISSING_TEXT).assertDoesNotExist()
    }

    /** Offline or refused: the person is signed out anyway, and Welcome waits for its key. */
    @Test fun aKeyThatCantBeHadStillSignsOut() {
        kiosk(key = null)
        api.issueStationKeyResult = { throw ApiError(409, "kiosk_not_registered") }
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        waitForWelcome()
        waitForText(KEY_MISSING_TEXT)
        assertTrue("logout" in api.calls)
        assertNull(c.stationKeys.get(ORIGIN))
    }

    /** The sign-out runs to the end, even when a touch restarts the count while it is under way. */
    @Test fun theReturnFinishesSigningOut() {
        val held = HeldSignOutApi()
        kiosk(api = held)
        val login = "$ORIGIN/auth/login".toHttpUrl()
        c.cookieJar.saveFromResponse(login, listOf(Cookie.parse(login, "ss_refresh=abc; Path=/auth")!!))
        assertTrue(runBlocking { c.rolodexCache.write("[]") })
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        compose.waitUntilIdlingMain { "signOut" in held.calls }
        compose.waitForIdle()
        touchHome()
        held.release.complete(Unit)
        waitForWelcome()
        compose.waitUntilIdlingMain {
            c.cookieJar.loadForRequest("$ORIGIN/auth/refresh".toHttpUrl()).isEmpty() &&
                runBlocking { c.db.meta().get(ROLODEX_META_KEY) } == null
        }
        assertTrue("logout" in held.calls)
    }

    /** The Time Clock tile's work while the return is fetching the key waits for it, then finds
     *  nobody signed in: one key, one sign-out. */
    @Test fun theTimeClockTileWaitsForTheReturn() {
        val held = HeldIssueApi()
        kiosk(key = null, api = held)
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        compose.waitUntilIdlingMain { held.tries.get() == 1 }              // the return asked for the key
        val tile = c.scope.async { c.startTimeclock() }
        Thread.sleep(300)
        assertEquals("the tile waits for the return", 1, held.tries.get())
        held.release.complete(Unit)
        waitForWelcome()
        compose.waitUntilIdlingMain { tile.isCompleted }
        runBlocking { tile.await() }                                       // done, and no error
        assertEquals(1, held.tries.get())
        assertEquals("station-key-1", c.stationKeys.get(ORIGIN))
        assertEquals(1, held.calls.count { it == "logout" })
    }

    /** While the return signs the person out, a touch reaches nothing on the screen (nothing is
     *  shown for it): the Rolodex tile doesn't open the Rolodex. */
    @Test fun aTouchWhileTheReturnRunsReachesNothing() {
        val held = HeldSignOutApi()
        kiosk(api = held)
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        compose.waitUntilIdlingMain { "signOut" in held.calls }
        assertTrue(c.stationReturnsUnderWay.value > 0)
        compose.onNodeWithTag("tile-ROLODEX").performClick()
        val opened = runCatching { compose.waitUntil(1_000) { compose.onAllNodesWithTag("rolodex-search").fetchSemanticsNodes().isNotEmpty() } }.isSuccess
        assertFalse("the tap reached the tile", opened)
        assertTrue(c.auth.state.value is AuthState.Authed)                  // still signing out
        held.release.complete(Unit)
        waitForWelcome()
        compose.waitUntilIdlingMain { c.stationReturnsUnderWay.value == 0 }
    }

    /** A sign-out that fails is logged and tried again, and the station still ends on Welcome. */
    @Test fun aSignOutThatFailsIsTriedAgain() {
        ShadowLog.clear()
        val failing = SignOutFailsOnceApi()
        kiosk(api = failing)
        c.stationReturnRetryMs = 100
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        waitForWelcome()
        assertEquals(2, failing.calls.count { it == "signOut" })
        assertEquals(1, failing.calls.count { it == "logout" })
        assertTrue(ShadowLog.getLogsForTag(STATION_RETURN_LOG_TAG).any { it.type == Log.WARN && it.throwable is IOException })
    }

    /** An attempt that fails lets the touches go at once: until the next try, the person can use
     *  the station. Signed out another way meanwhile, the return has nobody left to sign out. */
    @Test fun theHoldEndsWithAnAttemptThatFails() {
        val failing = SignOutFailsOnceApi()
        kiosk(api = failing)
        c.stationReturnRetryMs = 600_000                                   // no second try in this test
        waitForHome()
        awake(STATION_SIGNED_IN_RETURN_MS)
        compose.waitUntilIdlingMain { "signOut" in failing.calls && c.stationReturnsUnderWay.value == 0 }
        assertTrue(c.auth.state.value is AuthState.Authed)
        compose.onNodeWithTag("tile-ROLODEX").performClick()                // touches reach the screen again
        waitForTag("rolodex-search")
        c.scope.launch { c.logout() }                                      // Sign out, by hand (off the main thread)
        waitForWelcome()
        assertEquals(2, failing.calls.count { it == "signOut" })
    }

    /** The app's composition ended while someone was signed in (the activity finished) and the
     *  process kept the session: the count lives on with it. Opened again past the 5 minutes, the
     *  station signs out at once, not 5 fresh minutes later. */
    @Test fun aStationOpenedAgainPastTheFiveMinutesSignsOutAtOnce() {
        kiosk()
        waitForHome()
        awake(FOUR_MINUTES)
        leave()
        awake(2 * 60_000)                                                  // 6 minutes since the sign-in
        val back = compose.mainClock.currentTime
        comeBack()
        waitForWelcome()
        assertTrue("signed out as it came back, not by a new wait", compose.mainClock.currentTime - back < 60_000)
        assertTrue("logout" in api.calls)
    }

    /** Opened again past due, the return starts in the new composition's first frame, before the
     *  station type has loaded, so no touch on the Home that frame shows restarts the count. */
    @Test fun aStationOpenedAgainPastDueSignsOutInItsFirstFrame() {
        kiosk()
        waitForHome()
        awake(FOUR_MINUTES)
        leave()
        awake(2 * 60_000)
        compose.mainClock.autoAdvance = false
        comeBack()
        compose.mainClock.advanceTimeByFrame()                             // the first frame, and no other
        compose.waitUntilIdlingMain { c.auth.state.value == AuthState.Anon }
        compose.mainClock.autoAdvance = true
        waitForWelcome()
    }

    /** Opened again within the 5 minutes: the count goes on from the last activity before, not
     *  from the new composition. */
    @Test fun aStationOpenedAgainInTimeCountsOnFromBefore() {
        kiosk()
        waitForHome()
        awake(2 * 60_000)
        leave()
        awake(60_000)                                                      // 3 minutes in
        comeBack()
        waitForHome()
        awake(2 * 60_000 - 1_000)
        assertStillSignedIn()                                              // a second short of 5
        awake(1_000)
        waitForWelcome()
    }

    /** Set up again as a regular kiosk while signed in: the count lets the person go, so opening
     *  the app again later signs nobody out. */
    @Test fun aStationSetUpAsARegularKioskStopsCounting() {
        kiosk()
        waitForHome()
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection(siteId = "s1", siteName = "Dock 4", siteRole = "other", stationType = null)) }
        compose.waitUntil(5_000) { compose.onAllNodesWithTag("tile-TIMECLOCK_STATION").fetchSemanticsNodes().isEmpty() }
        compose.waitForIdle()
        leave()
        awake(2 * STATION_SIGNED_IN_RETURN_MS)
        comeBack()
        waitForHome()
        assertStillSignedIn()
        assertFalse("logout" in api.calls)
    }

    /** The process ended while someone was signed in (a crash, an update or a reboot overnight,
     *  the phone short of memory), so the 5-minute count ended with it. The next launch finds the
     *  refresh cookie: a Time Clock station never adopts that session. It is signed out before
     *  anything shows it (auth stays Loading meanwhile) and the station rests on Welcome. */
    @Test fun aColdStartAtAStationSignsTheRestoredSessionOut() {
        val server = refreshServer()
        try {
            val held = HeldSignOutApi()
            coldStart(server, TIMECLOCK_STATION, held)
            compose.waitUntilIdlingMain { "signOut" in held.calls }
            assertEquals(AuthState.Loading, c.auth.state.value)            // never signed in on screen
            compose.onNodeWithTag("tile-SETTINGS").assertDoesNotExist()
            held.release.complete(Unit)
            waitForWelcome()
            assertTrue("logout" in held.calls)
            assertEquals(false, "issueStationKey" in held.calls)          // it already had one
            val origin = server.url("/").toString().trimEnd('/')
            compose.waitUntilIdlingMain { c.cookieJar.loadForRequest("$origin/auth/refresh".toHttpUrl()).isEmpty() }
        } finally {
            server.shutdown()
        }
    }

    /** The launch's sign-out fails: the session is dropped on the phone all the same (its cookie
     *  goes), the failure is logged, and the station rests on Welcome. */
    @Test fun aColdStartWhoseSignOutFailsStillDropsTheSession() {
        ShadowLog.clear()
        val server = refreshServer()
        try {
            coldStart(server, TIMECLOCK_STATION, SignOutFailsOnceApi())
            waitForWelcome()
            assertFalse("logout" in api.calls)                             // the sign-out never got that far
            val origin = server.url("/").toString().trimEnd('/')
            assertTrue(c.cookieJar.loadForRequest("$origin/auth/refresh".toHttpUrl()).isEmpty())
            assertTrue(ShadowLog.getLogsForTag(STATION_RETURN_LOG_TAG).any { it.type == Log.WARN && it.throwable is IOException })
        } finally {
            server.shutdown()
        }
    }

    /** A regular kiosk still adopts the session its cookie holds at launch. */
    @Test fun aColdStartOnARegularKioskKeepsTheSession() {
        val server = refreshServer()
        try {
            coldStart(server, stationType = null, api = FakeKioskApi())
            waitForHome()
            assertTrue(c.auth.state.value is AuthState.Authed)
            assertStillSignedIn()
            assertFalse("logout" in api.calls)
        } finally {
            server.shutdown()
        }
    }

    @Test fun aRegularKioskNeverReturns() {
        kiosk(stationType = null, key = null)
        waitForHome()
        awake(2 * STATION_SIGNED_IN_RETURN_MS)
        assertStillSignedIn()
        screenOff(2 * STATION_SIGNED_IN_RETURN_MS)                         // nor as it wakes
        assertStillSignedIn()
        assertFalse("logout" in api.calls)
        compose.onNodeWithTag("tile-SETTINGS").assertIsDisplayed()
    }

    /** A regular kiosk that still holds a station key (Reset app or the portal's Clear Setup leave
     *  one behind) is no station: nobody there is signed out for being quiet. */
    @Test fun aRegularKioskWithALeftoverStationKeyNeverReturns() {
        kiosk(stationType = null, key = "k1")
        waitForHome()
        awake(2 * STATION_SIGNED_IN_RETURN_MS)
        assertStillSignedIn()
        screenOff(2 * STATION_SIGNED_IN_RETURN_MS)                         // nor as it wakes
        assertStillSignedIn()
        assertFalse("logout" in api.calls)
        compose.onNodeWithTag("tile-SETTINGS").assertIsDisplayed()
    }

    @Test fun aSignedOutStationIsLeftToTheOneMinuteReturn() {
        kiosk(signedIn = false)
        waitForText("Welcome!")
        awake(2 * STATION_SIGNED_IN_RETURN_MS)
        screenOff(2 * STATION_SIGNED_IN_RETURN_MS)
        compose.waitForIdle()
        assertEquals(AuthState.Anon, c.auth.state.value)
        assertFalse("signOut" in api.calls)
        assertFalse("logout" in api.calls)
        compose.onNodeWithText("Welcome!").assertIsDisplayed()
    }
}
