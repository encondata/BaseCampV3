package com.serversherpa.kiosk.ui.guards

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavHostController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.features.KioskFeature
import com.serversherpa.kiosk.core.features.featureAvailable
import com.serversherpa.kiosk.core.setup.SetupState
import com.serversherpa.kiosk.ui.Routes
import kotlinx.coroutines.flow.combine

/**
 * Redirects to Home unless the feature is usable in the kiosk's setup state and station type
 * (the rule Home grays its tiles by; dev mode overrides; [stationBlocked] false skips the station
 * part for a route that is not one of the Home tiles' own). A setup an administrator just cleared
 * (the Clear Setup notice is up) goes to Kiosk Setup instead, popping this screen so Back
 * doesn't return to it. Nothing happens when the kiosk is already on Setup.
 */
@Composable
fun SetupGate(feature: KioskFeature, nav: NavHostController, stationBlocked: Boolean = true, content: @Composable () -> Unit) {
    val container = LocalAppContainer.current
    // One combine, so the decision waits for developer mode too: it can't bounce a dev-mode
    // station Home before the flag loads.
    val setup by remember(container) {
        combine(container.prefs.setupStateWithClearNotice, container.prefs.setupSelection, container.prefs.devMode) { (state, clearNotice), selection, devMode ->
            GateInputs(state, clearNotice, selection?.stationType, devMode)
        }
    }.collectAsStateWithLifecycle(initialValue = null)
    val (state, clearNotice, stationType, devMode) = setup ?: return   // still reading
    // [stationBlocked] false: this route isn't one of the Home tiles' own (Printer Setup), so a station's block doesn't apply.
    if (featureAvailable(feature, state, devMode, if (stationBlocked) stationType else null)) content()
    else LaunchedEffect(clearNotice) {
        // A Clear Setup sends the person to Kiosk Setup while this screen is still
        // composed (leaving); bouncing them Home from here would pop Setup right off.
        if (nav.currentDestination?.route == Routes.SETUP) return@LaunchedEffect
        if (clearNotice) nav.navigate(Routes.SETUP) { popUpTo(Routes.HOME); launchSingleTop = true }
        else nav.navigate(Routes.HOME) { popUpTo(Routes.HOME) { inclusive = true } }
    }
}

private data class GateInputs(val state: SetupState, val clearNotice: Boolean, val stationType: String?, val devMode: Boolean)
