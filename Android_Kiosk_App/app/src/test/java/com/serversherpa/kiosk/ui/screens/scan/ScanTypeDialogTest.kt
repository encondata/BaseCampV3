package com.serversherpa.kiosk.ui.screens.scan

import android.os.Looper
import androidx.activity.ComponentDialog
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.serversherpa.kiosk.AppContainer
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.NativeFontsSettled
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskSetupIn
import com.serversherpa.kiosk.core.model.KioskSetupResult
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.model.SetupOptionScanType
import com.serversherpa.kiosk.core.model.SetupOptions
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.theme.KioskTheme
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.rules.RuleChain
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowDialog

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w360dp-h640dp")
class ScanTypeDialogTest {
    private val compose = createComposeRule()
    @get:Rule val rules: RuleChain = RuleChain.outerRule(NativeFontsSettled()).around(compose)

    private val types = SetupOptions(scan_types = listOf(
        SetupOptionScanType("pre_stage", "Pre-stage", "#abc"),
        SetupOptionScanType("loaded", "Loaded", "#0a0"),
    ))
    private val seeded = KioskSetupSelection("i1", "Move A", "s2", "Dest", "destination", "pre_stage", "Pre-stage", labelKind = "front")
    private val loadedResult = KioskSetupResult("d", "i1", "Move A", "s2", "Dest", "destination", "loaded", "Loaded")
    private var dismissed = 0

    private fun host(api: FakeKioskApi): AppContainer {
        val c = testContainer(api = api)
        runBlocking { c.prefs.setSetupSelection(seeded) }
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { ScanTypeDialog(onDismiss = { dismissed++ }) }
            }
        }
        return c
    }

    private fun waitForText(t: String) = compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); compose.onAllNodesWithText(t).fetchSemanticsNodes().isNotEmpty() }

    @Test fun showsTheTypesWithACheckOnTheCurrentOne() {
        host(FakeKioskApi().apply { setupOptionsResult = { types } })
        waitForText("Pre-stage"); waitForText("Loaded")
        compose.onNodeWithText("Scan type").assertIsDisplayed()
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("✓", substring = true) and hasTestTag("scan-type-row-pre_stage")).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithTag("scan-type-row-loaded").assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button))
    }

    @Test fun tappingTheCurrentTypeClosesWithNoCall() {
        val api = FakeKioskApi().apply { setupOptionsResult = { types } }
        host(api)
        waitForText("Pre-stage")
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("✓", substring = true) and hasTestTag("scan-type-row-pre_stage")).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithTag("scan-type-row-pre_stage").performClick()
        assertEquals(1, dismissed)
        assertFalse("submitSetup" in api.calls)
    }

    @Test fun tappingAnotherTypeSavesThenCloses() {
        val api = FakeKioskApi().apply { setupOptionsResult = { types }; submitSetupResult = { loadedResult } }
        val c = host(api)
        waitForText("Loaded")
        compose.onNodeWithTag("scan-type-row-loaded").performClick()
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); dismissed == 1 }
        assertEquals("Loaded", runBlocking { c.prefs.setupSelection.first() }?.scanLabel)
    }

    @Test fun aFailedSaveShowsTheCodeAndStaysOpen() {
        val api = FakeKioskApi().apply { setupOptionsResult = { types }; submitSetupResult = { throw ApiError(400, "bad_site") } }
        host(api)
        waitForText("Loaded")
        compose.onNodeWithTag("scan-type-row-loaded").performClick()
        waitForText("Couldn't change the scan type (bad_site). Try again.")
        assertEquals(0, dismissed)
    }

    /** While a save is out, its row reads "Saving…" and nothing else answers: not Cancel, not
     *  another row, not Back. The dialog closes once the save lands. */
    @Test fun whileSavingTheRowSaysSavingAndNothingElseResponds() {
        val gate = CompletableDeferred<KioskSetupResult>()
        val bodies = java.util.Collections.synchronizedList(ArrayList<KioskSetupIn>())
        val api = object : FakeKioskApi() {
            override suspend fun submitSetup(body: KioskSetupIn) = run { bodies += body; gate.await() }
        }.apply { setupOptionsResult = { types } }
        host(api)
        waitForText("Loaded")
        compose.onNodeWithTag("scan-type-row-loaded").performClick()
        compose.waitUntil(5_000) {
            shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(hasTestTag("scan-type-row-loaded") and hasText("Saving…", substring = true)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.onNodeWithTag("scan-type-row-pre_stage").assertIsNotEnabled()
        // The system Back, as the dialog's window gets it.
        compose.runOnUiThread { (ShadowDialog.getLatestDialog() as ComponentDialog).onBackPressedDispatcher.onBackPressed() }
        compose.waitForIdle()
        assertEquals(0, dismissed)
        compose.onNodeWithText("Scan type").assertIsDisplayed()
        // The row says "Saving…" one DataStore read before the call goes out: wait for the call.
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); bodies.size == 1 }
        assertEquals(1, bodies.size)
        gate.complete(loadedResult)
        compose.waitUntil(5_000) { shadowOf(Looper.getMainLooper()).idle(); dismissed == 1 }
    }

    /** A failed save on a row low in a long list: the reason shows in view, not above the scrolled list. */
    @Test @Config(qualifiers = "w320dp-h533dp")
    fun aSaveErrorOnALowRowIsScrolledIntoView() {
        val twelve = SetupOptions(scan_types = (1..12).map { SetupOptionScanType("t$it", "Type $it", "#abc") })
        host(FakeKioskApi().apply { setupOptionsResult = { twelve }; submitSetupResult = { throw ApiError(400, "bad_site") } })
        waitForText("Type 12")
        compose.onNodeWithTag("scan-type-row-t12").performScrollTo().performClick()
        waitForText("Couldn't change the scan type (bad_site). Try again.")
        compose.onNodeWithText("Couldn't change the scan type (bad_site). Try again.").assertIsDisplayed()
    }

    @Test fun aLoadFailureShowsRetry() {
        val api = FakeKioskApi().apply { setupOptionsResult = { throw ApiError(500, "unknown_error") } }
        host(api)
        waitForText("Couldn't load the scan types.")
        api.setupOptionsResult = { types }
        compose.onNodeWithText("Retry").performClick()
        waitForText("Loaded")
    }

    @Test @Config(qualifiers = "w320dp-h533dp")
    fun cancelStaysVisibleWithTwelveTypesOnA320dpPhone() {
        val twelve = SetupOptions(scan_types = (1..12).map { SetupOptionScanType("t$it", "Type $it", "#abc") })
        host(FakeKioskApi().apply { setupOptionsResult = { twelve } })
        waitForText("Type 12")
        compose.onNodeWithText("Cancel").assertIsDisplayed()
        compose.onNodeWithTag("scan-type-row-t12").performScrollTo().assertIsDisplayed()
    }
}
