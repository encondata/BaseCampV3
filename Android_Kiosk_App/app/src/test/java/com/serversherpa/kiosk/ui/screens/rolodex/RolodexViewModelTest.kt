package com.serversherpa.kiosk.ui.screens.rolodex

import android.graphics.Bitmap
import androidx.test.core.app.ApplicationProvider
import com.serversherpa.kiosk.NativeFontsSettled
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskPeopleSync
import com.serversherpa.kiosk.core.model.KioskPersonRow
import com.serversherpa.kiosk.core.model.RolodexCompany
import com.serversherpa.kiosk.core.model.RolodexDetail
import com.serversherpa.kiosk.core.model.RolodexJob
import com.serversherpa.kiosk.core.model.RolodexLevel
import com.serversherpa.kiosk.core.model.RolodexList
import com.serversherpa.kiosk.core.model.RolodexOptions
import com.serversherpa.kiosk.core.model.RolodexPartner
import com.serversherpa.kiosk.core.model.RolodexPhotoOut
import com.serversherpa.kiosk.core.model.RolodexRow
import com.serversherpa.kiosk.core.model.RolodexStatus
import com.serversherpa.kiosk.core.people.FILTER_ALL
import com.serversherpa.kiosk.core.people.FILTER_NO_PHOTO
import com.serversherpa.kiosk.core.people.RolodexEdit
import com.serversherpa.kiosk.core.people.buildPatch
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.db.KioskDatabase
import com.serversherpa.kiosk.data.db.MetaEntity
import com.serversherpa.kiosk.data.db.PersonEntity
import com.serversherpa.kiosk.data.db.ROLODEX_META_KEY
import com.serversherpa.kiosk.data.rolodex.RolodexCacheStore
import com.serversherpa.kiosk.testContainer
import java.time.Instant
import java.time.ZoneId
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

private val T1: Instant = Instant.parse("2026-10-22T20:42:00Z")
private val T2: Instant = Instant.parse("2026-10-22T21:10:00Z")

internal fun rolodexRow(
    id: String, first: String, last: String, job: String? = null, company: String? = null,
    status: String = "active", hasPhoto: Boolean = true, preferred: String? = null,
) = RolodexRow(
    person_id = id, first_name = first, last_name = last, preferred_name = preferred,
    display_name = "${preferred ?: first} $last", job_title = job,
    company = company?.let { RolodexCompany("c-$it", it) },
    status = status, status_label = status.replaceFirstChar { it.uppercase() },
    status_color = when (status) { "active" -> "#3DDC84"; "standby" -> "#FFB84D"; else -> "#FF5D6C" },
    has_photo = hasPhoto,
)

/** The worker page's answer for [row]: the row plus contact details and edit rights. */
internal fun rolodexDetail(
    row: RolodexRow, email: String? = "${row.first_name.lowercase()}@example.com", phone: String? = "(312) 555-0142",
    canEdit: Boolean = true, canChangeStatus: Boolean = true, statusNote: String? = null, jobs: List<RolodexJob> = emptyList(),
    jobsTotal: Int = jobs.size,
) = RolodexDetail(
    person_id = row.person_id, first_name = row.first_name, last_name = row.last_name, preferred_name = row.preferred_name,
    display_name = row.display_name, job_title = row.job_title, company = row.company, trade = row.trade, level = row.level,
    status = row.status, status_label = row.status_label, status_color = row.status_color, has_photo = row.has_photo,
    photo_url = row.photo_url, photo_version = row.photo_version, rfid_enrolled = row.rfid_enrolled, has_account = row.has_account, email = email, phone = phone, external_id = "SC-1042",
    status_note = statusNote, can_edit = canEdit, can_change_status = canChangeStatus,
    edit_block_reason = if (canEdit) null else "rank_too_low",
    status_block_reason = if (canChangeStatus) null else "self",
    jobs = jobs,
    jobs_total = jobsTotal,
)

