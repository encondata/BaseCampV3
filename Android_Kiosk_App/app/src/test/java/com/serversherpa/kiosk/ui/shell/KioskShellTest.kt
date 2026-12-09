package com.serversherpa.kiosk.ui.shell

import android.os.Looper
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.text.TextLayoutResult
import androidx.navigation.compose.rememberNavController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.NativeFontsSettled
import com.serversherpa.kiosk.core.model.KioskMove
import com.serversherpa.kiosk.core.model.KioskSetupResult
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.model.SetupOptionScanType
import com.serversherpa.kiosk.core.model.SetupOptions
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.data.fakeSession
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.theme.KioskTheme
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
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
@Config(sdk = [34], qualifiers = "w360dp-h640dp")
class KioskShellTest {
    private val compose = createComposeRule()

    @get:Rule val rules: RuleChain = RuleChain.outerRule(NativeFontsSettled()).around(compose)

    @Test fun barAndFooterShowContextSignedOut() {
        val c = testContainer()
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", "pre_stage", "Pre-stage")) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController()) { Text("page body") } }
            }
        }
        compose.onNodeWithText("page body").assertIsDisplayed()
        // The brand is one string, not a logo plus two nudged Texts: a nudged pair
        // overlapped on a real device and read "ServeSherpa".
        compose.onNodeWithText("ServerSherpa").assertIsDisplayed()
        compose.onNodeWithText("Move A", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Dock 4", substring = true).assertIsDisplayed()
        // The footer carries the move context and nothing else: mode, version and the
        // sync light were noise an operator never acted on.
        for (gone in listOf("MODE", "VERSION", "Data Sync")) {
            assertEquals(gone, 0, compose.onAllNodesWithText(gone, substring = true).fetchSemanticsNodes().size)
        }
    }

    @Test fun theScanItemIsPlainTextWithoutThePicker() {
        val c = testContainer()
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", "pre_stage", "Pre-stage")) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController()) { Text("page body") } }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Pre-stage").fetchSemanticsNodes().isNotEmpty() }
        assertEquals(0, compose.onAllNodesWithText("▾", substring = true).fetchSemanticsNodes().size)
        assertEquals(0, compose.onAllNodes(hasTestTag("foot-scan")).fetchSemanticsNodes().size)
    }

    @Test fun onTheScanningPageTheScanItemOpensTheScanTypeDialog() {
        val api = FakeKioskApi().apply {
            setupOptionsResult = { SetupOptions(scan_types = listOf(SetupOptionScanType("pre_stage", "Pre-stage", "#abc"), SetupOptionScanType("loaded", "Loaded", "#0a0"))) }
        }
        val c = testContainer(api = api)
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", "pre_stage", "Pre-stage")) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController(), scanTypePicker = true) { Text("page body") } }
            }
        }
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodes(hasText("Pre-stage ▾")).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("foot-scan").performClick()
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodesWithText("Loaded").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Scan type").assertIsDisplayed()
        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodesWithText("Scan type").fetchSemanticsNodes().isEmpty() }
    }

    /** The picker's state outlives one opening: after a change, the next tap still opens the dialog and it stays. */
    @Test fun aSecondChangeOpensTheDialogAgain() {
        val api = FakeKioskApi().apply {
            setupOptionsResult = { SetupOptions(scan_types = listOf(SetupOptionScanType("pre_stage", "Pre-stage", "#abc"), SetupOptionScanType("loaded", "Loaded", "#0a0"))) }
            submitSetupResult = { KioskSetupResult("d", "i", "Move A", "s", "Dock 4", "source", "loaded", "Loaded") }
        }
        val c = testContainer(api = api)
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", "pre_stage", "Pre-stage")) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController(), scanTypePicker = true) { Text("page body") } }
            }
        }
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodes(hasText("Pre-stage ▾")).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("foot-scan").performClick()
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodes(hasTestTag("scan-type-row-loaded")).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("scan-type-row-loaded").performClick()
        compose.waitUntil(5_000) {
            shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(hasText("Loaded ▾")).fetchSemanticsNodes().isNotEmpty() && compose.onAllNodesWithText("Scan type").fetchSemanticsNodes().isEmpty()
        }
        compose.onNodeWithTag("foot-scan").performClick()
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodes(hasTestTag("scan-type-row-pre_stage")).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Scan type").assertIsDisplayed()
    }

    @Test fun aTimeClockStationHasNoScanItemToTap() {
        val c = testContainer()
        runBlocking { c.prefs.setSetupSelection(KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", stationType = "timeclock")) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController(), scanTypePicker = true) { Text("page body") } }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Move A", substring = true).fetchSemanticsNodes().isNotEmpty() }
        assertEquals(0, compose.onAllNodes(hasTestTag("foot-scan")).fetchSemanticsNodes().size)
        assertEquals(0, compose.onAllNodesWithText("SCAN").fetchSemanticsNodes().size)
    }

    /** A stray tap must not end the shift: Sign out asks, and Cancel leaves the session alone. */
    @Test fun signOutAsksBeforeEndingTheSession() {
        val c = testContainer()
        c.auth.completePair(fakeSession())
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController()) { Text("page body") } }
            }
        }
        compose.onNodeWithContentDescription("Sign out").performClick()
        compose.onNodeWithText("Sign out of this kiosk?").assertIsDisplayed()
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Sign out of this kiosk?").assertDoesNotExist()
        assertTrue(c.auth.state.value is AuthState.Authed)
    }

    /** A long name must not push "Sign out" or the registration chip off a 360 dp screen. */
    @Test fun signOutStaysVisibleBesideALongDisplayName() {
        val c = testContainer()
        val session = fakeSession()
        c.auth.completePair(session.copy(person = session.person.copy(display_name = "Bartholomew Featherstonehaugh-Smythe")))
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController()) { Text("page body") } }
            }
        }
        compose.onNodeWithText("Sign out").assertIsDisplayed()
    }

    @Test fun aMoveSessionWithNoSetupYetShowsItsMoveInTheFooter() {
        val c = testContainer()
        c.auth.completePair(fakeSession(kioskMove = KioskMove("m1", "Dallas Move")))
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController()) { Text("page body") } }
            }
        }
        compose.onNodeWithText("Dallas Move", substring = true).assertIsDisplayed()
    }

    /**
     * A long kiosk name ellipsizes; it never stretches the top bar. The " · "
     * before the person's name, squeezed to nothing, used to wrap onto three
     * lines and make the bar about 22 dp taller (Sign out stretching with it).
     * Measured on the 320 dp MC2200 with real fonts (native graphics), since
     * only a real text layout wraps.
     */
    @Test
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Config(qualifiers = "w320dp-h533dp-hdpi")
    fun aLongKioskNameNeverStretchesTheBar() {
        val c = testContainer()
        runBlocking { assertTrue(c.identity.setName("Kiosk 8CE2")) }
        c.auth.completePair(fakeSession())
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { KioskShell(rememberNavController()) { Text("page body") } }
            }
        }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Kiosk 8CE2").fetchSemanticsNodes().isNotEmpty() }
        val barBottom = compose.onNodeWithText("page body").fetchSemanticsNode().boundsInRoot.top

        val long = "Ashburn DC2 Receiving Dock"
        runBlocking { assertTrue(c.identity.setName(long)) }
        compose.waitUntil(5_000) { compose.onAllNodesWithText(long).fetchSemanticsNodes().isNotEmpty() }

        // The name was squeezed (it ellipsizes), yet the bar is exactly as tall.
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(long).fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action?.invoke(layouts)
        assertTrue(layouts.single().isLineEllipsized(0))
        assertEquals(barBottom, compose.onNodeWithText("page body").fetchSemanticsNode().boundsInRoot.top)
    }
}

