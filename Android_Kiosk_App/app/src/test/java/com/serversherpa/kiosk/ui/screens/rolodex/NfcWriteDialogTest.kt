package com.serversherpa.kiosk.ui.screens.rolodex

import android.provider.Settings
import android.view.MotionEvent
import androidx.activity.ComponentActivity
import androidx.activity.ComponentDialog
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.input.nfc.CardContent
import com.serversherpa.kiosk.input.nfc.FakeNfcCard
import com.serversherpa.kiosk.input.nfc.FakeNfcCards
import com.serversherpa.kiosk.input.nfc.NfcState
import com.serversherpa.kiosk.input.nfc.badgeText
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.theme.KioskTheme
import com.serversherpa.kiosk.waitUntilIdlingMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowDialog

/** The Write NFC card dialog over a fake NFC reader: each step's words and buttons, and reader mode. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w360dp-h800dp")
class NfcWriteDialogTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private val waiting = "Hold a blank NFC card to the back of the phone."

    /** Ben Carter, another worker, owns badge c-9: the owners the Rolodex hands the dialog. */
    private val carterOwns = mapOf("c-9" to "Ben Carter")

    /** Whether the dialog is still open: its onDismiss closes it. */
    private var open by mutableStateOf(true)

    /** The dialog for Ann Abbott (badge B-1), with the phone's NFC [fake] and the badge [owners]. The people table is empty. */
    private fun show(fake: FakeNfcCards, owners: Map<String, String> = carterOwns) {
        val c = testContainer(nfc = fake)
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                KioskTheme { if (open) NfcWriteDialog("Ann Abbott", "B-1", owners, onDismiss = { open = false }) }
            }
        }
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("nfc-write-text").fetchSemanticsNodes().isNotEmpty() }
    }

    private fun assertText(text: String) = compose.onNodeWithTag("nfc-write-text").assertTextEquals(text)

    private fun dialogGone() = compose.onAllNodesWithTag("nfc-write-dialog").fetchSemanticsNodes().isEmpty()

    @Test fun waitingThenBlankCardWritten() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        compose.waitUntilIdlingMain { fake.reading }
        compose.onNodeWithText("WRITE NFC CARD").assertIsDisplayed()
        compose.onNodeWithText("Ann Abbott").assertIsDisplayed()
        assertText(waiting)
        compose.onNodeWithText("Cancel").assertIsDisplayed()
        compose.onNodeWithTag("nfc-write-done").assertDoesNotExist()

        val card = FakeNfcCard(content = CardContent.Empty)
        fake.tap(card)
        compose.waitForIdle()
        assertText("Card written. Tapping it on the Time Clock now finds Ann Abbott.")
        assertEquals("b-1", badgeText(card.written.single()))
        compose.onNodeWithText("Cancel").assertDoesNotExist()
        compose.onNodeWithTag("nfc-write-done").assertTextEquals("Done").performClick()
        compose.waitUntil(10_000) { dialogGone() }
        compose.waitUntilIdlingMain { !fake.reading }
    }

    /** Another worker's card: asked first with their name; after Overwrite, the same card held again is written. */
    @Test fun overwriteFlow() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        compose.waitUntilIdlingMain { fake.reading }
        val card = FakeNfcCard(id = "04B2", content = CardContent.Text("c-9"))
        fake.tap(card)
        compose.waitForIdle()
        assertText("This card is Ben Carter's badge. Write Ann Abbott's badge over it?")
        assertTrue(card.written.isEmpty())
        compose.onNodeWithTag("nfc-write-overwrite").assertTextEquals("Overwrite").performClick()
        compose.waitForIdle()
        assertText("Hold the same card to the phone again.")
        compose.onNodeWithTag("nfc-write-overwrite").assertDoesNotExist()

        fake.tap(card)                                                          // reader mode was held throughout
        compose.waitForIdle()
        assertText("Card written. Tapping it on the Time Clock now finds Ann Abbott.")
        assertEquals("b-1", badgeText(card.written.single()))
        compose.onNodeWithTag("nfc-write-done").assertIsDisplayed()
    }

    /** The card's owner is named from the owners given, with nothing in the phone's people table (no Kiosk Setup). */
    @Test fun anotherWorkersCardIsNamedFromTheOwnersGiven() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake, owners = mapOf("d-4" to "Dana Diaz"))
        compose.waitUntilIdlingMain { fake.reading }
        val card = FakeNfcCard(content = CardContent.Text("D-4"))
        fake.tap(card)
        compose.waitForIdle()
        assertText("This card is Dana Diaz's badge. Write Ann Abbott's badge over it?")
        assertTrue(card.written.isEmpty())
    }

    /** NFC off: the dialog says so and opens Android's NFC settings; back with NFC on, it waits for a card. */
    @Test fun nfcOffShowsSettingsButton() {
        val fake = FakeNfcCards(NfcState.OFF)
        show(fake)
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("nfc-write-settings").fetchSemanticsNodes().isNotEmpty() }
        assertText("NFC is turned off on this phone.")
        compose.onNodeWithTag("nfc-write-settings").assertTextEquals("Open NFC settings").performClick()
        compose.waitForIdle()
        assertEquals(Settings.ACTION_NFC_SETTINGS, shadowOf(compose.activity).nextStartedActivity?.action)
        // No reader mode while NFC is off: NfcReaderEffectTest.neverStartsWhenAbsentOrOff.

        fake.set(NfcState.ON)
        compose.waitUntilIdlingMain { fake.reading }
        compose.waitForIdle()
        assertText(waiting)
        compose.onNodeWithTag("nfc-write-settings").assertDoesNotExist()
    }

    /** A write that fails says why and waits for the card again. */
    @Test fun aFailedWriteSaysWhyAndWaits() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        compose.waitUntilIdlingMain { fake.reading }
        fake.tap(FakeNfcCard(writeResult = false))
        compose.waitForIdle()
        assertText(waiting)
        compose.onNodeWithTag("nfc-write-error").assertTextEquals("Couldn't write the card. Hold it still against the phone and try again.")
        compose.onNodeWithTag("nfc-write-done").assertDoesNotExist()
    }

    /** A card the NFC thread hands in just as Cancel closes the dialog is not written. */
    @Test fun aCardHandedInAfterCancelIsNotWritten() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        compose.waitUntilIdlingMain { fake.reading }
        val late = checkNotNull(fake.onCard)
        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntil(10_000) { dialogGone() }
        val card = FakeNfcCard()
        late(card)
        assertTrue(card.written.isEmpty())
    }

    @Test fun cancelStopsReaderMode() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        compose.waitUntilIdlingMain { fake.reading }
        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntil(10_000) { dialogGone() }
        assertFalse(open)
        compose.waitUntilIdlingMain { !fake.reading }
    }

    /** A touch outside the dialog's window, as Android delivers one to a dialog. */
    private fun touchOutside() {
        compose.runOnUiThread {
            val outside = MotionEvent.obtain(0L, 0L, MotionEvent.ACTION_OUTSIDE, 0f, 0f, 0)
            ShadowDialog.getLatestDialog().dispatchTouchEvent(outside)
            outside.recycle()
        }
        compose.waitForIdle()
    }

    /** The admin grips the phone with a card on its back: a stray touch outside the dialog leaves
     *  it open (here while it waits, and with Overwrite armed). Back still closes it. */
    @Test fun aTouchOutsideDoesNotCloseIt() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        compose.waitUntilIdlingMain { fake.reading }
        touchOutside()
        assertTrue("closed by a touch outside while waiting", open)
        assertText(waiting)

        fake.tap(FakeNfcCard(content = CardContent.Text("c-9")))
        compose.waitForIdle()
        compose.onNodeWithTag("nfc-write-overwrite").performClick()
        compose.waitForIdle()
        assertText("Hold the same card to the phone again.")
        touchOutside()
        assertTrue("closed by a touch outside with Overwrite armed", open)
        assertText("Hold the same card to the phone again.")

        compose.runOnUiThread { (ShadowDialog.getLatestDialog() as ComponentDialog).onBackPressedDispatcher.onBackPressed() }
        compose.waitUntil(10_000) { dialogGone() }
        assertFalse(open)
    }
}
