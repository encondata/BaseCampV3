package com.serversherpa.kiosk.ui.screens.timeclock

import android.os.Looper
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.serversherpa.kiosk.AppContainer
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.model.KioskPeopleSync
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.db.PersonEntity
import com.serversherpa.kiosk.input.nfc.CardContent
import com.serversherpa.kiosk.input.nfc.FakeNfcCard
import com.serversherpa.kiosk.input.nfc.FakeNfcCards
import com.serversherpa.kiosk.input.nfc.NfcState
import com.serversherpa.kiosk.testContainer
import com.serversherpa.kiosk.ui.Routes
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * The Home screen's Timeclock tile itself ([TimeclockScreen]), not just the flow under it: what
 * the hardware script's Timeclock tile block walks through on the phone.
 */
@RunWith(RobolectricTestRunner::class)
/** A tablet-sized window, as the flow's own screen tests use. */
@Config(sdk = [34], qualifiers = "w800dp-h1280dp")
class TimeclockScreenTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var c: AppContainer

    @After fun tearDown() {
        c.scope.cancel()
        c.db.close()
    }

    /** The tile has no Welcome: Home › Timeclock opens on Enter Your Name, a card is taken there,
     *  No, search again comes back there, and Back there goes Home. */
    @Test fun theTileOpensOnEnterYourNameTakesACardThereAndBackGoesHome() {
        val nfc = FakeNfcCards(NfcState.ON)
        val ann = KioskPersonRow("p-abbott", "Ann Abbott", is_worker = true, badge_uid = "b-1")
        c = testContainer(api = FakeKioskApi().apply { people = { KioskPeopleSync("now", listOf(ann)) } }, nfc = nfc)
        runBlocking {
            c.db.people().insertAll(listOf(
                PersonEntity("p-abbott", "Ann Abbott", null, null, null, rfidTag = null, isWorker = true, hasAccount = false, badgeUid = "b-1"),
            ))
        }
        lateinit var nav: NavHostController
        compose.setContent {
            CompositionLocalProvider(LocalAppContainer provides c) {
                nav = rememberNavController()
                NavHost(nav, startDestination = Routes.HOME) {
                    composable(Routes.HOME) { Text("home page") }
                    composable(Routes.TIMECLOCK) { TimeclockScreen(nav) }
                }
            }
        }
        compose.runOnIdle { nav.navigate(Routes.TIMECLOCK) }               // Home › Timeclock
        compose.waitForIdle()

        compose.onNodeWithText("Enter Your Name").assertIsDisplayed()
        assertEquals(0, count("Welcome!"))
        assertEquals(0, count("Scan Your QR Code"))
        assertTrue("reader mode is on while the tile shows", nfc.reading)

        // The people are read (the phone's list, then the server's): typing lists worker A.
        compose.onNodeWithTag("tc-search-text").performTextInput("Ann")
        compose.waitUntil(5_000) { count("Ann Abbott") > 0 }

        // A card tapped on Enter Your Name finds them.
        nfc.tap(FakeNfcCard(content = CardContent.Text("b-1")))
        shadowOf(Looper.getMainLooper()).idle()
        compose.waitUntil(5_000) { count("Is this you?") > 0 }

        compose.onNodeWithText("No, search again").performClick()
        compose.waitForIdle()
        compose.onNodeWithText("Enter Your Name").assertIsDisplayed()
        assertEquals(0, count("Scan Your QR Code"))

        compose.onNodeWithTag("tc-back").performClick()
        compose.waitUntil(5_000) { count("home page") > 0 }
        assertEquals(Routes.HOME, nav.currentDestination?.route)
        // Leaving the tile releases reader mode (the route's lifecycle is its back-stack entry's).
        compose.waitForIdle()
        assertFalse("reader mode is off once the tile has gone Home", nfc.reading)
        assertEquals(1, nfc.stops)
    }

    private fun count(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().size
}
