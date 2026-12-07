package com.serversherpa.kiosk.input.nfc

import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.Lifecycle
import com.serversherpa.kiosk.core.nfc.CardContent
import com.serversherpa.kiosk.waitUntilIdlingMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Reader mode follows the screen: on while it is composed, resumed and NFC is on; off otherwise. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class NfcReaderEffectTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private fun show(fake: FakeNfcCards, onCard: (NfcCard) -> Unit = {}) {
        compose.setContent { NfcReaderEffect(fake, onCard) }
        compose.waitForIdle()
    }

    @Test fun startsWhenOnAndResumed() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        assertTrue(fake.reading)
        assertEquals(1, fake.starts)
    }

    @Test fun neverStartsWhenAbsentOrOff() {
        val absent = FakeNfcCards(NfcState.ABSENT)
        val off = FakeNfcCards(NfcState.OFF)
        compose.setContent {
            NfcReaderEffect(absent) {}
            NfcReaderEffect(off) {}
        }
        compose.waitForIdle()
        assertEquals(0, absent.starts)
        assertEquals(0, off.starts)
    }

    @Test fun startsWhenNfcIsSwitchedOnWhileResumed() {
        val fake = FakeNfcCards(NfcState.OFF)
        show(fake)
        assertFalse(fake.reading)
        fake.set(NfcState.ON)
        compose.waitUntilIdlingMain { fake.reading }
        assertEquals(1, fake.starts)
    }

    @Test fun stopsWhenSwitchedOffAndOnDispose() {
        val fake = FakeNfcCards(NfcState.ON)
        var shown by mutableStateOf(true)
        compose.setContent { if (shown) NfcReaderEffect(fake) {} }
        compose.waitForIdle()
        assertTrue(fake.reading)

        fake.set(NfcState.OFF)
        compose.waitUntilIdlingMain { !fake.reading }
        assertEquals(1, fake.stops)

        fake.set(NfcState.ON)
        compose.waitUntilIdlingMain { fake.reading }
        assertEquals(2, fake.starts)

        shown = false
        compose.waitForIdle()
        assertFalse(fake.reading)
        assertEquals(2, fake.stops)
    }

    @Test fun pauseStopsAndResumeRestartsAndRefreshes() {
        val fake = FakeNfcCards(NfcState.ON)
        show(fake)
        assertTrue(fake.reading)
        val refreshesBefore = fake.refreshes

        compose.activityRule.scenario.moveToState(Lifecycle.State.STARTED)
        assertFalse(fake.reading)
        assertEquals(1, fake.stops)

        compose.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
        assertTrue(fake.reading)
        assertEquals(2, fake.starts)
        assertTrue("refreshes $refreshesBefore -> ${fake.refreshes}", fake.refreshes > refreshesBefore)
    }

    @Test fun aTapReachesTheCallback() {
        val fake = FakeNfcCards(NfcState.ON)
        val got = mutableListOf<NfcCard>()
        show(fake) { got += it }
        val card = FakeNfcCard(content = CardContent.Text("x"))
        fake.tap(card)
        assertEquals(1, got.size)
        assertSame(card, got.single())
    }

    /** A new callback after recomposition gets the next tap, and reader mode is not restarted for it. */
    @Test fun aTapReachesTheLatestCallbackWithoutARestart() {
        val fake = FakeNfcCards(NfcState.ON)
        val first = mutableListOf<NfcCard>()
        val second = mutableListOf<NfcCard>()
        var useSecond by mutableStateOf(false)
        compose.setContent {
            val target = if (useSecond) second else first
            NfcReaderEffect(fake) { target += it }
        }
        compose.waitForIdle()
        useSecond = true
        compose.waitForIdle()

        fake.tap(FakeNfcCard())
        assertEquals(0, first.size)
        assertEquals(1, second.size)
        assertEquals(1, fake.starts)
    }
}
