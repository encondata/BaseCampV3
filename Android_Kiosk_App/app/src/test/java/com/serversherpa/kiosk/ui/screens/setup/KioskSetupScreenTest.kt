package com.serversherpa.kiosk.ui.screens.setup

import android.os.Looper
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.text.TextLayoutResult
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.serversherpa.kiosk.AppContainer
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.NativeFontsSettled
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.setup.SetupState
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.config.KioskConfig
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.Routes
import com.serversherpa.kiosk.ui.guards.rememberIsTimeclockStation
import com.serversherpa.kiosk.ui.theme.KioskTheme
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.RuleChain
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w360dp-h800dp")
class KioskSetupScreenTest {
    private val compose = createComposeRule()
    @get:Rule val rules: RuleChain = RuleChain.outerRule(NativeFontsSettled()).around(compose)

    @Test fun summaryWhenSetUp() {
        val c = testContainer()
        runBlocking {
            c.prefs.setSetupState(SetupState.COMPLETE)
            c.prefs.setSetupSelection(KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", "pre_stage", "Pre-stage"))
        }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { KioskSetupScreen(rememberNavController()) } } }
        compose.onNodeWithText("Move A", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Change setup").assertIsDisplayed()
        compose.onNodeWithText("No move data on this kiosk yet.").assertIsDisplayed()
    }

