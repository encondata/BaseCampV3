package com.serversherpa.kiosk.ui.guards

import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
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
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.launch

/** On a Time Clock station a signed-in person is signed out after this long with no touch, key, typing or scan. */
const val STATION_SIGNED_IN_RETURN_MS = 300_000L

/**
 * While someone is signed in on a Time Clock station, [STATION_SIGNED_IN_RETURN_MS] with no
 * touch ([lastTouch]), no key or typed text (the container's `lastInput`: MainActivity notes every
 * key, focused or not; text fields note each change through [LocalStationActivity], and the Write
 * NFC card dialog each card, button press and Back), no scan and no RFID burst signs them out and leaves
 * the station on Welcome, as the Time Clock tile does. Nothing is shown first. Other touches
 * inside a pop-up window aren't seen, as with the display's idle timer. Signed out, or on any
 * other kiosk, it does nothing ([StationIdleReturn] covers a signed-out station's pages).
 *
 * The 5 minutes are real time, the screen off included: a station's screen goes off at the
 * system's timeout and the phone sleeps, and a `delay` stands still while it does. So the count
 * is on `SystemClock.elapsedRealtime` (sleep included), the wait is worked out from the last
 * activity, and each time the app comes back (screen on) the count is checked at once: past due,
 * the person is signed out before a touch could restart it; not yet, the wait is worked out again.
 *
 * The count is the container's ([StationSignedInCount]), not this composition's: the activity can
 * finish while someone is signed in (Back on Home, a swipe from Recents) and the process keeps the
 * session, so the next composition counts on from the last activity rather than 5 fresh minutes.
 * A process that ends takes nothing with it: AppContainer.start never adopts a restored session
 * at a Time Clock station.
 */
@Composable
fun StationSignedInReturn(nav: NavHostController, lastTouch: Long) {
    val container = LocalAppContainer.current
    val count = container.stationCount
    val auth by container.auth.state.collectAsStateWithLifecycle()
    val station by rememberIsTimeclockStation(container)
    // Whoever is signed in at a Time Clock station, or null.
    val session = (auth as? AuthState.Authed)?.takeIf { station == true }
    val active = session != null
    // A session not counted before (a sign-in) starts its count here, as it arrives; one already
    // counted (a composition that came back) goes on from its last activity.
    val begun = remember(session) { session?.let(count::begin) ?: Long.MIN_VALUE }
    // A touch restamps the count: a change of the root's stamp after this composition first saw it
    // (a new composition's first value is no touch), and only while counting.
    val touch = remember { SeenTouch(lastTouch) }
    SideEffect {
        if (lastTouch != touch.at) {
            touch.at = lastTouch
            if (active) count.note()
        }
        // Signed out, or known to be a regular kiosk now: nobody is counted.
        if (auth !is AuthState.Authed || station == false) count.end()
    }
    LaunchedEffect(active) {
        if (active) merge(container.scanBus.events, container.rfid.bursts).collect { count.note() }
    }
    // Bumped when the app comes back before the 5 minutes are up: the wait is worked out again.
    var rearm by remember { mutableIntStateOf(0) }

    fun returnToWelcome(from: Long) {
        if (!count.leaveFrom(from)) return
        nav.navigate(Routes.HOME) { popUpTo(0) }
        // The app's scope, not an effect's: a touch now, or the sign-out itself, ends the effect,
        // and the sign-out must still run to the end. Nothing may escape that scope (the return
        // logs and retries its own failures). Started at once, so touches are held from here on.
        container.scope.launch(start = CoroutineStart.UNDISPATCHED) {
            try { container.returnStationToTimeclock() } catch (e: CancellationException) { throw e } catch (_: Exception) { }
        }
    }

    val stamp by count.stamp.collectAsStateWithLifecycle()
    val input by container.lastInput.collectAsStateWithLifecycle()
    // A new activity restarts the wait; each wait reads the latest from the container itself.
    val lastActivity = maxOf(begun, stamp, input)
    LaunchedEffect(active, lastActivity, rearm) {
        if (active) {
            while (true) {
                val from = count.lastActivity(container.lastInput.value)
                val left = STATION_SIGNED_IN_RETURN_MS - (SystemClock.elapsedRealtime() - from)
                if (left <= 0) {
                    returnToWelcome(from)
                    break
                }
                delay(left)
            }
        }
    }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(lifecycle, nav, container) {
        val observer = LifecycleEventObserver { _, event ->
            // The session the count holds, still signed in: also as a composition that came back
            // first sees the activity started, before the station type has loaded.
            if ((event == Lifecycle.Event.ON_START || event == Lifecycle.Event.ON_RESUME) &&
                count.counts(container.auth.state.value)
            ) {
                val from = count.lastActivity(container.lastInput.value)
                if (SystemClock.elapsedRealtime() - from >= STATION_SIGNED_IN_RETURN_MS) returnToWelcome(from) else rearm++
            }
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
}

/** The root's touch stamp as [StationSignedInReturn] last saw it. */
private class SeenTouch(var at: Long)

/**
 * A signed-in Time Clock station's count for [StationSignedInReturn], on the elapsedRealtime
 * clock. The container holds it, so it outlives the composition. Used on the main thread only,
 * except [stamp], which anything may read.
 */
class StationSignedInCount {
    /** The session counted, by identity: each sign-in is a new [AuthState.Authed]. */
    private var session: AuthState.Authed? = null
    private val _stamp = MutableStateFlow(Long.MIN_VALUE)
    /** The last sign-in, touch, scan or RFID burst. Keys and [LocalStationActivity]'s calls (typed
     *  text, the Write NFC card dialog) are the container's own stamp (`lastInput`), read beside it
     *  by [lastActivity]. */
    val stamp: StateFlow<Long> = _stamp.asStateFlow()
    /** The latest activity a return has left from: one return per stretch of quiet. */
    private var returnedFrom = Long.MIN_VALUE

    /** [s] is signed in at the station: a session not counted before starts its count now (its
     *  sign-in is the activity). Returns the count's stamp. */
    fun begin(s: AuthState.Authed): Long {
        if (s !== session) {
            session = s
            _stamp.value = SystemClock.elapsedRealtime()
        }
        return _stamp.value
    }

    /** A touch, a scan or an RFID burst. */
    fun note() { _stamp.value = SystemClock.elapsedRealtime() }

    /** Nobody to count: signed out, or no longer a Time Clock station. */
    fun end() { session = null }

    /** Whether [state] is the session being counted. */
    fun counts(state: AuthState): Boolean = state is AuthState.Authed && state === session

    /** The last activity of any kind: [stamp], or [input] (a key or a [LocalStationActivity] call)
     *  when later. */
    fun lastActivity(input: Long): Long = maxOf(_stamp.value, input)

    /** Claims the return for the quiet that started at [from]; false when one already left from
     *  it or from later activity. */
    fun leaveFrom(from: Long): Boolean {
        if (from <= returnedFrom) return false
        returnedFrom = from
        return true
    }
}
