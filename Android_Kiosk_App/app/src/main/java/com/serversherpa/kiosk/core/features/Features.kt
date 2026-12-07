package com.serversherpa.kiosk.core.features

import com.serversherpa.kiosk.core.setup.SetupState

enum class FeatureId { SETUP, SCAN, ENROLL, CONTAINERS, TRUCKS, LOOKUP, LABELS, TIMECLOCK, SETTINGS, TIMECLOCK_STATION, ROLODEX, NOTIFICATIONS, TROUBLESHOOTING }

/** One launcher tile / route. `placeholder` features open the generic
 *  "not available yet" page; `alwaysAvailable` ones ignore setup state. */
data class KioskFeature(
    val id: FeatureId,
    val route: String,
    val title: String,
    val blurb: String,
    val placeholder: Boolean = false,
    val alwaysAvailable: Boolean = false,
)

/** Same order and copy as kiosk/src/lib/features.ts, except Label Printing: asset labels only here. */
val FEATURES: List<KioskFeature> = listOf(
    KioskFeature(FeatureId.SETUP, "setup", "Kiosk Setup", "Set up this kiosk for a move.", alwaysAvailable = true),
    KioskFeature(FeatureId.SCAN, "scan", "Scanning", "Scan assets, containers, and badges."),
    KioskFeature(FeatureId.ENROLL, "enroll", "RFID Enroll", "Scan an asset, then scan its RFID tag."),
    KioskFeature(FeatureId.CONTAINERS, "containers", "Containers", "Pack and unpack containers by scanning.", placeholder = true),
    KioskFeature(FeatureId.TRUCKS, "trucks", "Trucks", "Load and unload trucks by scanning.", placeholder = true),
    KioskFeature(FeatureId.LOOKUP, "lookup", "Asset Lookup", "Scan an asset to see what it is and where it goes."),
    KioskFeature(FeatureId.LABELS, "labels", "Label Printing", "Print asset labels."),
    KioskFeature(FeatureId.TIMECLOCK, "timeclock", "Timeclock", "Clock in and out of a move."),
    // The bundled hardware guides (assets/troubleshooting): open before setup and signed out.
    KioskFeature(FeatureId.TROUBLESHOOTING, "troubleshooting", "Troubleshooting", "Fix common problems with kiosk hardware.", alwaysAvailable = true),
    KioskFeature(FeatureId.SETTINGS, "settings", "Settings", "Appearance, sound, devices, and more.", alwaysAvailable = true),
)

fun feature(id: FeatureId): KioskFeature = FEATURES.first { it.id == id }

/** A Time Clock station's Home tile (kiosk/src/lib/features.ts TIMECLOCK_STATION_FEATURE): it
 *  signs the person out and leaves the station on Welcome. Not in [FEATURES], and no route of
 *  its own: Home runs it. */
val TIMECLOCK_STATION_FEATURE = KioskFeature(FeatureId.TIMECLOCK_STATION, "timeclock-station", "Time Clock", "Start the time clock for workers.")

/** The Rolodex (admins look up, edit and photograph workers; native apps only, so not in
 *  [FEATURES], whose order is the web kiosk's). It needs no move or setup step. */
val ROLODEX_FEATURE = KioskFeature(FeatureId.ROLODEX, "rolodex", "Rolodex", "Look up workers, edit their details, and take photos.", alwaysAvailable = true)

/** Notifications (push spec decision 11): the signed-in admin's inbox, with Mark read, Snooze and
 *  Hide. Native apps only, so not in [FEATURES]; no move or setup step, and no unread count. */
val NOTIFICATIONS_FEATURE = KioskFeature(FeatureId.NOTIFICATIONS, "notifications", "Notifications", "Read, snooze, and hide your notifications.", alwaysAvailable = true)

/** What Home shows (Jimmy owns these lists): every feature, plus the Rolodex and Notifications
 *  before Troubleshooting when [isAdmin] (rank 60+), so Troubleshooting always sits right before
 *  Settings. A Time Clock station shows its Time Clock tile first, then that same list without
 *  the regular Timeclock tile, which would clock in on the signed-in person's own account
 *  (Jimmy's "Full Home, 3 tiles explained", 2026-12-06; the web kiosk's STATION_TILES are
 *  unchanged). */
fun homeFeatures(stationType: String?, isAdmin: Boolean = false): List<KioskFeature> {
    val regular = if (!isAdmin) FEATURES
        else FEATURES.flatMap { if (it.id == FeatureId.TROUBLESHOOTING) listOf(ROLODEX_FEATURE, NOTIFICATIONS_FEATURE, it) else listOf(it) }
    return if (stationType == "timeclock") listOf(TIMECLOCK_STATION_FEATURE) + regular.filter { it.id != FeatureId.TIMECLOCK } else regular
}

/** The feature whose route the nav destination is (route may carry `?tab=`). */
fun featureForRoute(route: String?): KioskFeature? {
    val base = route?.substringBefore('?')?.substringBefore('/') ?: return null
    return FEATURES.firstOrNull { it.route == base }
}

/** The line on a tile [stationBlocks] grays. */
const val STATION_SCAN_LINE = "This phone is a Time Clock station. Set it up as a regular kiosk to scan."

/** Scanning, RFID Enroll and Label Printing can't work at a Time Clock station: it never has a
 *  scan type and never runs the move sync. */
fun stationBlocks(feature: KioskFeature, stationType: String?): Boolean =
    stationType == "timeclock" && feature.id in setOf(FeatureId.SCAN, FeatureId.ENROLL, FeatureId.LABELS)

/** Always in dev mode (all features are available, at a station too). Otherwise never what
 *  [stationBlocks] grays; always for alwaysAvailable features; the rest once setup is complete. */
fun featureAvailable(feature: KioskFeature, setupState: SetupState, devMode: Boolean = false, stationType: String? = null): Boolean =
    devMode || (!stationBlocks(feature, stationType) && (feature.alwaysAvailable || setupState.isComplete))