    @Test fun clearNoticeBannerShowsUntilDismissed() {
        val c = testContainer()
        runBlocking { c.prefs.applySetupClear("c1") }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { KioskSetupScreen(rememberNavController()) } } }
        compose.onNodeWithText("An administrator cleared this kiosk's setup. Run Kiosk Setup to continue.").assertIsDisplayed()
        runBlocking { c.prefs.dismissSetupClearNotice() }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("An administrator cleared", substring = true).fetchSemanticsNodes().isEmpty() }
    }

    @Test fun noBannerWithoutAClearNotice() {
        val c = testContainer()
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { KioskSetupScreen(rememberNavController()) } } }
        compose.onNodeWithText("Kiosk setup").assertIsDisplayed()
        compose.onNodeWithText("An administrator cleared", substring = true).assertDoesNotExist()
    }

    // ── Clear setup ─────────────────────────────────────────────────

    private val regular = KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", "pre_stage", "Pre-stage")
    private val timeClock = KioskSetupSelection(siteId = "s", siteName = "Dock 4", siteRole = "other", stationType = TIMECLOCK_STATION)

    private fun saveSetup(c: AppContainer, selection: KioskSetupSelection) = runBlocking {
        c.prefs.setSetupSelection(selection)
        c.prefs.setSetupState(SetupState.COMPLETE)
    }

    /** The nav controller of the last [show]. */
    private lateinit var nav: NavHostController
    /** What [rememberIsTimeclockStation] reads in the last [show]. */
    @Volatile private var station: Boolean? = null

    /** Kiosk Setup and Home in a NavHost, opened on Kiosk Setup. */
    private fun show(c: AppContainer) {
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    station = rememberIsTimeclockStation(c).value
                    NavHost(nav, startDestination = Routes.SETUP) {
                        composable(Routes.SETUP) { KioskSetupScreen(nav) }
                        composable(Routes.HOME) { Text("HOME SCREEN") }
                    }
                }
            }
        }
    }

    private fun waitForText(text: String, substring: Boolean = false) =
        compose.waitUntil(5_000) { compose.onAllNodesWithText(text, substring = substring).fetchSemanticsNodes().isNotEmpty() }

    /** The dialog's own button, not the summary's of the same name. */
    private fun inDialog(text: String) = compose.onNode(hasText(text) and hasAnyAncestor(isDialog()))

    private val summaryButtons = listOf("Change setup", "Clear setup", "Go to home")

    @Test fun clearSetupShowsOnBothSummaries() {
        val c = testContainer()
        saveSetup(c, regular)
        show(c)
        waitForText("This kiosk is set up for", substring = true)
        for (label in summaryButtons) compose.onNodeWithText(label).assertIsDisplayed()
        saveSetup(c, timeClock)
        waitForText("This kiosk is a Time Clock station", substring = true)
        for (label in summaryButtons) compose.onNodeWithText(label).assertIsDisplayed()
    }

    /** Real fonts (native graphics), so the words are measured: on the 360 dp MC2200 each of the
     *  summary's buttons sits inside the screen with its words on one line (they wrap as a row). */
    @Test
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    fun summaryButtonsFit360dp() {
        val c = testContainer()
        saveSetup(c, regular)
        show(c)
        waitForText("Clear setup")
        val screen = compose.onRoot().fetchSemanticsNode().boundsInRoot
        for (label in summaryButtons) {
            val button = compose.onNodeWithText(label).assertIsDisplayed().fetchSemanticsNode().boundsInRoot
            assertTrue("$label sits off-screen at $button", button.left >= screen.left && button.right <= screen.right)
            val layouts = mutableListOf<TextLayoutResult>()
            compose.onNodeWithText(label, useUnmergedTree = true).fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action?.invoke(layouts)
            assertEquals("$label wraps", 1, layouts.single().lineCount)
        }
    }

    @Test fun clearSetupAsksFirstAndCancelKeepsTheSetup() {
        val api = FakeKioskApi().apply { clearSetupResult = { } }
        val c = testContainer(api = api)
        saveSetup(c, regular)
        show(c)
        waitForText("Clear setup")
        compose.onNodeWithText("Clear setup").performClick()
        compose.onNodeWithText("Clear setup?").assertIsDisplayed()
        compose.onNodeWithText(
            "This kiosk goes back to not set up: its move, site and scan type are cleared, and a Time Clock station stops being one. Unsent scans, your sign-in and fingerprint sign-in stay.",
        ).assertIsDisplayed()
        inDialog("Clear setup").assertIsDisplayed()
        inDialog("Cancel").performClick()
        compose.onNodeWithText("Clear setup?").assertDoesNotExist()
        compose.onNodeWithText("This kiosk is set up for", substring = true).assertIsDisplayed()
        assertFalse("clearSetup" in api.calls)
        assertEquals(SetupState.COMPLETE, runBlocking { c.prefs.setupState.first() })
        assertEquals(Routes.SETUP, nav.currentDestination?.route)
    }

    @Test fun clearSetupGoesHome() {
        val api = FakeKioskApi().apply { clearSetupResult = { } }
        val c = testContainer(api = api)
        val origin = runBlocking { KioskConfig.originOf(c.config.apiUrlNow())!! }
        saveSetup(c, timeClock)
        c.stationKeys.put("k1", origin)
        show(c)
        compose.waitUntil(5_000) { station == true }
        waitForText("Clear setup")
        compose.onNodeWithText("Clear setup").performClick()
        inDialog("Clear setup").performClick()
        waitForText("HOME SCREEN")
        assertEquals(Routes.HOME, nav.currentDestination?.route)
        assertEquals(listOf(runBlocking { c.identity.get().serial }), api.clearSetups)
        compose.waitUntil(5_000) { station == false }                     // no longer a Time Clock station
        assertNull(runBlocking { c.prefs.setupSelection.first() })
        assertEquals(SetupState.INCOMPLETE, runBlocking { c.prefs.setupState.first() })
        assertNull(c.stationKeys.get(origin))
    }

    /** Frame by frame from the confirm until Kiosk Setup has left the screen: every frame that
     *  shows it shows its summary, never the wizard's first step. Not while the phone clears,
     *  and not while the NavHost's crossfade (700 ms) still draws the leaving screen. */
    @Test fun clearSetupHoldsTheSummaryAllTheWayHome() {
        val api = FakeKioskApi().apply { clearSetupResult = { } }
        val c = testContainer(api = api)
        saveSetup(c, regular)
        show(c)
        waitForText("Clear setup")
        compose.onNodeWithText("Clear setup").performClick()
        waitForText("Clear setup?")
        compose.mainClock.autoAdvance = false
        inDialog("Clear setup").performClick()
        fun shows(text: String, substring: Boolean = false) = compose.onAllNodesWithText(text, substring = substring).fetchSemanticsNodes().isNotEmpty()
        val deadline = System.currentTimeMillis() + 10_000
        var frames = 0
        var crossfading = 0
        while (shows("Kiosk setup") || !shows("HOME SCREEN")) {
            assertTrue("still on Kiosk Setup after $frames frames", System.currentTimeMillis() < deadline)
            shadowOf(Looper.getMainLooper()).idle()                       // the clear's steps resume here
            compose.mainClock.advanceTimeByFrame(); frames++
            assertFalse("the wizard showed on frame $frames", shows("What is this kiosk?"))
            if (shows("Kiosk setup")) assertTrue("the summary went on frame $frames", shows("This kiosk is set up for", substring = true))
            if (shows("Kiosk setup") && shows("HOME SCREEN")) crossfading++
        }
        compose.mainClock.autoAdvance = true
        assertTrue("the crossfade was stepped through", crossfading > 10)
        assertEquals(Routes.HOME, nav.currentDestination?.route)
        assertEquals(1, api.clearSetups.size)
        assertFalse("setupOptions" in api.calls)                           // no wizard load behind the trip Home
    }

    @Test fun clearSetupErrorShowsAndKeepsTheSummary() {
        val api = FakeKioskApi().apply { clearSetupResult = { throw ApiError(500, "unknown_error") } }
        val c = testContainer(api = api)
        saveSetup(c, regular)
        show(c)
        waitForText("Clear setup")
        compose.onNodeWithText("Clear setup").performClick()
        inDialog("Clear setup").performClick()
        waitForText("Couldn't clear the kiosk setup (unknown_error). Try again.")
        compose.onNodeWithText("This kiosk is set up for", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Clear setup").assertIsEnabled()            // and can be tried again
        assertEquals(1, api.clearSetups.size)
        assertEquals(regular, runBlocking { c.prefs.setupSelection.first() })
        assertEquals(SetupState.COMPLETE, runBlocking { c.prefs.setupState.first() })
        assertEquals(Routes.SETUP, nav.currentDestination?.route)
    }
}
