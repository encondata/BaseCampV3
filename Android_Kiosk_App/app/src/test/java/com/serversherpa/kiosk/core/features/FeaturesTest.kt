package com.serversherpa.kiosk.core.features

import com.serversherpa.kiosk.core.features.FeatureId.*
import com.serversherpa.kiosk.core.setup.SetupState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FeaturesTest {
    @Test fun orderMatchesTheWebKiosk() {
        assertEquals(listOf("setup", "scan", "enroll", "containers", "trucks", "lookup", "labels", "timeclock", "troubleshooting", "settings"), FEATURES.map { it.route })
    }

    @Test fun lookupIsATileAfterTrucks() {
        val f = feature(FeatureId.LOOKUP)
        assertEquals("lookup", f.route)
        assertEquals("Asset Lookup", f.title)
        assertEquals("Scan an asset to see what it is and where it goes.", f.blurb)
        assertFalse(f.placeholder)
        assertFalse(featureAvailable(f, SetupState.INCOMPLETE))       // gated on setup
        assertTrue(featureAvailable(f, SetupState.COMPLETE))
        val ids = homeFeatures(null).map { it.id }
        assertEquals(ids.indexOf(FeatureId.TRUCKS) + 1, ids.indexOf(FeatureId.LOOKUP))
        assertEquals(FeatureId.LOOKUP, featureForRoute("lookup")?.id)
    }

    @Test fun onlySetupTroubleshootingAndSettingsAreAlwaysAvailable() {
        assertEquals(setOf(FeatureId.SETUP, FeatureId.TROUBLESHOOTING, FeatureId.SETTINGS), FEATURES.filter { it.alwaysAvailable }.map { it.id }.toSet())
    }

    @Test fun placeholdersAreContainersAndTrucks() {
        assertEquals(setOf(FeatureId.CONTAINERS, FeatureId.TRUCKS), FEATURES.filter { it.placeholder }.map { it.id }.toSet())
    }

    @Test fun labelPrintingIsAssetLabels() {
        assertEquals("Print asset labels.", feature(FeatureId.LABELS).blurb)
        assertEquals(FeatureId.LABELS, featureForRoute("labels/print")?.id)
        assertEquals(FeatureId.LABELS, featureForRoute("labels/printer")?.id)
    }

    @Test fun availabilityFollowsSetupStateUnlessDevMode() {
        val scan = feature(FeatureId.SCAN)
        assertFalse(featureAvailable(scan, SetupState.INCOMPLETE))
        assertFalse(featureAvailable(scan, SetupState.FAILED))
        assertTrue(featureAvailable(scan, SetupState.COMPLETE))
        assertTrue(featureAvailable(scan, SetupState.INCOMPLETE, devMode = true))
        assertTrue(featureAvailable(feature(FeatureId.SETTINGS), SetupState.INCOMPLETE))
    }

    @Test fun featureForRouteStripsQueryAndChildren() {
        assertEquals(FeatureId.SETTINGS, featureForRoute("settings?tab=admin")?.id)
        assertEquals(FeatureId.LABELS, featureForRoute("labels/printers")?.id)
        assertNull(featureForRoute("home"))
        assertNull(featureForRoute(null))
    }

    // ── A Time Clock station's Home: Jimmy's "Full Home, 3 tiles explained" (2026-12-06) ──

    @Test fun aTimeClockStationHomeIsTheTimeClockThenTheRegularList() {
        assertEquals(
            listOf(TIMECLOCK_STATION, SETUP, SCAN, ENROLL, CONTAINERS, TRUCKS, LOOKUP, LABELS, TROUBLESHOOTING, SETTINGS),
            homeFeatures("timeclock").map { it.id })
        assertEquals("Time Clock", homeFeatures("timeclock").first().title)
        assertEquals("Start the time clock for workers.", homeFeatures("timeclock").first().blurb)
        assertEquals(FEATURES, homeFeatures(null))
        assertEquals(FEATURES, homeFeatures("label"))                  // no Label or RFID station on Android
    }

    @Test fun anAdminAtATimeClockStationGetsTheRolodexAndNotificationsBeforeTroubleshooting() {
        assertEquals(
            listOf(TIMECLOCK_STATION, SETUP, SCAN, ENROLL, CONTAINERS, TRUCKS, LOOKUP, LABELS, ROLODEX, NOTIFICATIONS, TROUBLESHOOTING, SETTINGS),
            homeFeatures("timeclock", isAdmin = true).map { it.id })
    }

    @Test fun aTimeClockStationBlocksOnlyScanningEnrollAndLabels() {
        val every = FEATURES + listOf(TIMECLOCK_STATION_FEATURE, ROLODEX_FEATURE, NOTIFICATIONS_FEATURE)
        assertEquals(setOf(SCAN, ENROLL, LABELS), every.filter { stationBlocks(it, "timeclock") }.map { it.id }.toSet())
        assertTrue(every.none { stationBlocks(it, null) })              // a regular kiosk
        assertTrue(every.none { stationBlocks(it, "label") })
    }

    @Test fun blockedTilesStayBlockedWithSetupComplete() {
        for (id in listOf(SCAN, ENROLL, LABELS)) assertFalse(featureAvailable(feature(id), SetupState.COMPLETE, stationType = "timeclock"))
        assertTrue(featureAvailable(feature(LOOKUP), SetupState.COMPLETE, stationType = "timeclock"))
        assertFalse(featureAvailable(feature(LOOKUP), SetupState.INCOMPLETE, stationType = "timeclock"))   // the regular setup rule
        assertTrue(featureAvailable(feature(SETUP), SetupState.INCOMPLETE, stationType = "timeclock"))
        assertTrue(featureAvailable(feature(SCAN), SetupState.COMPLETE, stationType = null))
    }

    /** Ruling R2: developer mode keeps its meaning, "all features are available". */
    @Test fun developerModeOpensEverythingEvenAtAStation() {
        assertTrue(featureAvailable(feature(SCAN), SetupState.COMPLETE, devMode = true, stationType = "timeclock"))
        for (f in homeFeatures("timeclock", isAdmin = true)) assertTrue(featureAvailable(f, SetupState.INCOMPLETE, devMode = true, stationType = "timeclock"))
    }

    // ── Rolodex: admins only, on the full Home and a Time Clock station's (spec §3.1, 2026-12-06) ──

    @Test fun anAdminsFullHomeHasTheRolodexBeforeSettings() {
        val ids = homeFeatures(null, isAdmin = true).map { it.id }
        assertTrue(FeatureId.ROLODEX in ids)
        // Rolodex, then Notifications, then Troubleshooting, then Settings.
        assertEquals(ids.indexOf(FeatureId.SETTINGS) - 3, ids.indexOf(FeatureId.ROLODEX))
        assertEquals(FEATURES.size + 2, ids.size)
        assertEquals("rolodex", ROLODEX_FEATURE.route)
        assertEquals("Rolodex", ROLODEX_FEATURE.title)
        // Ruling S16: the same words as the iOS tile.
        assertEquals("Look up workers, edit their details, and take photos.", ROLODEX_FEATURE.blurb)
        // No move or setup step: the tile is usable on a kiosk that isn't set up.
        assertTrue(featureAvailable(ROLODEX_FEATURE, SetupState.INCOMPLETE))
    }

    @Test fun aNonAdminNeverSeesTheRolodex() {
        assertFalse(FeatureId.ROLODEX in homeFeatures(null, isAdmin = false).map { it.id })
        assertEquals(FEATURES, homeFeatures(null, isAdmin = false))
    }

    /** The parity lists stay as they were: the Rolodex is a tile outside FEATURES. */
    @Test fun theRolodexStaysOutOfFeatures() {
        assertFalse(FEATURES.any { it.id == FeatureId.ROLODEX })
    }

    // ── Notifications: admins only, after the Rolodex and before Settings (spec decision 11) ──

    @Test fun admin_home_has_notifications_before_settings() {
        val ids = homeFeatures(null, isAdmin = true).map { it.id }
        assertTrue(FeatureId.NOTIFICATIONS in ids)
        assertEquals(ids.indexOf(FeatureId.ROLODEX) + 1, ids.indexOf(FeatureId.NOTIFICATIONS))
        assertEquals(ids.indexOf(FeatureId.SETTINGS) - 2, ids.indexOf(FeatureId.NOTIFICATIONS))
        assertEquals("notifications", NOTIFICATIONS_FEATURE.route)
        assertEquals("Notifications", NOTIFICATIONS_FEATURE.title)
        // It is just the inbox: no move or setup step.
        assertTrue(featureAvailable(NOTIFICATIONS_FEATURE, SetupState.INCOMPLETE))
        assertFalse(NOTIFICATIONS_FEATURE.placeholder)
        assertFalse(FEATURES.any { it.id == FeatureId.NOTIFICATIONS })
    }

    @Test fun non_admin_home_has_no_notifications() {
        assertFalse(FeatureId.NOTIFICATIONS in homeFeatures(null, isAdmin = false).map { it.id })
        assertFalse(FeatureId.NOTIFICATIONS in homeFeatures(null).map { it.id })
    }

    // ── Troubleshooting: every Home, right before Settings, open before setup ──

    @Test fun troubleshootingSitsRightBeforeSettingsOnEveryHome() {
        val tail = listOf(FeatureId.TROUBLESHOOTING, FeatureId.SETTINGS)
        assertEquals(tail, homeFeatures(null).map { it.id }.takeLast(2))
        assertEquals(
            listOf(FeatureId.ROLODEX, FeatureId.NOTIFICATIONS, FeatureId.TROUBLESHOOTING, FeatureId.SETTINGS),
            homeFeatures(null, isAdmin = true).map { it.id }.takeLast(4),
        )
        assertEquals(tail, homeFeatures("timeclock").map { it.id }.takeLast(2))
        assertEquals(
            listOf(FeatureId.ROLODEX, FeatureId.NOTIFICATIONS, FeatureId.TROUBLESHOOTING, FeatureId.SETTINGS),
            homeFeatures("timeclock", isAdmin = true).map { it.id }.takeLast(4),
        )
    }

    @Test fun troubleshootingIsAlwaysAvailableWithTheWebCopy() {
        val f = feature(FeatureId.TROUBLESHOOTING)
        assertEquals("troubleshooting", f.route)
        assertEquals("Troubleshooting", f.title)
        assertEquals("Fix common problems with kiosk hardware.", f.blurb)
        assertFalse(f.placeholder)
        assertTrue(featureAvailable(f, SetupState.INCOMPLETE))
        assertTrue(featureAvailable(f, SetupState.FAILED))
    }

    /** The shell's section comes from the route: a topic page belongs to Troubleshooting. */
    @Test fun aTopicRouteIsTroubleshooting() {
        assertEquals(FeatureId.TROUBLESHOOTING, featureForRoute("troubleshooting")?.id)
        assertEquals(FeatureId.TROUBLESHOOTING, featureForRoute("troubleshooting/{topicId}")?.id)
        assertEquals(FeatureId.TROUBLESHOOTING, featureForRoute("troubleshooting/zebra-ds22")?.id)
    }
}
