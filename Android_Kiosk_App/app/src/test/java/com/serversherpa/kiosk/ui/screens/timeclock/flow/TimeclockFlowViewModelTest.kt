package com.serversherpa.kiosk.ui.screens.timeclock.flow

import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.core.model.KioskTimeclockPerson
import com.serversherpa.kiosk.core.model.KioskTimeclockStatus
import com.serversherpa.kiosk.core.settings.DEFAULT_APPEARANCE
import com.serversherpa.kiosk.core.settings.hslToArgb
import com.serversherpa.kiosk.ui.flash.FlashController
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private val JIMMY = KioskPersonRow(
    "p1", "Jimmy Henderson", "James", "Henderson", "Jimmy", "000000000000000000100348", true, true,
    badge_uid = "B-UID-1", job_title = "Crew lead", external_id = "E-42",
)
private val TINA = KioskPersonRow("p2", "Tina Timeclock", "Tina", "Timeclock", null, "1003", true, false)
private val ANN = KioskPersonRow("p-ann", "Ann Abbott", "Ann", "Abbott", is_worker = true, badge_uid = "B-ANN")
private val BEN = KioskPersonRow("p-ben", "Ben Brown", "Ben", "Brown", is_worker = true, badge_uid = "B-BEN")

private fun off(id: String) = KioskTimeclockStatus(KioskTimeclockPerson(id, if (id == "p1") "Jimmy Henderson" else "Tina Timeclock"), clocked_in = false)
private fun on(id: String) = off(id).copy(clocked_in = true, today_minutes = 444)

/** Records every call; each answer is a swappable suspend lambda so a test can hold one open. */
class FakeTcBackend : TcBackend {
    val calls = ArrayList<String>()
    var peopleResult: suspend () -> List<KioskPersonRow> = { listOf(JIMMY, TINA) }
    /** The phone's own list ([TcBackend.savedPeople]); not recorded in [calls]. */
    var savedResult: suspend () -> List<KioskPersonRow>? = { null }
    var statusResult: suspend (String) -> KioskTimeclockStatus = { off(it) }
    var clockInResult: suspend (String) -> KioskTimeclockStatus = { on(it) }
    var clockOutResult: suspend (String) -> KioskTimeclockStatus = { off(it) }
    override suspend fun people(): List<KioskPersonRow> { calls += "people"; return peopleResult() }
    override suspend fun savedPeople(): List<KioskPersonRow>? = savedResult()
    override suspend fun status(personId: String): KioskTimeclockStatus { calls += "status:$personId"; return statusResult(personId) }
    override suspend fun clockIn(personId: String): KioskTimeclockStatus { calls += "clockIn:$personId"; return clockInResult(personId) }
    override suspend fun clockOut(personId: String): KioskTimeclockStatus { calls += "clockOut:$personId"; return clockOutResult(personId) }
}

@OptIn(ExperimentalCoroutinesApi::class)
class TimeclockFlowViewModelTest {
    private val unreachable = "Can't reach the portal. Your punch was not recorded. Try again."
    private val changed = "Your status changed. Please choose again."
    private val notFound = "We couldn't find that code."

    private class Rig(val vm: TimeclockFlowViewModel, val backend: FakeTcBackend, val flash: FlashController, val exits: MutableList<Unit>)

    private fun TestScope.rig(
        mode: TcMode = TcMode.KIOSK,
        backend: FakeTcBackend = FakeTcBackend(),
        reloads: MutableSharedFlow<Unit> = MutableSharedFlow(),
    ): Rig {
        val flash = FlashController(backgroundScope)
        val vm = TimeclockFlowViewModel(mode, backend, flash, sound = null, appearance = flowOf(DEFAULT_APPEARANCE), peopleReloads = reloads, scopeOverride = backgroundScope)
        val exits = ArrayList<Unit>()
        backgroundScope.launch { vm.exits.collect { exits += it } }
        runCurrent()
        return Rig(vm, backend, flash, exits)
    }

    private val Rig.step get() = vm.state.value.flow.step
    private val Rig.ui get() = vm.state.value

