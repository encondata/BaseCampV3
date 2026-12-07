package com.serversherpa.kiosk.ui.screens.home

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.navigation.compose.rememberNavController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.features.STATION_SCAN_LINE
import com.serversherpa.kiosk.core.model.KioskMove
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.setup.SetupState
import com.serversherpa.kiosk.data.fakeSession
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.theme.KioskTheme
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class HomeScreenTest {
    @get:Rule val compose = createComposeRule()

    @Test fun incompleteSetupLocksFeatureTiles() {
        val c = testContainer()
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        compose.onNodeWithText("What would you like to do?").assertIsDisplayed()
        compose.onNodeWithText("Kiosk setup is incomplete. Only Kiosk Setup, Troubleshooting and Settings are available.").assertIsDisplayed()
        assertEquals(7, compose.onAllNodesWithText("Finish Kiosk Setup first.").fetchSemanticsNodes().size)
    }

    /** The locked tiles carry an extra "Finish Kiosk Setup first." line; the two always-available
     *  ones do not, and must still match the height of the tile beside them. */
    @Test fun tilesInARowShareTheSameHeight() {
        val c = testContainer()
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        fun height(tag: String) = compose.onNodeWithTag(tag).fetchSemanticsNode().size.height
        assertEquals(height("tile-SCAN"), height("tile-SETUP"))          // row 1
        assertEquals(height("tile-TRUCKS"), height("tile-LOOKUP"))       // row 3
        assertEquals(height("tile-LABELS"), height("tile-TIMECLOCK"))    // row 4
        assertEquals(height("tile-TROUBLESHOOTING"), height("tile-SETTINGS"))   // row 5
    }

    /** An admin's Home has the Rolodex tile, usable before Kiosk Setup (it needs no move). */
    @Test fun anAdminSeesTheRolodexTile() {
        val c = testContainer()
        c.auth.completePair(fakeSession(roles = listOf("admin"), maxRank = 60))
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        compose.onNodeWithTag("tile-ROLODEX").assertExists().assertIsEnabled()   // below the fold on a small window
        compose.onNodeWithText("Rolodex").assertExists()
        compose.onNodeWithText("Look up workers, edit their details, and take photos.").assertExists()
        assertEquals(7, compose.onAllNodesWithText("Finish Kiosk Setup first.").fetchSemanticsNodes().size)   // the Rolodex isn't locked
    }

    @Test fun staffAndMovePasswordSessionsDontSeeTheRolodexTile() {
        val c = testContainer()
        c.auth.completePair(fakeSession(roles = listOf("staff"), maxRank = 40))
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        compose.onNodeWithTag("tile-SETTINGS").assertExists()
        compose.onNodeWithTag("tile-ROLODEX").assertDoesNotExist()
        compose.runOnIdle { c.auth.completePair(fakeSession(maxRank = 10, kioskMove = KioskMove("i1", "Move"))) }
        compose.waitForIdle()
        compose.onNodeWithTag("tile-ROLODEX").assertDoesNotExist()
    }

    /** Asset Lookup is a locked tile until Kiosk Setup is complete (the web blocks it too). */
    @Test fun assetLookupIsGreyedUntilSetup() {
        val c = testContainer()
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        compose.onNodeWithTag("tile-LOOKUP").assertExists().assertIsNotEnabled()
        compose.onNodeWithText("Scan an asset to see what it is and where it goes.").assertExists()
    }

    @Test fun devModeUnlocksWithBanner() {
        val c = testContainer()
        runBlocking { c.prefs.setDevMode(true); c.prefs.setSetupState(SetupState.FAILED) }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        compose.onNodeWithText("Developer mode: all features are available while kiosk setup is failed.").assertIsDisplayed()
        assertEquals(0, compose.onAllNodesWithText("Finish Kiosk Setup first.").fetchSemanticsNodes().size)
    }

    // ── A Time Clock station's Home ──

    private fun waitForStationHome() =
        compose.waitUntil(5_000) { compose.onAllNodesWithTag("tile-TIMECLOCK_STATION").fetchSemanticsNodes().isNotEmpty() }

    /** The three scan tiles carry the station's line, never the setup one; the other locked tiles
     *  keep "Finish Kiosk Setup first." */
    @Test fun aStationsScanTilesShowTheStationLineBeforeSetup() {
        val c = testContainer()
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION)) }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        waitForStationHome()
        for (tag in listOf("tile-SCAN", "tile-ENROLL", "tile-LABELS")) {
            compose.onNodeWithTag(tag).assertIsNotEnabled().assert(hasText(STATION_SCAN_LINE)).assert(!hasText("Finish Kiosk Setup first."))
        }
        assertEquals(3, compose.onAllNodesWithText(STATION_SCAN_LINE).fetchSemanticsNodes().size)
        compose.onNodeWithTag("tile-LOOKUP").assertIsNotEnabled().assert(hasText("Finish Kiosk Setup first."))
        compose.onNodeWithTag("tile-SETUP").assertIsEnabled()
    }

    /** Developer mode keeps its meaning at a station: all features are available, no tile grayed. */
    @Test fun devModeOpensTheScanTilesAtAStation() {
        val c = testContainer()
        runBlocking {
            c.prefs.setDevMode(true)
            c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION))
            c.prefs.setSetupState(SetupState.COMPLETE)
        }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        waitForStationHome()
        // Developer mode may land a frame after the station type; Scanning opens once it has.
        compose.waitUntil(5_000) { compose.onAllNodes(hasTestTag("tile-SCAN") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        for (tag in listOf("tile-ENROLL", "tile-LABELS")) compose.onNodeWithTag(tag).assertIsEnabled()
        assertEquals(0, compose.onAllNodesWithText(STATION_SCAN_LINE).fetchSemanticsNodes().size)
    }

    /** The station's line outranks the setup-failed one on the three blocked tiles (they can't
     *  work at a station whatever the setup state); another locked tile keeps the failed line. */
    @Test fun aStationsScanTilesKeepTheStationLineWhenSetupFailed() {
        val c = testContainer()
        runBlocking {
            c.prefs.setSetupSelection(KioskSetupSelection(stationType = TIMECLOCK_STATION))
            c.prefs.setSetupState(SetupState.FAILED)
        }
        compose.setContent { CompositionLocalProvider(LocalAppContainer provides c) { KioskTheme { HomeScreen(rememberNavController()) } } }
        waitForStationHome()
        // The setup state is its own read: the failed line on Asset Lookup shows it has landed, so
        // the checks below see the failed setup, not the incomplete one the screen starts with.
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Kiosk setup failed — open Kiosk Setup.").fetchSemanticsNodes().isNotEmpty() }
        for (tag in listOf("tile-SCAN", "tile-ENROLL", "tile-LABELS")) {
            compose.onNodeWithTag(tag).assertIsNotEnabled().assert(hasText(STATION_SCAN_LINE)).assert(!hasText("Kiosk setup failed — open Kiosk Setup."))
        }
        assertEquals(3, compose.onAllNodesWithText(STATION_SCAN_LINE).fetchSemanticsNodes().size)
        compose.onNodeWithTag("tile-LOOKUP").assertIsNotEnabled().assert(hasText("Kiosk setup failed — open Kiosk Setup."))
    }
}
