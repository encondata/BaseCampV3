package com.serversherpa.kiosk.ui.guards

import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.remember
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.serversherpa.kiosk.AppContainer
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import kotlinx.coroutines.flow.map

/** Whether this kiosk's saved setup is a Time Clock station's, as state: null until the saved
 *  setup has been read (KioskGuard waits for it, so a station never flashes the sign-in page;
 *  elsewhere null counts as no). */
@Composable
fun rememberIsTimeclockStation(container: AppContainer): State<Boolean?> =
    remember(container) { container.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
        .collectAsStateWithLifecycle(initialValue = null)
