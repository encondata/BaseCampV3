package com.serversherpa.kiosk.ui.guards

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.changedToDown
import androidx.compose.ui.input.pointer.pointerInput
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavHostController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.ui.Routes
import kotlinx.coroutines.delay

/** On a Time Clock station an untouched signed-out page goes back to the time clock after this long. */
const val TIMECLOCK_RETURN_MS = 60_000L

/** Counts as activity for a Time Clock station's returns: text fields call it on every change,
 *  since typing on the system keyboard sends no touch or key the app's window sees, and the Write
 *  NFC card dialog on each card, button press and Back (its own window, and its cards skip the
 *  scan bus). Called on the main thread: it may write Compose state. KioskApp points it at the
 *  signed-in return's count (AppContainer.noteTyping); on [StationIdleReturn]'s pages it restarts
 *  that page's count, then passes it on. A no-op outside KioskApp. */
val LocalStationActivity = staticCompositionLocalOf<() -> Unit> { {} }

/**
 * The pages a signed-out Time Clock station can reach from Welcome's gear (sign-in, and Settings
 * from sign-in's gear) go back to Welcome after [TIMECLOCK_RETURN_MS] with no touch, so a
 * worker who wandered in can't strand the station there (Login.tsx's idle return). Any touch,
 * a change of [restartKey] (typed text), or a call to [LocalStationActivity] starts the count
 * again. Signed in, or on any other kiosk, it does nothing. While [paused] (a matched fingerprint
 * the server is checking) it waits, then counts again from the start, so a sign-in under way is
 * never cut off: [isPaused] (default: [paused]) is read once more right after the delay, since
 * [paused] arrives by recomposition and can be a frame late; if it is true then, the count runs
 * again (a pause that ended before it ever recomposed would otherwise strand the page). [onLeave]
 * runs right before the page is left (the sign-in page closes its fingerprint prompt there, which
 * would otherwise stay up through the page's fade-out).
 */
@Composable
fun StationIdleReturn(nav: NavHostController, restartKey: Any? = null, paused: Boolean = false,
    isPaused: (() -> Boolean)? = null,
    onLeave: () -> Unit = {},
    content: @Composable () -> Unit,
) {
    val pausedNow by rememberUpdatedState(isPaused ?: { paused })
    val leaving by rememberUpdatedState(onLeave)
    val container = LocalAppContainer.current
    val auth by container.auth.state.collectAsStateWithLifecycle()
    val station by rememberIsTimeclockStation(container)
    val active = station == true && auth == AuthState.Anon
    var touched by remember { mutableIntStateOf(0) }
    // Passed on to the provider above too (KioskApp's), so typing here also counts signed in.
    val outer = LocalStationActivity.current
    val bump: () -> Unit = remember(outer) { { touched++; outer() } }
    LaunchedEffect(active, paused, touched, restartKey) {
        if (active && !paused) {
            delay(TIMECLOCK_RETURN_MS)
            // A pause that recomposes cancels and restarts this effect; one that began and ended
            // between two frames never does, so count again here instead of giving up.
            while (pausedNow()) delay(TIMECLOCK_RETURN_MS)
            leaving()
            nav.navigate(Routes.HOME) { popUpTo(0) }
        }
    }
    Box(
        Modifier.fillMaxSize().pointerInput(Unit) {
            awaitPointerEventScope {
                while (true) {
                    val e = awaitPointerEvent(PointerEventPass.Initial)
                    if (e.changes.any { it.changedToDown() }) touched++
                }
            }
        },
    ) { CompositionLocalProvider(LocalStationActivity provides bump) { content() } }
}
