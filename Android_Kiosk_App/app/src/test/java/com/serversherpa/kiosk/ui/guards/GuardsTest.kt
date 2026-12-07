package com.serversherpa.kiosk.ui.guards

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.click
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.features.FeatureId
import com.serversherpa.kiosk.core.features.feature
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.setup.SetupState
import com.serversherpa.kiosk.data.fakeSession
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.Routes
import com.serversherpa.kiosk.ui.theme.KioskTheme
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class GuardsTest {
    @get:Rule val compose = createComposeRule()

    @Test fun mustChangePasswordShowsTheNotice() {
        val c = testContainer()
        c.auth.completePair(fakeSession(mustChange = true))
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { KioskGuard(rememberNavController()) { Text("secret") } } }
        }
        compose.onNodeWithText("Your password needs to be changed before you can use a kiosk.", substring = true).assertIsDisplayed()
    }

    @Test fun setupGateShowsContentWhenCompleteOrDevMode() {
        val c = testContainer()
        c.auth.completePair(fakeSession())
        runBlocking { c.prefs.setSetupState(SetupState.COMPLETE) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { SetupGate(feature(FeatureId.SCAN), rememberNavController()) { Text("scanning") } } }
        }
        compose.onNodeWithText("scanning").assertIsDisplayed()
    }

    /** A Clear Setup moves the person to Setup while the gated screen is still composed:
     *  its gate must not bounce them Home off Kiosk Setup. */
    @Test fun setupGateLeavesAKioskThatIsAlreadyOnSetupThere() {
        val c = testContainer()
        c.auth.completePair(fakeSession())
        runBlocking { c.prefs.setSetupState(SetupState.INCOMPLETE) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    val nav = rememberNavController()
                    NavHost(nav, startDestination = Routes.SETUP) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.SETUP) { Column { Text("setup page"); SetupGate(feature(FeatureId.SCAN), nav) { Text("scanning") } } }
                    }
                }
            }
        }
        compose.waitForIdle()
        compose.onNodeWithText("setup page").assertIsDisplayed()
        compose.onNodeWithText("home page").assertDoesNotExist()
    }

    @Test fun setupGateSendsAnUnsetKioskHome() {
        val c = testContainer()
        c.auth.completePair(fakeSession())
        runBlocking { c.prefs.setSetupState(SetupState.INCOMPLETE) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    val nav = rememberNavController()
                    NavHost(nav, startDestination = Routes.SCAN) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.SCAN) { SetupGate(feature(FeatureId.SCAN), nav) { Text("scanning") } }
                    }
                }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("home page").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("scanning").assertDoesNotExist()
    }

    /** Belt and braces for Clear Setup: a gated screen whose setup was just cleared (the
     *  notice is up) sends the person to Kiosk Setup, popping itself, never Home. */
    @Test fun setupGateSendsAClearedKioskToSetupNotHome() {
        val c = testContainer()
        c.auth.completePair(fakeSession())
        runBlocking { c.prefs.applySetupClear("c1") }   // INCOMPLETE, notice up
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    NavHost(nav, startDestination = Routes.HOME) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.SETUP) { Text("setup page") }
                        composable(Routes.SCAN) { SetupGate(feature(FeatureId.SCAN), nav) { Text("scanning") } }
                    }
                }
            }
        }
        compose.runOnIdle { nav.navigate(Routes.SCAN) }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("setup page").fetchSemanticsNodes().isNotEmpty() }
        compose.waitForIdle()
        assertEquals(Routes.SETUP, nav.currentDestination?.route)
        assertEquals(Routes.HOME, nav.previousBackStackEntry?.destination?.route)   // Scan popped: Back goes Home
        compose.onNodeWithText("scanning").assertDoesNotExist()
    }

    // ── SetupGate at a Time Clock station ──

    /** A Time Clock station with its setup complete, on Home, with Scanning, RFID Enroll, Label
     *  Printing and Asset Lookup behind SetupGate. Each screen adds its route to [opened] once it
     *  shows, so a screen that showed before going back Home is caught. */
    private fun stationGates(opened: MutableSet<String>): () -> NavHostController {
        val c = testContainer()
        c.auth.completePair(fakeSession())
        runBlocking {
            c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION))
            c.prefs.setSetupState(SetupState.COMPLETE)
        }
        val gated = listOf(Routes.SCAN to FeatureId.SCAN, Routes.ENROLL to FeatureId.ENROLL, Routes.LABELS_PRINT to FeatureId.LABELS, Routes.LOOKUP to FeatureId.LOOKUP)
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    // The same flow the gate reads: once it shows, the station type has loaded.
                    val armed by remember { c.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
                        .collectAsState(initial = false)
                    Column {
                        if (armed) Text("station armed")
                        NavHost(nav, startDestination = Routes.HOME) {
                            composable(Routes.HOME) { Text("home page") }
                            for ((route, id) in gated) composable(route) {
                                SetupGate(feature(id), nav) { SideEffect { opened += route }; Text("$route page") }
                            }
                        }
                    }
                }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("station armed").fetchSemanticsNodes().isNotEmpty() }
        return { nav }
    }

    @Test fun aStationBouncesScanningEnrollAndLabelsHome() {
        val opened = mutableSetOf<String>()
        val nav = stationGates(opened)
        for (route in listOf(Routes.SCAN, Routes.ENROLL, Routes.LABELS_PRINT)) {
            compose.runOnIdle { nav().navigate(route) }
            compose.waitUntil(5_000) { nav().currentDestination?.route == Routes.HOME }
            compose.waitForIdle()
            assertEquals(Routes.HOME, nav().currentDestination?.route)
            assertEquals(null, nav().previousBackStackEntry)                   // the screen is popped: Back leaves Home
        }
        assertEquals(emptySet<String>(), opened)                              // none showed, not even for a frame
        compose.onNodeWithText("home page").assertIsDisplayed()
    }

    @Test fun aStationOpensAssetLookup() {
        val opened = mutableSetOf<String>()
        val nav = stationGates(opened)
        compose.runOnIdle { nav().navigate(Routes.LOOKUP) }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("${Routes.LOOKUP} page").fetchSemanticsNodes().isNotEmpty() }
        compose.waitForIdle()
        assertEquals(Routes.LOOKUP, nav().currentDestination?.route)
        assertEquals(setOf(Routes.LOOKUP), opened)
    }

    // ── StationIdleReturn (a signed-out Time Clock station) ──

    @Test fun stationIdleReturnHoldsWhilePausedAndRestartsAfter() {
        val c = testContainer()
        runBlocking {
            c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION))
            c.auth.restore()
        }
        var paused by mutableStateOf(true)
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    // The same flow the guard reads: once it shows, the guard is armed.
                    val armed by remember { c.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
                        .collectAsState(initial = false)
                    NavHost(nav, startDestination = Routes.LOGIN) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.LOGIN) {
                            StationIdleReturn(nav, paused = paused) {
                                Text("sign-in page")
                                if (armed) Text("station armed")
                            }
                        }
                    }
                }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("station armed").fetchSemanticsNodes().isNotEmpty() }
        compose.mainClock.advanceTimeBy(120_000)
        compose.onNodeWithText("sign-in page").assertIsDisplayed()
        assertEquals(Routes.LOGIN, nav.currentDestination?.route)
        paused = false
        compose.waitForIdle()
        compose.mainClock.advanceTimeBy(TIMECLOCK_RETURN_MS - 1_000)
        assertEquals(Routes.LOGIN, nav.currentDestination?.route)          // counted from the end of the pause
        compose.mainClock.advanceTimeBy(2_000)
        compose.waitUntil(5_000) { compose.onAllNodesWithText("home page").fetchSemanticsNodes().isNotEmpty() }
        assertEquals(Routes.HOME, nav.currentDestination?.route)
    }

    /** [paused] reaches the guard by recomposition: [isPaused] is read again as the delay ends, so a
     *  print that turned "checking" in that gap still holds the return; [onLeave] runs, still on
     *  the sign-in page, as the return does leave. */
    @Test fun stationIdleReturnRechecksThePauseAtTheEndAndRunsOnLeaveBeforeNavigating() {
        val c = testContainer()
        runBlocking {
            c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION))
            c.auth.restore()
        }
        var checking = true                                                 // the page's state, ahead of the recomposed `paused`
        var leftFrom: String? = null
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    val armed by remember { c.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
                        .collectAsState(initial = false)
                    NavHost(nav, startDestination = Routes.LOGIN) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.LOGIN) {
                            StationIdleReturn(nav, isPaused = { checking }, onLeave = { leftFrom = nav.currentDestination?.route }) {
                                Text("sign-in page")
                                if (armed) Text("station armed")
                            }
                        }
                    }
                }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("station armed").fetchSemanticsNodes().isNotEmpty() }
        compose.mainClock.advanceTimeBy(TIMECLOCK_RETURN_MS + 5_000)
        assertEquals(Routes.LOGIN, nav.currentDestination?.route)          // the delay ended, the check held it
        assertEquals(null, leftFrom)
        checking = false
        compose.onNodeWithText("sign-in page").performTouchInput { click() }   // a touch restarts the count
        compose.waitForIdle()
        compose.mainClock.advanceTimeBy(TIMECLOCK_RETURN_MS + 1_000)
        compose.waitUntil(5_000) { compose.onAllNodesWithText("home page").fetchSemanticsNodes().isNotEmpty() }
        assertEquals(Routes.LOGIN, leftFrom)                                // closed before the page was left
        assertEquals(Routes.HOME, nav.currentDestination?.route)
    }

    /** A pause that came and went between two frames never recomposes, so nothing restarts the
     *  effect: the guard counts again by itself and the return still happens. */
    @Test fun stationIdleReturnCountsAgainWhenAPauseEndedWithoutRecomposing() {
        val c = testContainer()
        runBlocking {
            c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION))
            c.auth.restore()
        }
        var checking = true                                                 // true at the first deadline, false after, never composed
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    val armed by remember { c.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
                        .collectAsState(initial = false)
                    NavHost(nav, startDestination = Routes.LOGIN) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.LOGIN) {
                            StationIdleReturn(nav, isPaused = { checking.also { checking = false } }) {
                                Text("sign-in page")
                                if (armed) Text("station armed")
                            }
                        }
                    }
                }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("station armed").fetchSemanticsNodes().isNotEmpty() }
        compose.mainClock.advanceTimeBy(TIMECLOCK_RETURN_MS + 1_000)
        assertEquals(Routes.LOGIN, nav.currentDestination?.route)          // held at the first deadline
        compose.mainClock.advanceTimeBy(TIMECLOCK_RETURN_MS)               // no recomposition, no touch
        compose.waitUntil(5_000) { compose.onAllNodesWithText("home page").fetchSemanticsNodes().isNotEmpty() }
        assertEquals(Routes.HOME, nav.currentDestination?.route)
    }

    // ── AdminGate (the Rolodex route) ──

    private fun adminGateOn(c: com.serversherpa.kiosk.AppContainer): () -> NavHostController {
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme {
                    nav = rememberNavController()
                    NavHost(nav, startDestination = Routes.HOME) {
                        composable(Routes.HOME) { Text("home page") }
                        composable(Routes.ROLODEX) { AdminGate(nav) { Text("rolodex page") } }
                    }
                }
            }
        }
        compose.runOnIdle { nav.navigate(Routes.ROLODEX) }
        return { nav }
    }

    @Test fun adminGateShowsAnAdminTheContent() {
        val c = testContainer()
        c.auth.completePair(fakeSession(roles = listOf("admin"), maxRank = 60))
        val nav = adminGateOn(c)
        compose.waitUntil(5_000) { compose.onAllNodesWithText("rolodex page").fetchSemanticsNodes().isNotEmpty() }
        assertEquals(Routes.ROLODEX, nav().currentDestination?.route)
    }

    @Test fun adminGateSendsStaffHome() {
        val c = testContainer()
        c.auth.completePair(fakeSession(roles = listOf("staff"), maxRank = 40))
        val nav = adminGateOn(c)
        compose.waitUntil(5_000) { compose.onAllNodesWithText("home page").fetchSemanticsNodes().isNotEmpty() }
        compose.waitForIdle()
        assertEquals(Routes.HOME, nav().currentDestination?.route)
        assertEquals(null, nav().previousBackStackEntry)                       // the Rolodex is popped: Back leaves the app's Home
        compose.onNodeWithText("rolodex page").assertDoesNotExist()
    }

    @Test fun adminGateSendsAMovePasswordSessionHome() {
        val c = testContainer()
        c.auth.completePair(fakeSession(maxRank = 10, kioskMove = com.serversherpa.kiosk.core.model.KioskMove("i1", "Move")))
        val nav = adminGateOn(c)
        compose.waitUntil(5_000) { compose.onAllNodesWithText("home page").fetchSemanticsNodes().isNotEmpty() }
        compose.waitForIdle()
        assertEquals(Routes.HOME, nav().currentDestination?.route)
        compose.onNodeWithText("rolodex page").assertDoesNotExist()
    }
}
