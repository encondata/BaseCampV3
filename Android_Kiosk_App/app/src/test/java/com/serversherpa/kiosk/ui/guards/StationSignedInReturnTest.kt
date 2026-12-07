package com.serversherpa.kiosk.ui.guards

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.click
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performKeyInput
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.pressKey
import androidx.lifecycle.Lifecycle
import com.serversherpa.kiosk.AppContainer
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.setup.SetupState
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.FakeStationApi
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.data.db.ROLODEX_META_KEY
import com.serversherpa.kiosk.data.fakeSession
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.input.ScanEvent
import com.serversherpa.kiosk.input.ScanSource
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.KioskApp
import com.serversherpa.kiosk.ui.screens.timeclock.screens.KEY_MISSING_TEXT
import com.serversherpa.kiosk.waitUntilIdlingMain
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import okhttp3.Cookie
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowSystemClock
import java.time.Duration

/**
 * A signed-in Time Clock station through [KioskApp]: 5 minutes with no touch, key or scan signs
 * the person out and lands on Welcome, from any screen, even when the station key can't be had,
 * and the minutes with the screen off count. A regular kiosk, and a signed-out station, are left
 * alone.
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

    private lateinit var c: AppContainer
    private lateinit var api: FakeKioskApi

    /** A kiosk with its setup complete (a Time Clock station unless [stationType] says otherwise),
     *  its key [key] stored, and an admin signed in unless [signedIn] is false. */
    private fun kiosk(
        stationType: String? = TIMECLOCK_STATION, key: String? = "k1", signedIn: Boolean = true,
        api: FakeKioskApi = FakeKioskApi(),
    ) {
        this.api = api
        val st = FakeStationApi().apply { peopleResult = { listOf(tina) } }
        c = testContainer(api = api, stationApi = st)
        runBlocking {
            c.identity.get()
            c.prefs.setSetupSelection(KioskSetupSelection(siteId = "s1", siteName = "Dock 4", siteRole = "other", stationType = stationType))
            c.prefs.setSetupState(SetupState.COMPLETE)
            if (key != null) c.stationKeys.put(key, ORIGIN)
            if (signedIn) c.auth.completePair(fakeSession(roles = listOf("admin"), maxRank = 60)) else c.auth.restore()
        }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskApp() } }
    }

    private fun waitForTag(tag: String) =
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty() }

    private fun waitForText(text: String) =
        compose.waitUntil(5_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }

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

    /** A hardware key (a reader typing as a keyboard) passes the app's root on its way to the
     *  focused element. A tile holds keyboard focus here, so no touch is involved. */
    @Test fun aHardwareKeyRestartsTheCount() {
        kiosk()
        waitForHome()
        awake(FOUR_MINUTES)
        val tile = compose.onNodeWithTag("tile-ROLODEX")
        tile.performSemanticsAction(SemanticsActions.RequestFocus)
        tile.performKeyInput { pressKey(Key.A) }
        compose.waitForIdle()
        awake(STATION_SIGNED_IN_RETURN_MS - FOUR_MINUTES + 1_000)
        assertStillSignedIn()
        awake(FOUR_MINUTES)
        waitForWelcome()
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