    /** Name → Jimmy (by badge) → Is this you? → Yes. */
    private fun TestScope.toAction(r: Rig) {
        r.vm.onScan("B-UID-1"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        r.vm.confirmYes(); runCurrent()
        assertEquals(TcStep.ACTION, r.step)
    }

    // ---- start, people, finding a person ----

    @Test fun kioskModeStartsOnNameAndLoadsThePeople() = runTest {
        val r = rig()
        assertEquals(TcStep.NAME, r.step)
        assertEquals(listOf("people"), r.backend.calls)
        assertEquals(2, r.ui.rosterSize)
    }

    @Test fun aTypedBadgeIdentifiesAtOnceButAnAmbiguousPrefixWaits() = runTest {
        val r = rig()
        r.vm.onType("1003"); runCurrent()                // 1003 is also the start of 100348
        assertEquals(TcStep.NAME, r.step)
        assertEquals("1003", r.ui.query)
        r.vm.onType("100348"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p1", r.ui.flow.status?.person?.id)
        assertEquals("", r.ui.query)
        assertEquals(hslToArgb(DEFAULT_APPEARANCE.goodScan), r.flash.state.value?.argb)
    }

    @Test fun searchShowsMatchesAndSearchPicksASingleOne() = runTest {
        val r = rig()
        r.vm.onType("hen jim"); runCurrent()
        assertEquals(listOf("p1"), r.ui.results.map { it.id })
        r.vm.onSearch(); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        r.vm.confirmNo(); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        r.vm.onType("nobody"); runCurrent()
        assertTrue(r.ui.noMatches)
        r.vm.onSearch(); runCurrent()
        assertEquals("No one matches that name.", r.ui.shownMessage)
        assertEquals("nobody", r.ui.query)          // a name that matches nobody stays to fix
        assertFalse(r.ui.noMatches)                 // the message replaces the hint
    }

    @Test fun anUnknownQrShowsNotFoundAndTheNotFoundFlashThenClears() = runTest {
        val r = rig()
        r.vm.onScan("ASSET-000123"); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        assertEquals(notFound, r.ui.shownMessage)
        assertEquals(hslToArgb(DEFAULT_APPEARANCE.notFoundScan), r.flash.state.value?.argb)
        assertTrue(r.backend.calls.none { it.startsWith("status:") })    // no status read for a code nobody owns
        advanceTimeBy(MESSAGE_MS - 1); runCurrent()
        assertEquals(notFound, r.ui.shownMessage)
        advanceTimeBy(2); runCurrent()
        assertNull(r.ui.shownMessage)
    }

    @Test fun scansAreIgnoredOffTheTypingSteps() = runTest {
        val r = rig()
        toAction(r)
        r.vm.onScan("1003"); runCurrent()
        assertEquals(TcStep.ACTION, r.step)
        assertEquals("p1", r.ui.flow.status?.person?.id)
    }

    @Test fun aStatusReadThatFailsSaysSoAndStaysOnName() = runTest {
        val backend = FakeTcBackend().apply { statusResult = { throw ApiError(0, "network") } }
        val r = rig(backend = backend)
        r.vm.onScan("B-UID-1"); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        assertEquals("Can't reach the portal. Try again.", r.ui.shownMessage)
        backend.statusResult = { throw ApiError(500, "boom") }
        r.vm.onScan("B-UID-1"); runCurrent()
        assertEquals("Something went wrong. Try again.", r.ui.shownMessage)
    }

    @Test fun aStatusReadTimesOutAfterTenSeconds() = runTest {
        val backend = FakeTcBackend().apply { statusResult = { awaitCancellation() } }
        val r = rig(backend = backend)
        r.vm.onScan("B-UID-1"); runCurrent()
        assertTrue(r.ui.looking)
        advanceTimeBy(READ_TIMEOUT_MS - 1); runCurrent()
        assertTrue(r.ui.looking)
        advanceTimeBy(2); runCurrent()
        assertFalse(r.ui.looking)
        assertEquals("Can't reach the portal. Try again.", r.ui.shownMessage)
    }

    @Test fun aLateStatusAnswerAfterLeavingIsDropped() = runTest {
        val gate = CompletableDeferred<KioskTimeclockStatus>()
        val backend = FakeTcBackend().apply { statusResult = { gate.await() } }
        val r = rig(backend = backend)
        r.vm.onScan("B-UID-1"); runCurrent()
        r.vm.back(); runCurrent()                     // kiosk: Back on Name leaves
        assertEquals(1, r.exits.size)
        gate.complete(off("p1")); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        assertNull(r.ui.flow.status)
    }

    @Test fun noPeopleOnAKioskSaysSyncFromKioskSetup() = runTest {
        val r = rig(backend = FakeTcBackend().apply { peopleResult = { emptyList() } })
        assertEquals("No people on this kiosk. Sync from Kiosk Setup.", r.ui.shownMessage)
    }

    @Test fun aPeopleListThatFailsToLoadSaysSo() = runTest {
        val r = rig(backend = FakeTcBackend().apply { peopleResult = { throw ApiError(0, "network") } })
        assertEquals("Can't load the people list. Try again shortly.", r.ui.shownMessage)
    }

    /** A station's reloads (a paused retry, a key that arrives) read the server, even when the
     *  backend has a saved list it could show instead. */
    @Test fun aStationReloadReadsTheServerEvenWithASavedList() = runTest {
        val reloads = MutableSharedFlow<Unit>()
        val backend = FakeTcBackend().apply { savedResult = { listOf(ANN, BEN) } }
        val r = rig(mode = TcMode.STATION, backend = backend, reloads = reloads)
        assertEquals(1, backend.calls.count { it == "people" })
        backend.peopleResult = { listOf(JIMMY) }
        reloads.emit(Unit); runCurrent()
        assertEquals(2, backend.calls.count { it == "people" })
        assertEquals(1, r.ui.rosterSize)
    }

    /** A sync finishing (or its data being cleared) re-reads the saved table, not the server. */
    @Test fun aReloadFromASyncReadsTheSavedListWhenTheBackendHasOne() = runTest {
        val reloads = MutableSharedFlow<Unit>()
        val saved = ArrayList<String>()
        val backend = FakeTcBackend().apply { savedResult = { saved += "saved"; listOf(ANN) } }
        val r = rig(backend = backend, reloads = reloads)
        assertEquals(1, backend.calls.count { it == "people" })
        saved.clear()
        backend.savedResult = { saved += "saved"; listOf(ANN, BEN) }
        reloads.emit(Unit); runCurrent()
        assertEquals(listOf("saved"), saved)
        assertEquals(1, backend.calls.count { it == "people" })       // the server was not read again
        assertEquals(2, r.ui.rosterSize)
        r.vm.onType("Ben"); runCurrent()
        assertEquals(listOf("p-ben"), r.ui.results.map { it.id })
        // Cleared: the saved table is empty and the tile shows that, not the server's list.
        backend.savedResult = { emptyList() }
        reloads.emit(Unit); runCurrent()
        assertEquals(1, backend.calls.count { it == "people" })
        assertEquals(0, r.ui.rosterSize)
    }

    /** Leaving the tile is not a return to Enter Your Name: nothing is read on the way out. */
    @Test fun leavingTheKioskTileDoesNotReadThePeopleAgain() = runTest {
        val backend = FakeTcBackend().apply { statusResult = { on(it) } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseOut(); runCurrent()
        r.vm.confirmClockOut(); runCurrent()
        assertEquals(TcStep.DONE, r.step)
        advanceTimeBy(DONE_MS + 1); runCurrent()
        assertEquals(1, r.exits.size)
        assertEquals(1, backend.calls.count { it == "people" })
        // The idle timeout leaves the same way.
        val idleBackend = FakeTcBackend()
        val idle = rig(backend = idleBackend)
        toAction(idle)
        advanceTimeBy(IDLE_MS + 1); runCurrent()
        assertEquals(1, idle.exits.size)
        assertEquals(1, idleBackend.calls.count { it == "people" })
    }

    /** Two overlapping reads (a station's first read still waiting when its key arrives): the first
     *  is cancelled, and the second's list is the one in use. */
    @Test fun aNewReadCancelsTheOneBeforeIt() = runTest {
        val reloads = MutableSharedFlow<Unit>()
        val first = CompletableDeferred<List<KioskPersonRow>>()
        var cancelled = false
        val backend = FakeTcBackend().apply {
            peopleResult = { try { first.await() } catch (e: CancellationException) { cancelled = true; throw e } }
        }
        val r = rig(mode = TcMode.STATION, backend = backend, reloads = reloads)
        backend.peopleResult = { listOf(ANN, BEN) }
        reloads.emit(Unit)
        runCurrent()
        assertTrue("the held read was not cancelled", cancelled)
        assertEquals(2, r.ui.rosterSize)
        first.complete(listOf(JIMMY)); runCurrent()
        assertEquals(2, r.ui.rosterSize)
    }

    // ---- the phone's saved list, then the server's ----

    @Test fun theSavedListIsSearchableWhileTheServerReadWaits() = runTest {
        val server = CompletableDeferred<List<KioskPersonRow>>()
        val r = rig(backend = FakeTcBackend().apply { savedResult = { listOf(ANN) }; peopleResult = { server.await() } })
        assertEquals(1, r.ui.rosterSize)
        r.vm.onType("Ann"); runCurrent()
        assertEquals(listOf("p-ann"), r.ui.results.map { it.id })
        server.complete(listOf(ANN, BEN)); runCurrent()
        assertEquals(2, r.ui.rosterSize)
        r.vm.onType("Ben"); runCurrent()
        assertEquals(listOf("p-ben"), r.ui.results.map { it.id })
    }

    @Test fun aFailedServerReadAfterTheSavedListShowsNoError() = runTest {
        val r = rig(backend = FakeTcBackend().apply { savedResult = { listOf(ANN) }; peopleResult = { throw ApiError(0, "network") } })
        assertFalse(r.ui.peopleFailed)
        assertEquals(1, r.ui.rosterSize)
        assertNull(r.ui.shownMessage)
        // A read that times out leaves the saved list too.
        val slow = rig(backend = FakeTcBackend().apply { savedResult = { listOf(ANN) }; peopleResult = { awaitCancellation() } })
        advanceTimeBy(READ_TIMEOUT_MS + 1); runCurrent()
        assertFalse(slow.ui.peopleFailed)
        assertEquals(1, slow.ui.rosterSize)
        slow.vm.onType("Ann"); runCurrent()
        assertEquals(listOf("p-ann"), slow.ui.results.map { it.id })
    }

    /** An empty saved list (a fresh setup, Clear local data) isn't shown while the server read
     *  waits: no "No people" notice flashes up before the server answers. */
    @Test fun anEmptySavedListIsNotShownWhileTheServerReadWaits() = runTest {
        val server = CompletableDeferred<List<KioskPersonRow>>()
        val r = rig(backend = FakeTcBackend().apply { savedResult = { emptyList() }; peopleResult = { server.await() } })
        assertNull(r.ui.rosterSize)
        assertNull(r.ui.shownMessage)
        server.complete(listOf(ANN)); runCurrent()
        assertEquals(1, r.ui.rosterSize)
        assertNull(r.ui.shownMessage)
    }

    /** A first read that times out on a kiosk whose saved list is empty shows that list, "No
     *  people", as a read that fails at once does: not "Can't load the people list". */
    @Test fun aFirstReadThatTimesOutShowsAnEmptySavedListAsNoPeople() = runTest {
        val r = rig(backend = FakeTcBackend().apply { savedResult = { emptyList() }; peopleResult = { awaitCancellation() } })
        assertNull(r.ui.rosterSize)
        advanceTimeBy(READ_TIMEOUT_MS + 1); runCurrent()
        assertEquals(0, r.ui.rosterSize)
        assertFalse(r.ui.peopleFailed)
        assertEquals("No people on this kiosk. Sync from Kiosk Setup.", r.ui.shownMessage)
    }

    /** A worker added on the server while the tile is open (its start is Enter Your Name): their
     *  card is found once the flow is back at the start. */
    @Test fun aCardForSomeoneOnlyTheServerHasIsFoundAfterReturningToEnterYourName() = runTest {
        val backend = FakeTcBackend().apply { savedResult = { listOf(ANN) }; peopleResult = { listOf(ANN) } }
        val r = rig(backend = backend)
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(notFound, r.ui.message)                  // not on the server yet
        backend.peopleResult = { listOf(ANN, BEN) }           // added in the portal
        r.vm.onCard("B-ANN"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        r.vm.confirmNo(); runCurrent()                        // back at the start: the people are read again
        assertEquals(TcStep.NAME, r.step)
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p-ben", r.ui.flow.status?.person?.id)
    }

    /** A tile resting on Enter Your Name: a card nobody has is not found, and the people are read
     *  again, so a worker added in the portal since the last read is found on the next tap. A name
     *  that finds nobody reads them too: "No one matches that name." stays while the read brings
     *  nobody for the box's text, and gives way to the list once one does. */
    @Test fun aMissOnTheTileReadsThePeopleSoTheNextTapFindsAWorkerAddedSince() = runTest {
        val backend = FakeTcBackend().apply { savedResult = { listOf(ANN) }; peopleResult = { listOf(ANN) } }
        val r = rig(backend = backend)
        assertEquals(1, backend.calls.count { it == "people" })
        backend.peopleResult = { listOf(ANN, BEN) }           // added in the portal
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(notFound, r.ui.message)                  // this tap still misses, read landed or not
        assertEquals(TcStep.NAME, r.step)
        assertEquals(2, backend.calls.count { it == "people" })
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p-ben", r.ui.flow.status?.person?.id)

        val names = FakeTcBackend()
        val n = rig(backend = names)
        n.vm.onType("Ben"); n.vm.onSearch(); runCurrent()
        assertEquals(2, names.calls.count { it == "people" })
        assertEquals("No one matches that name.", n.ui.shownMessage)   // the read brought nobody
        assertTrue(n.ui.results.isEmpty())
        names.peopleResult = { listOf(JIMMY, TINA, BEN) }     // added in the portal
        n.vm.onSearch(); runCurrent()
        assertEquals(3, names.calls.count { it == "people" })
        assertEquals(listOf("p-ben"), n.ui.results.map { it.id })
        assertNull(n.ui.shownMessage)
        assertEquals(TcStep.NAME, n.step)
    }

    /** A station resting on Welcome: the same for a card, and for a name that finds nobody on
     *  Enter Your Name (not the station's start, so no return reads there). The name's "No one
     *  matches that name." gives way to the list once the read brings someone for the box's text. */
    @Test fun aMissOnAStationReadsThePeopleSoTheNextTryFindsAWorkerAddedSince() = runTest {
        val backend = FakeTcBackend()
        val r = rig(mode = TcMode.STATION, backend = backend)
        backend.peopleResult = { listOf(JIMMY, TINA, BEN) }
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(notFound, r.ui.message)                  // the read has landed; a card's miss stays
        assertEquals(TcStep.WELCOME, r.step)
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p-ben", r.ui.flow.status?.person?.id)

        val names = FakeTcBackend()
        val s = rig(mode = TcMode.STATION, backend = names)
        s.vm.enterName(); runCurrent()
        val server = CompletableDeferred<List<KioskPersonRow>>()
        names.peopleResult = { server.await() }
        s.vm.onType("Ben"); s.vm.onSearch(); runCurrent()
        assertEquals("No one matches that name.", s.ui.shownMessage)   // the miss shows at once
        assertEquals(TcStep.NAME, s.step)
        assertEquals(2, names.calls.count { it == "people" })
        server.complete(listOf(JIMMY, TINA, BEN)); runCurrent()
        assertEquals(listOf("p-ben"), s.ui.results.map { it.id })     // the box's text now lists them
        assertNull(s.ui.shownMessage)                                 // and the list stands alone
        assertEquals("Ben", s.ui.query)
    }

    /** A miss while a read is on its way doesn't start another one. */
    @Test fun aMissWhileAReadIsOnItsWayLeavesThatRead() = runTest {
        val server = CompletableDeferred<List<KioskPersonRow>>()
        var cancelled = false
        val backend = FakeTcBackend().apply {
            savedResult = { listOf(ANN) }
            peopleResult = { try { server.await() } catch (e: CancellationException) { cancelled = true; throw e } }
        }
        val r = rig(backend = backend)
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(notFound, r.ui.message)
        assertEquals(1, backend.calls.count { it == "people" })
        assertFalse(cancelled)
        server.complete(listOf(ANN, BEN)); runCurrent()
        r.vm.onCard("B-BEN"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
    }

    // ---- NFC card taps ----

    @Test fun aCardWithAKnownBadgeFindsThePerson() = runTest {
        val r = rig()
        r.vm.onCard("B-UID-1"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p1", r.ui.flow.status?.person?.id)
    }

    @Test fun aCardOnTheStationWelcomeFindsThePerson() = runTest {
        val r = rig(mode = TcMode.STATION)
        assertEquals(TcStep.WELCOME, r.step)
        r.vm.onCard("B-UID-1"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p1", r.ui.flow.status?.person?.id)
    }

    @Test fun aCardNobodyOwnsIsNotFound() = runTest {
        val r = rig()
        r.vm.onCard("nobody"); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        assertEquals(notFound, r.ui.message)
        assertTrue(r.backend.calls.none { it.startsWith("status:") })    // no status read for a card nobody owns
    }

    @Test fun aCardWithNoBadgeIsNotFound() = runTest {
        val r = rig()
        r.vm.onCard(null); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        assertEquals(notFound, r.ui.message)
        assertEquals(hslToArgb(DEFAULT_APPEARANCE.notFoundScan), r.flash.state.value?.argb)
    }

    @Test fun aCardOffTheTypingStepsIsIgnored() = runTest {
        val r = rig()
        r.vm.onCard("B-UID-1"); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        val reads = r.backend.calls.count { it.startsWith("status:") }
        r.vm.onCard("B-UID-1"); runCurrent()
        r.vm.onCard(null); runCurrent()                       // a blank card there says nothing either
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals(reads, r.backend.calls.count { it.startsWith("status:") })
        assertNull(r.ui.message)
    }

    @Test fun aSecondTapWhileLookingIsIgnored() = runTest {
        val gate = CompletableDeferred<KioskTimeclockStatus>()
        val backend = FakeTcBackend().apply { statusResult = { gate.await() } }
        val r = rig(backend = backend)
        r.vm.onCard("B-UID-1"); runCurrent()
        assertTrue(r.ui.looking)
        r.vm.onCard("B-UID-1"); runCurrent()
        r.vm.onCard(null); runCurrent()
        assertEquals(1, backend.calls.count { it.startsWith("status:") })
        assertNull(r.ui.message)
        gate.complete(off("p1")); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
    }

    // ---- station mode: Welcome ----

    @Test fun stationModeStartsOnWelcomeAndBackFromNameReturnsThere() = runTest {
        val r = rig(mode = TcMode.STATION)
        assertEquals(TcStep.WELCOME, r.step)
        r.vm.enterName(); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        r.vm.back(); runCurrent()
        assertEquals(TcStep.WELCOME, r.step)
        assertTrue(r.exits.isEmpty())
        // back at the start, the people are read again (new hires all day)
        assertEquals(2, r.backend.calls.count { it == "people" })
        assertNull(r.ui.shownMessage)                        // no "No people" notice on a station
    }

    /** A station stays up all day: each return to Welcome reads the people again, so new hires appear. */
    @Test fun aStationReadsThePeopleAgainWhenAPunchsDoneReturnsItToWelcome() = runTest {
        val backend = FakeTcBackend().apply { statusResult = { on(it) } }
        val r = rig(mode = TcMode.STATION, backend = backend)
        assertEquals(1, backend.calls.count { it == "people" })
        r.vm.onScan("B-UID-1"); runCurrent()
        r.vm.confirmYes(); runCurrent()
        assertEquals(TcStep.ACTION, r.step)
        r.vm.chooseOut(); runCurrent()
        r.vm.confirmClockOut(); runCurrent()
        assertEquals(TcStep.DONE, r.step)
        advanceTimeBy(DONE_MS + 1); runCurrent()
        assertEquals(TcStep.WELCOME, r.step)
        assertTrue(r.exits.isEmpty())
        assertEquals(2, backend.calls.count { it == "people" })
    }

    @Test fun aStationReadsThePeopleAgainWhenTheIdleTimeoutReturnsItToWelcome() = runTest {
        val backend = FakeTcBackend()
        val r = rig(mode = TcMode.STATION, backend = backend)
        r.vm.enterName(); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        advanceTimeBy(IDLE_MS + 1); runCurrent()
        assertEquals(TcStep.WELCOME, r.step)
        assertTrue(r.exits.isEmpty())
        assertEquals(2, backend.calls.count { it == "people" })
    }

    @Test fun welcomeForgetsAnUnfinishedValueAfterAQuietSpellButSettlesAnExactOne() = runTest {
        val r = rig(mode = TcMode.STATION)
        r.vm.onType("zz"); runCurrent()
        advanceTimeBy(SCAN_QUIET_MS + 1); runCurrent()
        assertEquals("", r.ui.query)
        assertEquals(TcStep.WELCOME, r.step)
        r.vm.onType("1003"); runCurrent()                     // waits: also the start of 100348
        assertEquals(TcStep.WELCOME, r.step)
        advanceTimeBy(SCAN_QUIET_MS + 1); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertEquals("p2", r.ui.flow.status?.person?.id)
    }

    @Test fun enterOnWelcomeWithAnUnknownCodeIsNotFoundAndClears() = runTest {
        val r = rig(mode = TcMode.STATION)
        r.vm.onType("nope"); r.vm.onSearch(); runCurrent()
        assertEquals(notFound, r.ui.shownMessage)
        assertEquals("", r.ui.query)
    }

    // ---- timers ----

    @Test fun idleOffTheStartLeavesAfterTwentySecondsAndATouchRestartsIt() = runTest {
        val r = rig()
        advanceTimeBy(IDLE_MS * 2); runCurrent()
        assertTrue("no idle timer on the start step", r.exits.isEmpty())
        r.vm.onScan("B-UID-1"); runCurrent()
        advanceTimeBy(IDLE_MS - 1_000); runCurrent()
        r.vm.onActivity()
        advanceTimeBy(IDLE_MS - 1_000); runCurrent()
        assertEquals(TcStep.CONFIRM, r.step)
        assertTrue(r.exits.isEmpty())
        advanceTimeBy(1_001); runCurrent()
        assertEquals(1, r.exits.size)
        assertEquals(TcStep.NAME, r.step)
        assertNull(r.ui.flow.status)
    }

    /** The system keyboard sends no key events the screen could see: typing itself is activity. */
    @Test fun idleResetsOnTyping() = runTest {
        val r = rig(mode = TcMode.STATION)
        r.vm.enterName(); runCurrent()
        advanceTimeBy(IDLE_MS - 1_000); runCurrent()
        r.vm.onType("S")
        advanceTimeBy(IDLE_MS - 1_000); runCurrent()
        r.vm.onType("Sa")
        advanceTimeBy(IDLE_MS - 1_000); runCurrent()
        assertEquals(TcStep.NAME, r.step)
        advanceTimeBy(1_001); runCurrent()
        assertEquals(TcStep.WELCOME, r.step)
    }

    @Test fun idleOnAStationReturnsToWelcome() = runTest {
        val r = rig(mode = TcMode.STATION)
        r.vm.enterName(); runCurrent()
        advanceTimeBy(IDLE_MS + 1); runCurrent()
        assertEquals(TcStep.WELCOME, r.step)
        assertTrue(r.exits.isEmpty())
    }

    @Test fun allSetLeavesAfterEightSecondsAndIdleDoesNotRunThere() = runTest {
        val backend = FakeTcBackend().apply { statusResult = { on(it) } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseOut(); runCurrent()
        assertEquals(TcStep.CLOCK_OUT, r.step)
        r.vm.confirmClockOut(); runCurrent()
        assertEquals(TcStep.DONE, r.step)
        advanceTimeBy(DONE_MS - 1); runCurrent()
        assertEquals(TcStep.DONE, r.step)
        assertTrue(r.exits.isEmpty())
        advanceTimeBy(2); runCurrent()
        assertEquals(1, r.exits.size)
        assertEquals(TcStep.NAME, r.step)
        advanceTimeBy(IDLE_MS * 2); runCurrent()
        assertEquals(1, r.exits.size)
    }

    @Test fun printingMovesToVerifyAfterThreeSeconds() = runTest {
        val r = rig()
        toAction(r)
        r.vm.chooseIn(); runCurrent()
        assertEquals(TcStep.BADGE, r.step)
        r.vm.badgeNew(); runCurrent()
        assertEquals(TcStep.PRINTING, r.step)
        advanceTimeBy(PRINTING_MS - 1); runCurrent()
        assertEquals(TcStep.PRINTING, r.step)
        advanceTimeBy(2); runCurrent()
        assertEquals(TcStep.VERIFY, r.step)
        r.vm.verifyContinue(); runCurrent()
        assertEquals(TcStep.DONE, r.step)
        r.vm.done(); runCurrent()
        assertEquals(1, r.exits.size)
    }

    // ---- punches ----

    @Test fun aSecondTapWhilePunchingIsIgnored() = runTest {
        val gate = CompletableDeferred<KioskTimeclockStatus>()
        val backend = FakeTcBackend().apply { clockInResult = { gate.await() } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseIn(); r.vm.chooseIn(); r.vm.retry(); runCurrent()
        r.vm.chooseIn(); runCurrent()
        assertEquals(1, backend.calls.count { it.startsWith("clockIn") })
        assertTrue(r.ui.busy)
        r.vm.back(); runCurrent()
        assertEquals("Back waits for the punch", TcStep.ACTION, r.step)
        gate.complete(on("p1")); runCurrent()
        assertEquals(TcStep.BADGE, r.step)
        assertEquals(Punched.IN, r.ui.flow.punched)
        assertEquals(1, backend.calls.count { it.startsWith("clockIn") })
    }

    /** Leaving mid-punch (the gear, Back from the system) cancels the view model's scope: the
     *  punch still completes, as the blocking POST used to, and its answer is then ignored. */
    @Test fun aPunchSurvivesCancellingTheScope() = runTest {
        val gate = CompletableDeferred<KioskTimeclockStatus>()
        var finished = false
        val backend = FakeTcBackend().apply { clockInResult = { gate.await().also { finished = true } } }
        val vmScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.test.StandardTestDispatcher(testScheduler) + kotlinx.coroutines.Job())
        val flash = FlashController(backgroundScope)
        val vm = TimeclockFlowViewModel(TcMode.KIOSK, backend, flash, null, flowOf(DEFAULT_APPEARANCE), scopeOverride = vmScope)
        runCurrent()
        vm.onScan("B-UID-1"); runCurrent()
        vm.confirmYes(); vm.chooseIn(); runCurrent()
        assertEquals(1, backend.calls.count { it.startsWith("clockIn") })
        flash.clear()
        vmScope.coroutineContext[kotlinx.coroutines.Job]!!.cancel()
        gate.complete(on("p1")); runCurrent()
        assertTrue("the punch ran to the end", finished)
        assertNull("no feedback for a screen that is gone", flash.state.value)
    }

    @Test fun aPunchNeverTimesOut() = runTest {
        val gate = CompletableDeferred<KioskTimeclockStatus>()
        val backend = FakeTcBackend().apply { clockInResult = { gate.await() } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseIn(); runCurrent()
        repeat(3) { advanceTimeBy(READ_TIMEOUT_MS); r.vm.onActivity() }
        runCurrent()
        assertTrue(r.ui.busy)
        assertNull(r.ui.flow.error)
        gate.complete(on("p1")); runCurrent()
        assertEquals(TcStep.BADGE, r.step)
    }

    @Test fun a409ReturnsToActionWithTheNoticeAndRereadsTheStatus() = runTest {
        val backend = FakeTcBackend().apply {
            statusResult = { on(it) }
            clockOutResult = { throw ApiError(409, "not_clocked_in") }
        }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseOut(); runCurrent()
        backend.statusResult = { off(it) }                   // someone clocked them out elsewhere
        r.vm.confirmClockOut(); runCurrent()
        assertEquals(TcStep.ACTION, r.step)
        assertEquals(changed, r.ui.flow.notice)
        assertNull(r.ui.flow.error)
        assertEquals(listOf("status:p1", "clockOut:p1", "status:p1"), backend.calls.drop(1))
        assertEquals(false, r.ui.flow.status?.clocked_in)
        assertFalse(r.ui.busy)
        assertEquals(hslToArgb(DEFAULT_APPEARANCE.notFoundScan), r.flash.state.value?.argb)
    }

    @Test fun aNetworkFailureKeepsThePersonAndTryAgainRereadsTheStatusFirst() = runTest {
        val backend = FakeTcBackend().apply { clockInResult = { throw ApiError(0, "network") } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseIn(); runCurrent()
        assertEquals(TcStep.ACTION, r.step)
        assertEquals(unreachable, r.ui.flow.error)
        assertFalse(r.ui.busy)
        backend.clockInResult = { on(it) }
        r.vm.retry(); runCurrent()
        assertEquals(listOf("status:p1", "clockIn:p1", "status:p1", "clockIn:p1"), backend.calls.drop(1))
        assertEquals(TcStep.BADGE, r.step)
        assertNull(r.ui.flow.error)
    }

    @Test fun tryAgainAfterAPunchThatLandedAnywayDoesNotPunchTwice() = runTest {
        val backend = FakeTcBackend().apply { clockInResult = { throw ApiError(0, "network") } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseIn(); runCurrent()
        backend.statusResult = { on(it) }                    // the dropped POST was recorded
        r.vm.retry(); runCurrent()
        assertEquals(1, backend.calls.count { it.startsWith("clockIn") })
        assertEquals(TcStep.BADGE, r.step)
        assertEquals(Punched.IN, r.ui.flow.punched)
    }

    @Test fun tryAgainWhileStillOfflineShowsTheErrorAgainWithoutPunching() = runTest {
        val backend = FakeTcBackend().apply {
            statusResult = { on(it) }
            clockOutResult = { throw ApiError(0, "network") }
        }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseOut(); r.vm.confirmClockOut(); runCurrent()
        assertEquals(TcStep.CLOCK_OUT, r.step)
        backend.statusResult = { throw ApiError(0, "network") }
        r.vm.retry(); runCurrent()
        assertEquals(1, backend.calls.count { it.startsWith("clockOut") })
        assertEquals(unreachable, r.ui.flow.error)
        assertEquals(TcStep.CLOCK_OUT, r.step)
        assertFalse(r.ui.busy)
    }

    @Test fun aClockOutPunchesTheClockOutRouteAndEndsOnAllSetWithTheFirstName() = runTest {
        val backend = FakeTcBackend().apply { statusResult = { on(it) } }
        val r = rig(backend = backend)
        toAction(r)
        r.vm.chooseIn(); runCurrent()
        assertEquals("Clock In is dimmed for someone already in", 0, backend.calls.count { it.startsWith("clockIn") })
        r.vm.chooseOut(); r.vm.confirmClockOut(); runCurrent()
        assertEquals(TcStep.DONE, r.step)
        assertEquals("Jimmy", firstNameOf(r.ui.flow.status?.person))
        assertEquals(1, backend.calls.count { it == "clockOut:p1" })
    }
}