internal val ROLODEX_OPTIONS = RolodexOptions(
    levels = listOf(RolodexLevel("L1", "Helper"), RolodexLevel("L3", "Lead")),
    statuses = listOf(RolodexStatus("active", "Active"), RolodexStatus("standby", "Standby"), RolodexStatus("blacklist", "Blacklist")),
    partners = listOf(RolodexPartner("c-Summit Crew", "Summit Crew"), RolodexPartner("c-Peak", "Peak Logistics")),
)

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class RolodexViewModelTest {
    // A few photo tests use native graphics (real bitmaps and JPEGs).
    @get:Rule val fonts = NativeFontsSettled()

    private val abbott = rolodexRow("p-abbott", "Ann", "Abbott", job = "Rigger", company = "Summit Crew", status = "standby")
    private val nunez = rolodexRow("p-nunez", "José", "Núñez", job = "Mover", hasPhoto = false)
    private val obrien = rolodexRow("p-obrien", "Sean", "O'Brien", status = "blacklist")

    /**
     * Room's suspend DAOs and the index build run on real threads: sleep, then drive the test
     * dispatcher. A few rounds always; then more, up to 10 s, until [done] holds (a loaded machine
     * can take far longer than the rounds for a cold Room or thread pool).
     */
    private fun TestScope.settle(done: () -> Boolean = { true }) {
        repeat(6) { Thread.sleep(50); runCurrent() }
        val deadline = System.nanoTime() + 10_000_000_000L
        while (!done() && System.nanoTime() < deadline) { Thread.sleep(50); runCurrent() }
    }

    private fun newDb() = KioskDatabase.inMemory(ApplicationProvider.getApplicationContext())

    private fun cached(db: KioskDatabase): String? = runBlocking { db.meta().get(ROLODEX_META_KEY)?.value }

    private fun onlineApi(api: FakeKioskApi = FakeKioskApi()) = api.apply {
        rolodexWorkersResult = { RolodexList("2026-10-22T20:42:00Z", listOf(obrien, abbott, nunez)) }
        rolodexOptionsResult = { ROLODEX_OPTIONS }
        rolodexWorkerResult = { id -> rolodexDetail(listOf(obrien, abbott, nunez).first { it.person_id == id }) }
    }

    /** Whether an admin is signed in, as the cache store sees it (AppContainer reads the auth state). */
    private var admin = true

    private fun TestScope.build(api: FakeKioskApi, db: KioskDatabase = newDb(), now: Instant = T1, scope: CoroutineScope = backgroundScope): RolodexViewModel {
        val vm = RolodexViewModel(api, db, RolodexCacheStore(db) { admin }, scopeOverride = scope, clock = { now })
        settle { !vm.state.value.loading }
        // A list that loaded is cached just after it shows.
        val ui = vm.state.value
        if (!ui.offline && ui.listError == null) settle { cached(db) != null }
        return vm
    }

    /** Opens [id]'s worker page and starts editing it. */
    private fun TestScope.editing(vm: RolodexViewModel, id: String = "p-abbott"): RolodexEdit {
        vm.select(id); settle { !vm.state.value.detailLoading }
        vm.startEdit()
        return vm.state.value.editing!!
    }

    // ── loading and the offline copy ──

    @Test fun loadSortsTheListAndCachesItWithoutEmailOrPhone() = runTest {
        val db = newDb()
        val vm = build(onlineApi(), db)
        val ui = vm.state.value
        assertEquals(listOf("Abbott", "Núñez", "O'Brien"), ui.rows.map { it.last_name })
        assertEquals(listOf("A", "N", "O"), ui.sections.map { it.first })
        assertFalse(ui.offline)
        assertFalse(ui.loading)
        assertEquals(T1, ui.cachedAt)
        assertEquals(ROLODEX_OPTIONS, ui.options)
        assertEquals(3, ui.counts[FILTER_ALL])

        val cached = db.meta().get(ROLODEX_META_KEY)!!.value
        assertTrue(cached.contains("p-abbott"))
        assertFalse(cached.contains("email"))
        assertFalse(cached.contains("phone"))
    }

    @Test fun aLoadThatFailsOfflineShowsTheCachedListWithItsTime() = runTest {
        val db = newDb()
        build(onlineApi(), db, now = T1)
        val offline = onlineApi().apply { rolodexWorkersResult = { throw ApiError(0, "network") } }
        val vm = build(offline, db, now = T2)
        val ui = vm.state.value
        assertTrue(ui.offline)
        assertEquals(T1, ui.cachedAt)
        assertEquals(listOf("Abbott", "Núñez", "O'Brien"), ui.rows.map { it.last_name })
        assertNull(ui.listError)
        // Offline, the cached options still build the filter chips.
        assertEquals(listOf(FILTER_ALL, "active", "standby", "blacklist", FILTER_NO_PHOTO), ui.filters.map { it.first })
    }

    @Test fun aLoadThatFailsOfflineWithoutACacheSaysSo() = runTest {
        val vm = build(onlineApi().apply { rolodexWorkersResult = { throw ApiError(0, "network") } })
        val ui = vm.state.value
        assertTrue(ui.offline)
        assertNull(ui.cachedAt)
        assertTrue(ui.rows.isEmpty())
        assertEquals("No connection. Try again when you're back online.", ui.listError)
    }

    /** Ruling S15: a server failing (5xx) reads as offline, as on iOS: the cached list, read-only, with the banner. */
    @Test fun aLoadThatFailsWithAServerErrorShowsTheCachedListReadOnly() = runTest {
        val db = newDb()
        build(onlineApi(), db, now = T1)
        for (status in listOf(500, 502, 503)) {
            val vm = build(onlineApi().apply { rolodexWorkersResult = { throw ApiError(status, "http_error") } }, db, now = T2)
            val ui = vm.state.value
            assertTrue("$status", ui.offline)
            assertEquals("$status", T1, ui.cachedAt)
            assertEquals("$status", listOf("Abbott", "Núñez", "O'Brien"), ui.rows.map { it.last_name })
            assertNull("$status", ui.listError)
            assertFalse("$status", ui.canStartNewWorker)
            vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
            vm.startEdit()
            assertNull("$status", vm.state.value.editing)
        }
        // A refresh that meets an outage keeps the list on screen, read-only.
        val api = onlineApi()
        val vm = build(api, db, now = T1)
        api.rolodexWorkersResult = { throw ApiError(502, "http_error") }
        vm.refresh(); settle { !vm.state.value.loading }
        assertTrue(vm.state.value.offline)
        assertEquals(3, vm.state.value.rows.size)
        assertNull(vm.state.value.listError)
    }

    @Test fun aServerErrorWithoutACacheSaysThereIsNoConnection() = runTest {
        val vm = build(onlineApi().apply { rolodexWorkersResult = { throw ApiError(503, "http_error") } })
        val ui = vm.state.value
        assertTrue(ui.offline)
        assertTrue(ui.rows.isEmpty())
        assertEquals("No connection. Try again when you're back online.", ui.listError)
        assertFalse(ui.canStartNewWorker)
    }

    /** A 4xx other than 403 is not an outage: the list stays as it was, online, and says what went wrong. */
    @Test fun aClientErrorIsNotOffline() = runTest {
        val api = onlineApi()
        val vm = build(api)
        api.rolodexWorkersResult = { throw ApiError(422, "unknown_error") }
        vm.refresh(); settle { !vm.state.value.loading }
        assertFalse(vm.state.value.offline)
        assertEquals("Something went wrong. Try again.", vm.state.value.listError)
    }

    @Test fun aRefusedLoadDropsTheListAndTheCache() = runTest {
        val db = newDb()
        build(onlineApi(), db)
        val vm = build(onlineApi().apply { rolodexWorkersResult = { throw ApiError(403, "forbidden") } }, db)
        val ui = vm.state.value
        assertTrue(ui.rows.isEmpty())
        assertFalse(ui.offline)
        assertEquals("Your account can't use the Rolodex.", ui.listError)
        assertNull(db.meta().get(ROLODEX_META_KEY))
    }

    @Test fun refreshReadsTheListAgainAndClearsOffline() = runTest {
        val api = onlineApi()
        val db = newDb()
        build(api, db, now = T1)
        api.rolodexWorkersResult = { throw ApiError(0, "network") }
        val vm = build(api, db, now = T2)
        assertTrue(vm.state.value.offline)
        api.rolodexWorkersResult = { RolodexList("now", listOf(abbott)) }
        vm.refresh(); settle { !vm.state.value.loading }
        assertFalse(vm.state.value.offline)
        assertEquals(T2, vm.state.value.cachedAt)
        assertEquals(listOf("p-abbott"), vm.state.value.rows.map { it.person_id })
    }

    // ── search and filters ──

    @Test fun searchFiltersAndCountsFollowTheFoldRules() = runTest {
        val vm = build(onlineApi())
        vm.setQuery("obr")
        assertEquals(listOf("p-obrien"), vm.state.value.sections.flatMap { it.second }.map { it.person_id })
        assertEquals(1, vm.state.value.counts[FILTER_ALL])
        vm.setQuery("nunez")
        assertEquals(listOf("p-nunez"), vm.state.value.sections.flatMap { it.second }.map { it.person_id })
        vm.setQuery("rig sum")
        assertEquals(listOf("p-abbott"), vm.state.value.sections.flatMap { it.second }.map { it.person_id })

        vm.setQuery("")
        vm.setFilter("blacklist")
        assertEquals(listOf("p-obrien"), vm.state.value.sections.flatMap { it.second }.map { it.person_id })
        assertEquals(mapOf(FILTER_ALL to 3, "active" to 1, "standby" to 1, "blacklist" to 1, FILTER_NO_PHOTO to 1), vm.state.value.counts)
        vm.setFilter(FILTER_NO_PHOTO)
        assertEquals(listOf("p-nunez"), vm.state.value.sections.flatMap { it.second }.map { it.person_id })
    }

    // ── the worker page ──

    @Test fun selectLoadsTheWorkerPage() = runTest {
        val api = onlineApi()
        val vm = build(api)
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        assertEquals("p-abbott", vm.state.value.selectedId)
        assertEquals("ann@example.com", vm.state.value.detail?.email)
        assertTrue("rolodexWorker:p-abbott" in api.calls)
        vm.select(null)
        assertNull(vm.state.value.selectedId)
        assertNull(vm.state.value.detail)
    }

    @Test fun startEditDoesNothingWhenThePersonCantBeEdited() = runTest {
        val api = onlineApi().apply { rolodexWorkerResult = { rolodexDetail(abbott, canEdit = false) } }
        val vm = build(api)
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        assertNotNull(vm.state.value.detail)                    // the page is there; only Edit is refused
        vm.startEdit()
        assertNull(vm.state.value.editing)
    }

    @Test fun startEditDoesNothingOffline() = runTest {
        val db = newDb()
        build(onlineApi(), db)
        val vm = build(onlineApi().apply { rolodexWorkersResult = { throw ApiError(0, "network") } }, db)
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        assertNotNull(vm.state.value.detail)                    // the page is there; only Edit is refused
        vm.startEdit()
        assertNull(vm.state.value.editing)
    }

    @Test fun theStatusStaysPutWhenItCantBeChanged() = runTest {
        val vm = build(onlineApi().apply { rolodexWorkerResult = { rolodexDetail(abbott, canChangeStatus = false) } })
        val edit = editing(vm)
        vm.updateEdit(edit.copy(status = "blacklist", statusNote = "No show", jobTitle = "Lead"))
        assertEquals("standby", vm.state.value.editing?.status)
        assertEquals("", vm.state.value.editing?.statusNote)
        assertEquals("Lead", vm.state.value.editing?.jobTitle)
    }

    @Test fun saveSendsOnlyTheChangedFieldsAndUpdatesTheListRosterAndCache() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(PersonEntity("p-abbott", "Ann Abbott", "Ann", "Abbott", null, rfidTag = "TAG-1", isWorker = true, hasAccount = false, badgeUid = "BADGE-1")))
        val api = onlineApi()
        val before = rolodexDetail(abbott)
        api.rolodexUpdateResult = { _, _ -> before.copy(job_title = "Lead rigger", phone = null) }
        val vm = build(api, db)
        val edit = editing(vm).copy(jobTitle = "Lead rigger", phone = "")
        vm.updateEdit(edit)
        vm.save(); settle { !vm.state.value.saving }
        settle { cached(db)?.contains("Lead rigger") == true }

        assertEquals(listOf("p-abbott" to buildPatch(before, edit)), api.rolodexUpdates)
        assertEquals(buildJsonObject { put("job_title", JsonPrimitive("Lead rigger")); put("phone", JsonNull) }, api.rolodexUpdates.single().second)
        val ui = vm.state.value
        assertNull(ui.editing)
        assertFalse(ui.saving)
        assertNull(ui.error)
        assertEquals("Lead rigger", ui.detail?.job_title)
        assertEquals("Lead rigger", ui.rows.first { it.person_id == "p-abbott" }.job_title)
        // The Time Clock's roster has the new title and keeps the tag and badge the detail doesn't carry.
        val person = db.people().get("p-abbott")!!
        assertEquals("Lead rigger", person.jobTitle)
        assertEquals("TAG-1", person.rfidTag)
        assertEquals("BADGE-1", person.badgeUid)
        assertEquals("SC-1042", person.externalId)
        // The offline copy follows the edit, still without contact details.
        val cached = db.meta().get(ROLODEX_META_KEY)!!.value
        assertTrue(cached.contains("Lead rigger"))
        assertFalse(cached.contains("ann@example.com"))
        assertFalse(cached.contains("email"))
    }

    @Test fun aSaveOfAPersonNotInTheRosterAddsThemAsAWorker() = runTest {
        val db = newDb()
        val api = onlineApi().apply { rolodexUpdateResult = { _, _ -> rolodexDetail(nunez).copy(job_title = "Driver") } }
        val vm = build(api, db)
        vm.updateEdit(editing(vm, "p-nunez").copy(jobTitle = "Driver"))
        vm.save(); settle { !vm.state.value.saving }
        val person = db.people().get("p-nunez")!!
        assertTrue(person.isWorker)
        assertEquals("Driver", person.jobTitle)
        assertNull(person.rfidTag)
    }

    /** Review Focus 3: a double tap on Save changes sends one request. */
    @Test fun aSecondSaveWhileSavingSendsOneRequest() = runTest {
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi()
        api.rolodexUpdateResult = { _, _ -> gate.await(); rolodexDetail(abbott).copy(job_title = "Lead") }
        val vm = build(api)
        vm.updateEdit(editing(vm).copy(jobTitle = "Lead"))
        vm.save()
        vm.save(); settle()
        vm.save(); settle()
        assertEquals(1, api.rolodexUpdates.size)
        assertTrue(vm.state.value.saving)
        gate.complete(Unit); settle { !vm.state.value.saving }
        assertFalse(vm.state.value.saving)
        assertNull(vm.state.value.editing)
        vm.save(); settle()                                    // nothing left to save
        assertEquals(1, api.rolodexUpdates.size)
    }

    /** Review Focus 4: a failed save keeps everything typed and shows the spec's words. */
    @Test fun aFailedSaveKeepsWhatWasTypedAndShowsTheSpecCopy() = runTest {
        val cases = listOf(
            ApiError(0, "network") to "No connection. Try again when you're back online.",
            ApiError(423, "read_only_mode") to "The system is in read-only mode, so changes can't be saved right now.",
            ApiError(409, "email_in_use") to "Another person already uses that email.",
            ApiError(403, "rank_too_low") to "This person has a portal login ranked above yours.",
            ApiError(403, "cannot_target_self") to "You can't change your own status.",
        )
        for ((failure, copy) in cases) {
            val api = onlineApi().apply { rolodexUpdateResult = { _, _ -> throw failure } }
            val vm = build(api)
            val typed = editing(vm).copy(firstName = "Annie", email = "annie@example.com", jobTitle = "Lead rigger", trade = "Rigging")
            vm.updateEdit(typed)
            vm.save(); settle { !vm.state.value.saving }
            val ui = vm.state.value
            assertEquals(failure.code, typed, ui.editing)
            assertEquals(failure.code, copy, ui.error)
            assertFalse(failure.code, ui.saving)
            assertEquals(failure.code, "Ann", ui.detail?.first_name)
            vm.save(); settle { !vm.state.value.saving }        // Try again sends again
            assertEquals(failure.code, 2, api.rolodexUpdates.size)
        }
    }

    @Test fun aBlacklistWithoutANoteIsStoppedBeforeSending() = runTest {
        val api = onlineApi()
        val vm = build(api)
        val typed = editing(vm).copy(status = "blacklist", statusNote = " ")
        vm.updateEdit(typed)
        vm.save(); settle()
        assertTrue(api.rolodexUpdates.isEmpty())
        assertEquals("Add a note to blacklist someone.", vm.state.value.error)
        assertEquals(typed, vm.state.value.editing)
    }

    /** A stray tap on another row can't throw away an open form: Save or Cancel first. */
    @Test fun anOpenFormHoldsTheSelection() = runTest {
        val vm = build(onlineApi())
        val typed = editing(vm).copy(jobTitle = "Lead")
        vm.updateEdit(typed)
        vm.select("p-nunez"); settle()
        assertEquals("p-abbott", vm.state.value.selectedId)
        assertEquals(typed, vm.state.value.editing)
        vm.cancelEdit()
        vm.select("p-nunez"); settle { !vm.state.value.detailLoading }
        assertEquals("p-nunez", vm.state.value.selectedId)
    }

    @Test fun aMalformedEmailIsStoppedBeforeSending() = runTest {
        val api = onlineApi()
        val vm = build(api)
        val typed = editing(vm).copy(email = "ana@example")
        vm.updateEdit(typed)
        vm.save(); settle()
        assertTrue(api.rolodexUpdates.isEmpty())
        assertEquals("Enter a valid email address.", vm.state.value.error)
        assertEquals(typed, vm.state.value.editing)
    }

    @Test fun aSaveWithNothingChangedClosesTheFormWithoutARequest() = runTest {
        val api = onlineApi()
        val vm = build(api)
        editing(vm)
        vm.save(); settle()
        assertTrue(api.rolodexUpdates.isEmpty())
        assertNull(vm.state.value.editing)
    }

    /** Leaving the screen mid-save can't half-cancel the write: the PATCH and the roster upsert finish. */
    @Test fun aSaveRunsToTheEndAfterTheScreenGoes() = runTest {
        val db = newDb()
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi()
        api.rolodexUpdateResult = { _, _ -> gate.await(); rolodexDetail(abbott).copy(job_title = "Lead") }
        val screen = CoroutineScope(backgroundScope.coroutineContext + Job(backgroundScope.coroutineContext[Job]))
        val vm = build(api, db, scope = screen)
        vm.updateEdit(editing(vm).copy(jobTitle = "Lead"))
        vm.save(); settle()
        screen.cancel()
        gate.complete(Unit)
        settle { runBlocking { db.people().get("p-abbott") } != null }
        assertEquals("Lead", db.people().get("p-abbott")?.jobTitle)
    }

    // ── the badge, for Write NFC card ──

    /** [id] in the people table (the Time Clock's roster) with [badge]. */
    private fun person(id: String, name: String, badge: String?) =
        PersonEntity(id, name, null, null, null, rfidTag = null, isWorker = true, hasAccount = false, badgeUid = badge)

    @Test fun selectReadsTheBadgeFromThePeopleTable() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-abbott", "Ann Abbott", "b-1")))
        val vm = build(onlineApi(), db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertEquals("b-1", vm.state.value.badgeUid)
        // Another worker, not on this phone yet: no badge, not the last one's.
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" && !vm.state.value.detailLoading }
        assertEquals("p-nunez", vm.state.value.selectedId)
        assertEquals("p-nunez", vm.state.value.badgeFor)
        assertNull(vm.state.value.badgeUid)
    }

    /** While the next worker's badge is still being read, the page has no badge: not the last worker's, and not yet "none". */
    @Test fun aBadgeStillBeingReadIsNotTheLastWorkersBadge() = runTest {
        val gate = QueryGate()
        val db = gate.database()
        db.people().insertAll(listOf(person("p-abbott", "Ann Abbott", "b-1"), person("p-nunez", "José Núñez", "b-2")))
        val vm = build(onlineApi(), db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertEquals("b-1", vm.state.value.badgeUid)
        val owners = mapOf("b-1" to "Ann Abbott", "b-2" to "José Núñez")
        assertEquals(owners, vm.state.value.badgeOwners)

        gate.hold()
        vm.select("p-nunez"); settle { !vm.state.value.detailLoading }
        assertEquals("p-nunez", vm.state.value.detail?.person_id)       // the page is open, its badge still on its way
        assertNull(vm.state.value.badgeUid)
        assertNull(vm.state.value.badgeFor)
        assertEquals(emptyMap<String, String>(), vm.state.value.badgeOwners)

        gate.release(); settle { vm.state.value.badgeFor == "p-nunez" }
        assertEquals("b-2", vm.state.value.badgeUid)
        assertEquals(owners, vm.state.value.badgeOwners)
    }

    /** Refused (no longer an admin): the page closes, and its badge goes with it. */
    @Test fun aRefusedRefreshForgetsTheBadge() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-abbott", "Ann Abbott", "b-1")))
        val api = onlineApi()
        val vm = build(api, db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("b-1", vm.state.value.badgeUid)
        assertEquals(mapOf("b-1" to "Ann Abbott"), vm.state.value.badgeOwners)
        api.rolodexWorkersResult = { throw ApiError(403, "forbidden") }
        vm.refresh(); settle { !vm.state.value.loading }
        settle()
        assertEquals("Your account can't use the Rolodex.", vm.state.value.listError)
        assertNull(vm.state.value.selectedId)
        assertNull(vm.state.value.badgeUid)
        assertNull(vm.state.value.badgeFor)
        assertEquals(emptyMap<String, String>(), vm.state.value.badgeOwners)
    }

    /**
     * Refused: the server's people list goes too (nothing the server refused stays, in memory or on
     * disk). Allowed again but with the people list out of reach, there is no list to fall back on.
     */
    @Test fun aRefusedRefreshDropsTheServerList() = runTest {
        val api = onlineApi().apply { people = { serverPeople } }
        val vm = build(api)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("a-1", vm.state.value.badgeUid)
        api.rolodexWorkersResult = { throw ApiError(403, "forbidden") }
        vm.refresh(); settle { vm.state.value.listError != null }
        settle()
        assertNull(vm.state.value.selectedId)

        api.rolodexWorkersResult = { RolodexList("2026-10-22T20:42:00Z", listOf(obrien, abbott, nunez)) }
        var tries = 0
        api.people = { tries++; throw ApiError(0, "network") }
        vm.refresh(); settle { !vm.state.value.loading && vm.state.value.rows.isNotEmpty() }
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && tries == 1 }
        assertNull(vm.state.value.badgeUid)
        assertEquals(emptyMap<String, String>(), vm.state.value.badgeOwners)
    }

    /**
     * + New puts the worker in the people table with no badge: it comes from the server's people list
     * at once. The page opened before has its badge and owners cleared while it is read.
     */
    @Test fun aNewWorkerGetsTheirBadgeFromTheServer() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-abbott", "Ann Abbott", "b-1")))
        val reed = rolodexRow("p-reed", "Marcus", "Reed")
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync { asked.complete(Unit); gate.await(); return super.syncPeople() }
        }).apply {
            rolodexCreateResult = { rolodexDetail(reed) }
            // Ann renamed on the portal since the last people sync: the server's name wins.
            people = { KioskPeopleSync("now", listOf(serverPerson("p-abbott", "Ann Abbott-Reyes", "b-1"), serverPerson("p-reed", "Marcus Reed", "r-1"))) }
        }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertEquals("b-1", vm.state.value.badgeUid)                // the page open before + New has a badge
        assertEquals(mapOf("b-1" to "Ann Abbott"), vm.state.value.badgeOwners)

        createNewWorker(vm, "Marcus", "Reed")
        settle { runBlocking { db.people().get("p-reed") } != null }
        settle { asked.isCompleted }                                // the new worker's page, its badge on its way
        assertEquals("p-reed", vm.state.value.selectedId)
        assertNull(vm.state.value.badgeUid)
        assertNull(vm.state.value.badgeFor)
        assertEquals(emptyMap<String, String>(), vm.state.value.badgeOwners)

        gate.complete(Unit); settle { vm.state.value.badgeFor == "p-reed" }
        assertEquals("p-reed", vm.state.value.selectedId)
        assertEquals("r-1", vm.state.value.badgeUid)
        assertEquals(mapOf("b-1" to "Ann Abbott-Reyes", "r-1" to "Marcus Reed"), vm.state.value.badgeOwners)
    }

    /** A people sync brought the badge while the page was open: the refresh action reads it again. */
    @Test fun refreshReadsTheBadgeAgain() = runTest {
        val db = newDb()
        val vm = build(onlineApi(), db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertNull(vm.state.value.badgeUid)
        db.people().insertAll(listOf(person("p-abbott", "Ann Abbott", "b-1")))
        vm.refresh(); settle { vm.state.value.badgeUid != null }
        assertEquals("p-abbott", vm.state.value.badgeFor)
        assertEquals("b-1", vm.state.value.badgeUid)
    }

    /** [id] in the server's people list (GET /kiosk/sync/people) with [badge]. */
    private fun serverPerson(id: String, name: String, badge: String?) = KioskPersonRow(id, name, badge_uid = badge)

    /** Ann Abbott and José Núñez in the server's people list, with badges a-1 and n-1. */
    private val serverPeople = KioskPeopleSync("now", listOf(serverPerson("p-abbott", "Ann Abbott", "a-1"), serverPerson("p-nunez", "José Núñez", "n-1")))

    /** The worker's badge in the people table: it and every owner come from there, and the server isn't asked. */
    @Test fun badgeFromThePeopleTableNeedsNoServer() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-abbott", "Ann Abbott", " B-1 "), person("p-carter", "Ben Carter", "C-9"), person("p-diaz", "Dana Diaz", null)))
        val api = onlineApi().apply { people = { serverPeople } }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("B-1", vm.state.value.badgeUid)
        assertEquals(mapOf("b-1" to "Ann Abbott", "c-9" to "Ben Carter"), vm.state.value.badgeOwners)
        settle()
        assertFalse("syncPeople" in api.calls)
    }

    /** A phone never set up has an empty people table: the badge and the owners come from the server's people list. */
    @Test fun badgeFromTheServerWithoutKioskSetup() = runTest {
        val api = onlineApi().apply { people = { serverPeople } }
        val vm = build(api)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals(mapOf("a-1" to "Ann Abbott", "n-1" to "José Núñez"), vm.state.value.badgeOwners)
    }

    /** One read per visit: a select while it is on its way shares it, and later selects reuse the list. */
    @Test fun theServerListIsReadOncePerVisit() = runTest {
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync { asked.complete(Unit); gate.await(); return super.syncPeople() }
        }).apply { people = { serverPeople } }
        val vm = build(api)
        vm.select("p-abbott"); settle { asked.isCompleted }
        vm.select("p-nunez"); settle { !vm.state.value.detailLoading }
        assertNull(vm.state.value.badgeFor)                             // the list is still on its way
        gate.complete(Unit); settle { vm.state.value.badgeFor == "p-nunez" }
        assertEquals("n-1", vm.state.value.badgeUid)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals(1, api.calls.count { it == "syncPeople" })
    }

    /** The refresh action drops the held list: the badge is read from the server again. */
    @Test fun refreshReadsTheServerListAgain() = runTest {
        val api = onlineApi().apply { people = { serverPeople } }
        val vm = build(api)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("a-1", vm.state.value.badgeUid)
        api.people = { KioskPeopleSync("now", listOf(serverPerson("p-abbott", "Ann Abbott", "a-2"))) }
        vm.refresh(); settle { vm.state.value.badgeUid == "a-2" && !vm.state.value.loading }
        assertEquals("a-2", vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
        assertEquals(2, api.calls.count { it == "syncPeople" })
    }

    /** A worker the held list doesn't have (made since it was read): the list is read again. */
    @Test fun aWorkerMissingFromTheHeldListReadsItAgain() = runTest {
        val api = onlineApi().apply { people = { KioskPeopleSync("now", listOf(serverPerson("p-abbott", "Ann Abbott", "a-1"))) } }
        val vm = build(api)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertEquals("a-1", vm.state.value.badgeUid)
        api.people = { serverPeople }
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" }
        assertEquals("n-1", vm.state.value.badgeUid)
        assertEquals(2, api.calls.count { it == "syncPeople" })
    }

    /**
     * Offline, with no badge in the people table and no server read that ever succeeded: no badge
     * (the reason line), a refresh still offline lands none either, and the next select reads again.
     */
    @Test fun offlineWithoutTheBadgeLandsNoBadge() = runTest {
        var tries = 0
        val api = onlineApi().apply { people = { tries++; throw ApiError(0, "network") } }
        val vm = build(api)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" }
        assertNull(vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
        vm.refresh(); settle { tries == 2 && !vm.state.value.loading }
        settle()
        assertNull(vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
        api.people = { serverPeople }                                   // back online
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" }
        assertEquals("n-1", vm.state.value.badgeUid)
    }

    /**
     * A refresh whose server read fails, or times out (a dead connection), keeps the last list a
     * read gave: the badge already shown, and its owners, stay.
     */
    @Test fun aRefreshThatCantReachTheServerKeepsTheBadge() = runTest {
        var tries = 0
        var hang = false
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync { tries++; if (hang) awaitCancellation(); return super.syncPeople() }
        }).apply { people = { serverPeople } }
        val vm = build(api)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("a-1", vm.state.value.badgeUid)
        val owners = mapOf("a-1" to "Ann Abbott", "n-1" to "José Núñez")
        assertEquals(owners, vm.state.value.badgeOwners)

        api.people = { throw ApiError(0, "network") }                   // no connection: the read fails at once
        vm.refresh(); settle { tries == 2 && !vm.state.value.loading }
        settle()
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
        assertEquals(owners, vm.state.value.badgeOwners)

        hang = true                                                     // a dead connection: the read times out
        vm.refresh(); settle { tries == 3 && !vm.state.value.loading }
        advanceTimeBy(ROLODEX_READ_TIMEOUT_MS + 1); settle()
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
        assertEquals(owners, vm.state.value.badgeOwners)
    }

    /** A server read stuck on a flaky network, then a refresh whose read lands: the stuck read failing later leaves the badge. */
    @Test fun aStuckBadgeReadThatFailsLaterLeavesTheBadge() = runTest {
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        var reads = 0
        var failed = 0
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync {
                if (++reads == 1) { asked.complete(Unit); gate.await() }
                return super.syncPeople()
            }
        }).apply { people = { serverPeople } }
        val vm = build(api)
        vm.select("p-abbott"); settle { asked.isCompleted && !vm.state.value.detailLoading }
        assertNull(vm.state.value.badgeFor)                             // read 1 is stuck
        vm.refresh(); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.loading }
        assertEquals("a-1", vm.state.value.badgeUid)                    // read 2 landed

        api.people = { failed++; throw ApiError(0, "network") }
        gate.complete(Unit); settle { failed == 1 }                     // read 1 fails
        settle()
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
    }

    /** The same, but the stuck read answers later with an older list: the newer badge stays. */
    @Test fun aStuckBadgeReadThatAnswersLaterLeavesTheNewerBadge() = runTest {
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        var reads = 0
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync {
                if (++reads == 1) { asked.complete(Unit); gate.await() }
                return super.syncPeople()
            }
        })
        val vm = build(api)
        vm.select("p-abbott"); settle { asked.isCompleted && !vm.state.value.detailLoading }
        api.people = { KioskPeopleSync("now", listOf(serverPerson("p-abbott", "Ann Abbott", "a-2"))) }
        vm.refresh(); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.loading }
        assertEquals("a-2", vm.state.value.badgeUid)                    // read 2 landed

        api.people = { serverPeople }                                   // read 1's list, from before
        gate.complete(Unit); settle { api.calls.count { it == "syncPeople" } == 2 }
        settle()
        assertEquals("a-2", vm.state.value.badgeUid)
        assertEquals(mapOf("a-2" to "Ann Abbott"), vm.state.value.badgeOwners)
    }

    /**
     * A server read stuck on a flaky network, then a worker whose badge is on the phone: nobody waits
     * on the stuck read any more. It fails; back online, reopening the first worker reads again.
     */
    @Test fun aFailedReadNobodyWaitsForIsReadAgain() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-nunez", "José Núñez", "b-2")))
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        var reads = 0
        var failed = 0
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync {
                if (++reads == 1) { asked.complete(Unit); gate.await() }
                return super.syncPeople()
            }
        })
        val vm = build(api, db)
        vm.select("p-abbott"); settle { asked.isCompleted && !vm.state.value.detailLoading }
        assertNull(vm.state.value.badgeFor)                             // read 1 is stuck
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" && !vm.state.value.detailLoading }
        assertEquals("b-2", vm.state.value.badgeUid)                    // from the phone: nobody waits on read 1 now

        api.people = { failed++; throw ApiError(0, "network") }
        gate.complete(Unit); settle { failed == 1 }                     // read 1 fails
        settle()

        api.people = { serverPeople }                                   // back online
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals(2, reads)                                          // read again, not read 1's failure
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
    }

    /**
     * A stuck server read that answers once nobody waits on it (the page moved to a worker on the
     * phone) still becomes the last good list: dropped unread by a refresh, it is what a later read
     * that fails, and a later refresh that fails, fall back to.
     */
    @Test fun aListNobodyWaitedForIsTheLastGoodList() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-nunez", "José Núñez", "b-2")))
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        var reads = 0
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync {
                if (++reads == 1) { asked.complete(Unit); gate.await() }
                return super.syncPeople()
            }
        }).apply { people = { serverPeople } }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { asked.isCompleted && !vm.state.value.detailLoading }
        assertNull(vm.state.value.badgeFor)                             // read 1 is stuck
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" && !vm.state.value.detailLoading }
        assertEquals("b-2", vm.state.value.badgeUid)                    // from the phone: nobody waits on read 1 now

        gate.complete(Unit); settle { api.calls.count { it == "syncPeople" } == 1 }  // read 1 answers, nobody waiting
        settle()
        vm.refresh(); settle { !vm.state.value.loading }                // drops read 1's list before anyone read it
        settle()
        assertEquals(1, reads)                                          // Núñez's badge is on the phone: no read

        api.people = { throw ApiError(0, "network") }                   // offline from here
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals(2, reads)
        assertEquals("a-1", vm.state.value.badgeUid)                    // read 1's list
        val owners = mapOf("b-2" to "José Núñez", "a-1" to "Ann Abbott", "n-1" to "José Núñez")
        assertEquals(owners, vm.state.value.badgeOwners)

        vm.refresh(); settle { reads == 3 && !vm.state.value.loading }
        settle()
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals("p-abbott", vm.state.value.badgeFor)
        assertEquals(owners, vm.state.value.badgeOwners)
    }

    /** The server's list is never copied into the people table (the move sync's): opening a worker the phone has no row for adds no row and leaves the table and the list cache as they were. (A row the phone has gets only its missing badge: [openingAWorkerOnThePhoneFillsOnlyWhatItLacks].) */
    @Test fun theServerListIsNeverCopiedIntoThePeopleTable() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(person("p-carter", "Ben Carter", "c-9")))
        val api = onlineApi().apply { people = { serverPeople } }
        val vm = build(api, db)
        val people = db.people().all()
        val cache = cached(db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("a-1", vm.state.value.badgeUid)
        assertEquals(mapOf("c-9" to "Ben Carter", "a-1" to "Ann Abbott", "n-1" to "José Núñez"), vm.state.value.badgeOwners)
        settle()
        assertEquals(people, db.people().all())
        assertEquals(cache, cached(db))
    }

    // ── a worker saved here keeps their badge on the phone (the Time Clock's roster) ──

    /** + New, through to a worker created without a photo. */
    private fun TestScope.createNewWorker(vm: RolodexViewModel, first: String, last: String) {
        vm.startNewWorker()
        vm.newWorker.update(RolodexEdit(firstName = first, lastName = last))
        vm.newWorker.next(); settle { vm.newWorker.state.value?.checking == false }
        vm.newWorker.continueWithoutPhoto()
        vm.newWorker.createWithoutPhoto(); settle { vm.newWorker.state.value == null }
    }

    /** + New writes the worker's row, then their badge and RFID tag come from the server's people list: their card works on the Time Clock at once. */
    @Test fun aNewWorkerGetsTheServersBadgeOnThePhone() = runTest {
        val db = newDb()
        val api = onlineApi().apply {
            rolodexCreateResult = { rolodexDetail(rolodexRow("p-new", "Marcus", "Reed")) }
            people = { KioskPeopleSync("now", listOf(KioskPersonRow("p-new", "Marcus Reed", rfid_tag = "R-NEW", badge_uid = "b-new"))) }
        }
        val vm = build(api, db)
        createNewWorker(vm, "Marcus", "Reed")
        settle { runBlocking { db.people().get("p-new") }?.badgeUid != null }
        val person = db.people().get("p-new")!!
        assertEquals("b-new", person.badgeUid)
        assertEquals("R-NEW", person.rfidTag)
        assertEquals("Marcus Reed", person.displayName)
        assertEquals("b-new", vm.state.value.badgeUid)
    }

    /** A worker the phone doesn't have yet, edited here: their row comes with the badge and tag from the server's list. */
    @Test fun anEditedWorkerNotOnThePhoneGetsTheServersBadge() = runTest {
        val db = newDb()
        val api = onlineApi().apply {
            people = { KioskPeopleSync("now", listOf(KioskPersonRow("p-abbott", "Ann Abbott", rfid_tag = "R-1", badge_uid = "a-1"))) }
            rolodexUpdateResult = { _, _ -> rolodexDetail(abbott).copy(job_title = "Lead") }
        }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        assertEquals("a-1", vm.state.value.badgeUid)
        vm.startEdit()
        vm.updateEdit(vm.state.value.editing!!.copy(jobTitle = "Lead"))
        vm.save(); settle { !vm.state.value.saving }
        val person = db.people().get("p-abbott")!!
        assertEquals("Lead", person.jobTitle)
        assertEquals("a-1", person.badgeUid)
        assertEquals("R-1", person.rfidTag)
        assertEquals(1, api.calls.count { it == "syncPeople" })          // the save reads nothing new
    }

    /** The phone's badge and tag win over the server's: an edit never replaces them. */
    @Test fun anEditNeverReplacesABadgeThePhoneHas() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(PersonEntity("p-abbott", "Ann Abbott", "Ann", "Abbott", null, rfidTag = "PHONE-T", isWorker = true, hasAccount = false, badgeUid = "phone-b")))
        val api = onlineApi().apply {
            people = { KioskPeopleSync("now", listOf(KioskPersonRow("p-abbott", "Ann Abbott", rfid_tag = "SERVER-T", badge_uid = "server-b"), serverPerson("p-nunez", "José Núñez", "n-1"))) }
            rolodexUpdateResult = { _, _ -> rolodexDetail(abbott).copy(job_title = "Lead") }
        }
        val vm = build(api, db)
        // Núñez isn't on the phone: opening him reads the server's list, which has Ann with other values.
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" && !vm.state.value.detailLoading }
        assertEquals("n-1", vm.state.value.badgeUid)
        vm.updateEdit(editing(vm).copy(jobTitle = "Lead"))
        vm.save(); settle { !vm.state.value.saving }
        val person = db.people().get("p-abbott")!!
        assertEquals("Lead", person.jobTitle)
        assertEquals("phone-b", person.badgeUid)
        assertEquals("PHONE-T", person.rfidTag)
    }

    /** Opening a worker on the phone without a badge fills only what the row lacks: a tag it has stays. */
    @Test fun openingAWorkerOnThePhoneFillsOnlyWhatItLacks() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(PersonEntity("p-abbott", "Ann Abbott", "Ann", "Abbott", null, rfidTag = "PHONE-T", isWorker = true, hasAccount = false, badgeUid = null)))
        val api = onlineApi().apply {
            people = { KioskPeopleSync("now", listOf(KioskPersonRow("p-abbott", "Ann Abbott", rfid_tag = "SERVER-T", badge_uid = "a-1"))) }
        }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        settle { runBlocking { db.people().get("p-abbott") }?.badgeUid != null }
        val person = db.people().get("p-abbott")!!
        assertEquals("a-1", person.badgeUid)
        assertEquals("PHONE-T", person.rfidTag)
        assertEquals(1, db.people().count())
    }

    /** + New, then the admin opens another worker before the server's list answers: the new worker still gets their badge when it does. */
    @Test fun aNewWorkerStillGetsTheirBadgeWhenTheAdminMovesOn() = runTest {
        val db = newDb()
        val asked = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi(object : FakeKioskApi() {
            override suspend fun syncPeople(): KioskPeopleSync {
                asked.complete(Unit); gate.await()
                return super.syncPeople()
            }
        }).apply {
            rolodexCreateResult = { rolodexDetail(rolodexRow("p-new", "Marcus", "Reed")) }
            people = { KioskPeopleSync("now", listOf(KioskPersonRow("p-new", "Marcus Reed", rfid_tag = "R-NEW", badge_uid = "b-new"))) }
        }
        val vm = build(api, db)
        createNewWorker(vm, "Marcus", "Reed")
        settle { asked.isCompleted }
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }   // the new worker's badge job is cancelled
        gate.complete(Unit)
        settle { runBlocking { db.people().get("p-new") }?.badgeUid != null }
        val person = db.people().get("p-new")!!
        assertEquals("b-new", person.badgeUid)
        assertEquals("R-NEW", person.rfidTag)
    }

    /** A save's roster write fills a blank (empty or spaces) badge and tag on the phone's row from the server's list, as if the row had none. */
    @Test fun aSaveFillsABlankBadgeAndTag() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(PersonEntity("p-abbott", "Ann Abbott", "Ann", "Abbott", null, rfidTag = " ", isWorker = true, hasAccount = false, badgeUid = "")))
        db.upsertWorker(rolodexDetail(abbott), KioskPersonRow("p-abbott", "Ann Abbott", rfid_tag = "SERVER-T", badge_uid = "server-b"))
        val person = db.people().get("p-abbott")!!
        assertEquals("server-b", person.badgeUid)
        assertEquals("SERVER-T", person.rfidTag)
    }

    /** Opening a worker whose phone row has a blank badge and tag reads the server's and fills both. */
    @Test fun openingAWorkerWithABlankBadgeFillsItFromTheServer() = runTest {
        val db = newDb()
        db.people().insertAll(listOf(PersonEntity("p-abbott", "Ann Abbott", "Ann", "Abbott", null, rfidTag = " ", isWorker = true, hasAccount = false, badgeUid = "")))
        val api = onlineApi().apply {
            people = { KioskPeopleSync("now", listOf(KioskPersonRow("p-abbott", "Ann Abbott", rfid_tag = "SERVER-T", badge_uid = "a-1"))) }
        }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { vm.state.value.badgeFor == "p-abbott" && !vm.state.value.detailLoading }
        settle { runBlocking { db.people().get("p-abbott") }?.badgeUid == "a-1" }
        val person = db.people().get("p-abbott")!!
        assertEquals("a-1", person.badgeUid)
        assertEquals("SERVER-T", person.rfidTag)
    }

    /** Opening a worker the phone doesn't have reads their badge, and adds no row for them. */
    @Test fun openingAWorkerNeverAddsThemToThePhone() = runTest {
        val db = newDb()
        val api = onlineApi().apply { people = { serverPeople } }
        val vm = build(api, db)
        vm.select("p-nunez"); settle { vm.state.value.badgeFor == "p-nunez" && !vm.state.value.detailLoading }
        assertEquals("n-1", vm.state.value.badgeUid)
        settle()
        assertNull(db.people().get("p-nunez"))
        assertEquals(0, db.people().count())
    }

    /** + New with the server's people list out of reach: the worker is on the phone with no badge, as before, and nothing says it failed. */
    @Test fun aNewWorkerOfflineIsSavedWithNoBadgeAsBefore() = runTest {
        val db = newDb()
        var tries = 0
        val api = onlineApi().apply {
            rolodexCreateResult = { rolodexDetail(rolodexRow("p-new", "Marcus", "Reed")) }
            people = { tries++; throw ApiError(0, "network") }
        }
        val vm = build(api, db)
        createNewWorker(vm, "Marcus", "Reed")
        settle { tries == 1 && vm.state.value.badgeFor == "p-new" }
        settle()
        val person = db.people().get("p-new")!!
        assertNull(person.badgeUid)
        assertNull(person.rfidTag)
        assertEquals("p-new", vm.state.value.selectedId)
        assertNull(vm.state.value.badgeUid)
        assertNull(vm.state.value.error)
    }

    // ── the offline copy after sign-out (spec §3.15) ──

    /** Sign-out clears the list; a save that answers afterwards must not write it back. */
    @Test fun aSaveThatLandsAfterSignOutLeavesNoListOnDisk() = runTest {
        val db = newDb()
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi()
        api.rolodexUpdateResult = { _, _ -> gate.await(); rolodexDetail(abbott).copy(job_title = "Lead") }
        val vm = build(api, db)
        vm.updateEdit(editing(vm).copy(jobTitle = "Lead"))
        vm.save(); settle()
        admin = false                                           // signed out: logout sets Anon, then deletes
        runBlocking { db.meta().delete(ROLODEX_META_KEY) }
        gate.complete(Unit); settle { !vm.state.value.saving }
        assertEquals("Lead", vm.state.value.detail?.job_title)  // the save itself went through
        settle()
        assertNull(cached(db))
    }

    @Test fun aListThatLandsAfterSignOutLeavesNoListOnDisk() = runTest {
        val db = newDb()
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi().apply { rolodexWorkersResult = { gate.await(); RolodexList("now", listOf(abbott)) } }
        val vm = RolodexViewModel(api, db, RolodexCacheStore(db) { admin }, scopeOverride = backgroundScope, clock = { T1 })
        settle()
        admin = false
        gate.complete(Unit); settle { !vm.state.value.loading }
        settle()
        assertNull(cached(db))
    }

    // ── photos (the worker page's camera badge) ──

    @Test fun aNewPhotoRefreshesThePageTheRowAndTheOfflineCopy() = runTest {
        val db = newDb()
        val api = onlineApi().apply { rolodexPhotoResult = { _, _ -> RolodexPhotoOut("https://files/abbott-v2.jpg", "v2") } }
        val vm = build(api, db)
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        val out = vm.uploadPhoto("p-abbott", byteArrayOf(1, 2, 3))
        assertEquals("v2", out.photo_version)
        assertEquals(listOf("p-abbott"), api.rolodexPhotos.map { it.first })
        val ui = vm.state.value
        assertEquals("v2", ui.detail?.photo_version)
        assertEquals("https://files/abbott-v2.jpg", ui.detail?.photo_url)
        assertTrue(ui.detail!!.has_photo)
        val row = ui.rows.first { it.person_id == "p-abbott" }
        assertEquals("v2", row.photo_version)
        assertEquals("https://files/abbott-v2.jpg", row.photo_url)
        assertNull(ui.rows.first { it.person_id == "p-nunez" }.photo_version)
        settle { cached(db)?.contains("v2") == true }
        assertFalse(cached(db)!!.contains("email"))
    }

    /** Spec §3.17: the camera badge follows the edit rule, and needs a connection. */
    @Test fun thePhotoActionIsOffWhenThePersonCantBeEditedOrOffline() = runTest {
        val vm = build(onlineApi().apply { rolodexWorkerResult = { rolodexDetail(abbott, canEdit = false) } })
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        assertNotNull(vm.state.value.detail)                    // the page is there; only the photo is refused
        vm.startPhoto()
        assertFalse(vm.photos.state.value.sheet)
        assertNull(vm.photos.state.value.target)

        val db = newDb()
        build(onlineApi(), db)
        val offline = build(onlineApi().apply { rolodexWorkersResult = { throw ApiError(0, "network") } }, db)
        offline.select("p-abbott"); settle { !offline.state.value.detailLoading }
        offline.startPhoto()
        assertFalse(offline.photos.state.value.sheet)

        val ok = build(onlineApi())
        ok.select("p-abbott"); settle { !ok.state.value.detailLoading }
        ok.startPhoto()
        assertTrue(ok.photos.state.value.sheet)
        assertEquals(PhotoTarget("p-abbott", "Ann Abbott"), ok.photos.state.value.target)
    }

    /** Take new photo → Position your photo → Use photo: one upload (a second tap sends nothing), then the page shows it. */
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun usePhotoUploadsOnceAndClosesThePhotoScreens() = runTest {
        val gate = CompletableDeferred<Unit>()
        val api = onlineApi().apply { rolodexPhotoResult = { _, _ -> gate.await(); RolodexPhotoOut("https://files/abbott-v2.jpg", "v2") } }
        val vm = build(api)
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        vm.startPhoto()
        vm.photos.takePhoto()
        assertEquals(PhotoStage.CAMERA, vm.photos.state.value.stage)
        assertFalse(vm.photos.state.value.sheet)
        vm.photos.use { Bitmap.createBitmap(600, 400, Bitmap.Config.ARGB_8888) }; settle { vm.photos.state.value.stage == PhotoStage.CROP }
        vm.photos.usePhoto()
        vm.photos.usePhoto(); settle { api.rolodexPhotos.isNotEmpty() }
        vm.photos.usePhoto(); settle()
        assertEquals(1, api.rolodexPhotos.size)
        assertTrue(vm.photos.state.value.uploading)
        gate.complete(Unit); settle { !vm.photos.state.value.uploading }
        assertEquals(PhotoStage.NONE, vm.photos.state.value.stage)
        assertNull(vm.photos.state.value.target)
        assertEquals("v2", vm.state.value.detail?.photo_version)
        assertEquals("v2", vm.state.value.rows.first { it.person_id == "p-abbott" }.photo_version)
    }

    /** A refused upload keeps the positioned photo and says why, in the spec's words. */
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun aRefusedUploadKeepsTheCropAndSaysWhy() = runTest {
        val cases = listOf(
            ApiError(413, "file_too_large") to "That photo couldn't be used. Take or choose another one.",
            ApiError(422, "unreadable_image") to "That photo couldn't be used. Take or choose another one.",
            ApiError(403, "rank_too_low") to "This person has a portal login ranked above yours.",
            ApiError(0, "network") to "No connection. Try again when you're back online.",
        )
        for ((failure, copy) in cases) {
            val api = onlineApi().apply { rolodexPhotoResult = { _, _ -> throw failure } }
            val vm = build(api)
            vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
            vm.startPhoto()
            vm.photos.takePhoto()
            vm.photos.use { Bitmap.createBitmap(600, 400, Bitmap.Config.ARGB_8888) }; settle { vm.photos.state.value.stage == PhotoStage.CROP }
            val crop = vm.photos.state.value.crop
            vm.photos.usePhoto(); settle { api.rolodexPhotos.isNotEmpty() && !vm.photos.state.value.uploading }
            assertEquals(failure.code, copy, vm.photos.state.value.error)
            assertEquals(failure.code, PhotoStage.CROP, vm.photos.state.value.stage)
            assertTrue(failure.code, crop === vm.photos.state.value.crop)
            assertNull(failure.code, vm.state.value.detail?.photo_version)
        }
    }

    /** Task 7 minor 2: Flip holds across Retake; the next photo starts on the back camera. */
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun flipSurvivesRetakeOnTheWorkerPage() = runTest {
        val vm = build(onlineApi())
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        vm.startPhoto()
        vm.photos.takePhoto()
        assertFalse(vm.photos.state.value.front)
        vm.photos.flip()
        assertTrue(vm.photos.state.value.front)
        vm.photos.use { Bitmap.createBitmap(600, 400, Bitmap.Config.ARGB_8888) }; settle { vm.photos.state.value.stage == PhotoStage.CROP }
        vm.photos.retake()
        assertEquals(PhotoStage.CAMERA, vm.photos.state.value.stage)
        assertTrue(vm.photos.state.value.front)
        vm.photos.close()
        assertFalse(vm.photos.state.value.front)
        vm.startPhoto()
        vm.photos.takePhoto()
        assertFalse(vm.photos.state.value.front)
    }

    /** One capture at a time: one on its way holds the shutter and Flip; a failed one frees them, and one that lands decodes. */
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun aCaptureOnItsWayHoldsTheCameraOnTheWorkerPage() = runTest {
        val vm = build(onlineApi())
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        vm.startPhoto()
        assertFalse(vm.photos.captureStarted())                 // the sheet, not the camera
        vm.photos.takePhoto()
        assertTrue(vm.photos.captureStarted())
        assertTrue(vm.photos.state.value.capturing)
        assertFalse(vm.photos.captureStarted())
        vm.photos.flip()
        assertFalse(vm.photos.state.value.front)
        vm.photos.captureFailed()
        assertFalse(vm.photos.state.value.capturing)
        assertTrue(vm.photos.captureStarted())
        vm.photos.use { Bitmap.createBitmap(600, 400, Bitmap.Config.ARGB_8888) }
        assertFalse(vm.photos.state.value.capturing)
        settle { vm.photos.state.value.stage == PhotoStage.CROP }
        assertEquals(PhotoStage.CROP, vm.photos.state.value.stage)
    }

    /** Task 7 minor 4: Choose photo on a device that can't open the photo library says so instead of doing nothing. */
    @Test fun aLibraryThatCantOpenSaysSoOnTheWorkerPage() = runTest {
        val vm = build(onlineApi())
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        vm.startPhoto()
        vm.photos.closeSheet()                                  // Choose photo on the sheet...
        vm.photos.libraryUnavailable()                          // ...and the picker can't open
        assertTrue(vm.photos.state.value.sheet)                 // the sheet is back, saying why
        assertEquals("This device can't open the photo library.", vm.photos.state.value.error)
        assertEquals(PhotoTarget("p-abbott", "Ann Abbott"), vm.photos.state.value.target)
        vm.photos.takePhoto()                                   // the camera instead
        assertNull(vm.photos.state.value.error)
        vm.photos.libraryUnavailable()                          // the camera's Library
        assertEquals(PhotoStage.CAMERA, vm.photos.state.value.stage)
        assertFalse(vm.photos.state.value.sheet)
        assertEquals("This device can't open the photo library.", vm.photos.state.value.error)
        vm.photos.close()
        vm.photos.libraryUnavailable()                          // nothing open: nothing to say
        assertNull(vm.photos.state.value.error)
        assertFalse(vm.photos.state.value.sheet)
    }

    @Test fun aPickThatIsntAPictureGoesBackToThePhotoStepAndSaysSo() = runTest {
        val vm = build(onlineApi())
        vm.select("p-abbott"); settle { !vm.state.value.detailLoading }
        vm.startPhoto()
        vm.photos.closeSheet()                                  // Choose photo: the picker opens from the page
        vm.photos.use { null }; settle { vm.photos.state.value.stage != PhotoStage.LOADING }
        assertEquals(PhotoStage.CAMERA, vm.photos.state.value.stage)
        assertEquals("That photo couldn't be used. Take or choose another one.", vm.photos.state.value.error)
        vm.photos.close()
        assertNull(vm.photos.state.value.target)
    }

    // ── copy and helpers ──

    @Test fun errorTextUsesTheSpecWords() {
        // A scope that is already gone: nothing loads, only the words are under test.
        val db = newDb()
        val vm = RolodexViewModel(FakeKioskApi(), db, RolodexCacheStore(db) { true }, scopeOverride = CoroutineScope(Job()).also { it.cancel() }, clock = { T1 })
        assertEquals("Your account can't use the Rolodex.", vm.errorText("forbidden"))
        assertEquals("Your account can't use the Rolodex.", vm.errorText("move_locked"))
        assertEquals("The system is in read-only mode, so changes can't be saved right now.", vm.errorText("read_only_mode"))
        assertEquals("Another person already uses that email.", vm.errorText("email_in_use"))
        assertEquals("This person has a portal login ranked above yours.", vm.errorText("rank_too_low"))
        assertEquals("You can't change your own status.", vm.errorText("cannot_target_self"))
        assertEquals("Add a note to blacklist someone.", vm.errorText("blacklist_requires_note"))
        for (code in listOf("file_too_large", "empty_file", "invalid_file_type", "unreadable_image", "image_too_large")) {
            assertEquals(code, "That photo couldn't be used. Take or choose another one.", vm.errorText(code))
        }
        assertEquals("No connection. Try again when you're back online.", vm.errorText("network"))
        assertEquals("Something went wrong. Try again.", vm.errorText("unknown_error"))
        assertEquals("Something went wrong. Try again.", vm.errorText(null))
    }

    @Test fun theOfflineBannerNamesTheTimeAndTheDayWhenItIsntToday() {
        val zone = ZoneId.of("America/Chicago")
        assertEquals(
            "Offline · showing the list from 3:42 PM. Changes need a connection.",
            offlineBannerText(T1, now = T2, zone = zone),
        )
        assertEquals(
            "Offline · showing the list from Oct 22, 3:42 PM. Changes need a connection.",
            offlineBannerText(T1, now = Instant.parse("2026-10-23T15:00:00Z"), zone = zone),
        )
    }

    /** The form offers the worker's own status and company even when the portal has retired or archived them. */
    @Test fun theFormKeepsARetiredStatusAndAnArchivedCompany() {
        val gone = rolodexDetail(abbott.copy(status = "on_leave", status_label = "On leave", company = RolodexCompany("c-old", "Old Crew")))
        assertEquals(listOf("active", "standby", "blacklist", "on_leave"), editStatuses(ROLODEX_OPTIONS, gone).map { it.first })
        assertEquals("On leave", editStatuses(ROLODEX_OPTIONS, gone).last().second)
        assertEquals(listOf(null, "c-Summit Crew", "c-Peak", "c-old"), companyChoices(ROLODEX_OPTIONS, gone).map { it.first })
        assertEquals("None", companyChoices(ROLODEX_OPTIONS, gone).first().second)
        val here = rolodexDetail(abbott)
        assertEquals(3, editStatuses(ROLODEX_OPTIONS, here).size)
        assertEquals(3, companyChoices(ROLODEX_OPTIONS, here).size)
        assertEquals(listOf(null, "L1", "L3"), levelChoices(ROLODEX_OPTIONS, here).map { it.first })
    }

    // ── the cache leaves with the session ──

    @Test fun signingOutClearsTheCachedList() = runBlocking<Unit> {
        val c = testContainer(api = FakeKioskApi())
        c.db.meta().put(MetaEntity(ROLODEX_META_KEY, "{}"))
        c.logout()
        assertNull(c.db.meta().get(ROLODEX_META_KEY))
    }

    @Test fun resetAppClearsTheCachedList() = runBlocking<Unit> {
        val c = testContainer(api = FakeKioskApi())
        c.db.meta().put(MetaEntity(ROLODEX_META_KEY, "{}"))
        c.resetApp(clearLocalData = {})
        assertNull(c.db.meta().get(ROLODEX_META_KEY))
    }
}
