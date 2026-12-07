package com.serversherpa.kiosk.ui.guards

import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavHostController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.ui.Routes
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.launch

/** On a Time Clock station a signed-in person is signed out after this long with no touch, key, typing or scan. */
const val STATION_SIGNED_IN_RETURN_MS = 300_000L

/**
 * While someone is signed in on a Time Clock station, [STATION_SIGNED_IN_RETURN_MS] with no
 * touch ([lastTouch]), no key or typed text (the container's `lastInput`: MainActivity notes every
 * key, focused or not; text fields note each change through [LocalStationActivity]), no scan and
 * no RFID burst signs them out and leaves the station on Welcome, as the Time Clock tile does.
 * Nothing is shown first. Touches inside a pop-up window aren't seen, as with the display's idle
 * timer. Signed out, or on any other kiosk, it does nothing ([StationIdleReturn] covers a
 * signed-out station's pages).
 *
 * The 5 minutes are real time, the screen off included: a station's screen goes off at the
 * system's timeout and the phone sleeps, and a `delay` stands still while it does. So the count
 * is on `SystemClock.elapsedRealtime` (sleep included), the wait is worked out from the last
 * activity, and each time the app comes back (screen on) the count is checked at once: past due,
 * the person is signed out before a touch could restart it; not yet, the wait is worked out again.
 */
@Composable
fun StationSignedInReturn(nav: NavHostController, lastTouch: Long) {
    val container = LocalAppContainer.current
    val auth by container.auth.state.collectAsStateWithLifecycle()
    val station by rememberIsTimeclockStation(container)
    val active = station == true && auth is AuthState.Authed
    val activeNow by rememberUpdatedState(active)
    // The last activity, on the elapsedRealtime clock: signing in or a touch restamps it as the new
    // value arrives, a scan or an RFID burst as it comes in; a key or typed text is the container's
    // own stamp.
    val stamped = remember(active, lastTouch) { SystemClock.elapsedRealtime() }
    val stampedNow by rememberUpdatedState(stamped)
    var scanned by remember { mutableLongStateOf(Long.MIN_VALUE) }
    LaunchedEffect(active) {
        if (active) merge(container.scanBus.events, container.rfid.bursts).collect { scanned = SystemClock.elapsedRealtime() }
    }
    // The latest activity a return has left from: the wait and the app coming back see the same one.
    var returnedFrom by remember { mutableLongStateOf(Long.MIN_VALUE) }
    // Bumped when the app comes back before the 5 minutes are up: the wait is worked out again.
    var rearm by remember { mutableIntStateOf(0) }

    fun returnToWelcome(from: Long) {
        if (from <= returnedFrom) return
        returnedFrom = from
        nav.navigate(Routes.HOME) { popUpTo(0) }
        // The app's scope, not an effect's: a touch now, or the sign-out itself, ends the effect,
        // and the sign-out must still run to the end. Nothing may escape that scope (the return
        // logs and retries its own failures). Started at once, so touches are held from here on.
        container.scope.launch(start = CoroutineStart.UNDISPATCHED) {
            try { container.returnStationToTimeclock() } catch (e: CancellationException) { throw e } catch (_: Exception) { }
        }
    }

    val input by container.lastInput.collectAsStateWithLifecycle()
    val lastActivity = maxOf(stamped, scanned, input)
    LaunchedEffect(active, lastActivity, rearm) {
        if (active) {
            while (true) {
                val left = STATION_SIGNED_IN_RETURN_MS - (SystemClock.elapsedRealtime() - lastActivity)
                if (left <= 0) break
                delay(left)
            }
            returnToWelcome(lastActivity)
        }
    }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(lifecycle, nav, container) {
        val observer = LifecycleEventObserver { _, event ->
            if ((event == Lifecycle.Event.ON_START || event == Lifecycle.Event.ON_RESUME) &&
                activeNow && container.auth.state.value is AuthState.Authed
            ) {
                val from = maxOf(stampedNow, scanned, container.lastInput.value)
                if (SystemClock.elapsedRealtime() - from >= STATION_SIGNED_IN_RETURN_MS) returnToWelcome(from) else rearm++
            }
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
}
