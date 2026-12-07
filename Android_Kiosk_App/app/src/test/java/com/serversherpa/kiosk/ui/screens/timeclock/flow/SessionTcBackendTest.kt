package com.serversherpa.kiosk.ui.screens.timeclock.flow

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.test.core.app.ApplicationProvider
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.ClockInIn
import com.serversherpa.kiosk.core.model.ClockOutIn
import com.serversherpa.kiosk.core.model.KioskPeopleSync
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.model.KioskTimeclockPerson
import com.serversherpa.kiosk.core.model.KioskTimeclockStatus
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.db.KioskDatabase
import com.serversherpa.kiosk.data.db.toEntity
import com.serversherpa.kiosk.data.identity.Identity
import com.serversherpa.kiosk.data.prefs.KioskPrefs
import java.io.File
import java.time.ZoneId
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class SessionTcBackendTest {
    @get:Rule val tmp = TemporaryFolder()

    private val row = KioskPersonRow(
        "p1", "Jimmy Henderson", "James", "Henderson", "Jimmy", "100348", true, true,
        badge_uid = "B-UID-1", job_title = "Crew lead", external_id = "E-42",
    )
    private val old = KioskPersonRow("old", "Gone Person", "Gone", "Person", badge_uid = "B-OLD")
    private val a = KioskPersonRow("a", "Ann Abbott", "Ann", "Abbott", is_worker = true, badge_uid = "B-A")
    private val b = KioskPersonRow("b", "Ben Brown", "Ben", "Brown", is_worker = true, badge_uid = "B-B")

    private class Rig(val backend: SessionTcBackend, val api: FakeKioskApi, val db: KioskDatabase, val prefs: KioskPrefs, val identity: Identity)

    private fun TestScope.rig(): Rig {
        val db = KioskDatabase.inMemory(ApplicationProvider.getApplicationContext())
        val prefs = KioskPrefs(PreferenceDataStoreFactory.create(scope = backgroundScope) { File(tmp.root, "tc.preferences_pb") })
        val identity = Identity(prefs)
        val api = FakeKioskApi()
        return Rig(SessionTcBackend(db, api, identity, prefs), api, db, prefs, identity)
    }

    private suspend fun Rig.table() = db.people().all().map { it.toRow() }.sortedBy { it.id }

    @Test fun peopleComeFromTheServerAndTzRidesOnEveryStatusReadAndPunch() = runTest {
        val r = rig()
        r.prefs.setSetupSelection(KioskSetupSelection("i1", "Move", "s1", "Site", "source", "pre_stage", "Pre-stage"))
        var clockIn: ClockInIn? = null
        var clockOut: ClockOutIn? = null
        r.api.apply {
            people = { KioskPeopleSync("now", listOf(row)) }
            clockInResult = { clockIn = it; KioskTimeclockStatus(KioskTimeclockPerson(it.person_id, "Jimmy Henderson"), true) }
            clockOutResult = { clockOut = it; KioskTimeclockStatus(KioskTimeclockPerson(it.person_id, "Jimmy Henderson"), false) }
        }

        assertEquals(listOf(row), r.backend.people())

        r.backend.status("p1")
        r.backend.clockIn("p1")
        r.backend.clockOut("p1")
        val zone = ZoneId.systemDefault().id
        assertEquals(listOf(zone), r.api.statusZones)
        val serial = r.identity.get().serial
        assertEquals(ClockInIn(serial, "p1", "s1", "i1", zone), clockIn)
        assertEquals(ClockOutIn(serial, "p1", zone), clockOut)
    }

    @Test fun peopleReadTheServerAndReplaceThePhonesList() = runTest {
        val r = rig()
        r.db.people().insertAll(listOf(old.toEntity()))
        r.api.people = { KioskPeopleSync("now", listOf(a, b)) }
        assertEquals(listOf(a, b), r.backend.people())
        assertEquals(listOf(a, b), r.table())                               // old is gone
    }

    /** Offline, refused or broken: the phone keeps the list it has, and nothing is written. */
    @Test fun offlineOrRefusedKeepsThePhonesList() = runTest {
        val r = rig()
        r.db.people().insertAll(listOf(old.toEntity()))
        for (failure in listOf(ApiError(0, "network"), ApiError(403, "forbidden"), ApiError(500, "unknown_error"))) {
            r.api.people = { throw failure }
            assertEquals(failure.code, listOf(old), r.backend.people())
            assertEquals(failure.code, listOf(old), r.table())
        }
    }

    @Test fun savedPeopleIsThePhonesListWithNoServerCall() = runTest {
        val r = rig()
        r.db.people().insertAll(listOf(old.toEntity()))
        r.api.people = { KioskPeopleSync("now", listOf(a, b)) }
        assertEquals(listOf(old), r.backend.savedPeople())
        assertFalse("syncPeople" in r.api.calls)
        assertEquals(listOf(old), r.table())
    }

    /** An empty list that the server really sent is the server's answer: the table is emptied. */
    @Test fun anEmptyButSuccessfulServerListEmptiesTheTable() = runTest {
        val r = rig()
        r.db.people().insertAll(listOf(old.toEntity()))
        r.api.people = { KioskPeopleSync("now", emptyList()) }
        assertEquals(emptyList<KioskPersonRow>(), r.backend.people())
        assertEquals(emptyList<KioskPersonRow>(), r.table())
    }

    /** A cancellation is not a failure: it is rethrown, not answered with the saved list, and
     *  the table stays as it was. */
    @Test fun aCancelledReadRethrowsAndLeavesTheTableAlone() = runTest {
        val r = rig()
        r.db.people().insertAll(listOf(old.toEntity()))
        r.api.people = { throw CancellationException("cancelled") }
        try { r.backend.people(); fail("expected the cancellation to be rethrown") } catch (e: CancellationException) { assertEquals("cancelled", e.message) }
        assertEquals(listOf(old), r.table())
        // The view model's timeout cancels a held read the same way.
        val held = CompletableDeferred<KioskPeopleSync>()
        r.api.people = { held.await() }
        val result = withTimeoutOrNull(1_000) { r.backend.people() }
        assertNull(result)
        assertEquals(listOf(old), r.table())
    }

    /** The scope that asked goes away while the server read is held: nothing is written. */
    @Test fun aHeldReadThatItsScopeCancelsLeavesTheTableAlone() = runTest {
        val r = rig()
        r.db.people().insertAll(listOf(old.toEntity()))
        val held = CompletableDeferred<KioskPeopleSync>()
        r.api.people = { held.await() }
        val job = async(start = CoroutineStart.UNDISPATCHED) { r.backend.people() }
        runCurrent()
        assertFalse(job.isCompleted)
        job.cancel()
        runCurrent()
        assertTrue(job.isCancelled)
        assertEquals(listOf(old), r.table())
    }
}
