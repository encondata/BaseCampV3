package com.serversherpa.kiosk.ui.guards

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavHostController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.ui.Routes
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.launch

/** On a Time Clock station a signed-in person is signed out after this long with no touch, key or scan. */
const val STATION_SIGNED_IN_RETURN_MS = 300_000L

/**
 * While someone is signed in on a Time Clock station, [STATION_SIGNED_IN_RETURN_MS] with no
 * touch ([lastTouch]), no hardware key ([lastKey]), no scan and no RFID burst signs them out and
 * leaves the station on Welcome, as the Time Clock tile does. Nothing is shown first. Touches
 * inside a pop-up window aren't seen, as with the display's idle timer. Signed out, or on any
 * other kiosk, it does nothing ([StationIdleReturn] covers a signed-out station's pages).
 */
@Composable
fun StationSignedInReturn(nav: NavHostController, lastTouch: Long, lastKey: Long) {
    val container = LocalAppContainer.current
    val auth by container.auth.state.collectAsStateWithLifecycle()
    val station by remember(container) { container.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
        .collectAsStateWithLifecycle(initialValue = false)
    val active = station && auth is AuthState.Authed
    var scans by remember { mutableIntStateOf(0) }
    LaunchedEffect(active) {
        if (active) merge(container.scanBus.events, container.rfid.bursts).collect { scans++ }
    }
    LaunchedEffect(active, lastTouch, lastKey, scans) {
        if (active) {
            delay(STATION_SIGNED_IN_RETURN_MS)
            nav.navigate(Routes.HOME) { popUpTo(0) }
            // The app's scope, not this effect's: a touch now, or the sign-out itself, ends this
            // effect, and the sign-out must still run to the end. Nothing may escape that scope.
            container.scope.launch {
                try { container.returnStationToTimeclock() } catch (e: CancellationException) { throw e } catch (_: Exception) { }
            }
        }
    }
}
