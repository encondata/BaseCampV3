package com.serversherpa.kiosk.ui.screens.scan

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskSetupIn
import com.serversherpa.kiosk.core.model.KioskSetupResult
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.core.model.SetupOptionScanType
import com.serversherpa.kiosk.core.model.SetupOptions
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.identity.Identity
import com.serversherpa.kiosk.data.prefs.KioskPrefs
import java.io.File
import kotlin.coroutines.ContinuationInterceptor
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScanTypePickerViewModelTest {
    @get:Rule val tmp = TemporaryFolder()

    private val types = SetupOptions(scan_types = listOf(
        SetupOptionScanType("pre_stage", "Pre-stage", "#abc"),
        SetupOptionScanType("loaded", "Loaded", "#0a0"),
    ))
    private val seeded = KioskSetupSelection("i1", "Move A", "s2", "Dest", "destination", "pre_stage", "Pre-stage", labelKind = "front")
    private val loadedResult = KioskSetupResult("d", "i1", "Move A", "s2", "Dest", "destination", "loaded", "Loaded")

    private fun TestScope.newPrefs() =
        KioskPrefs(PreferenceDataStoreFactory.create(scope = backgroundScope) { File(tmp.root, "s.preferences_pb") })

    private fun TestScope.settle() = repeat(5) { runCurrent() }

    /** A fake whose submitSetup records its body and then waits on [gate]. */
    private class GatedApi(val gate: CompletableDeferred<KioskSetupResult>, val types: SetupOptions) : FakeKioskApi() {
        val bodies = ArrayList<KioskSetupIn>()
        init { setupOptionsResult = { types } }
        override suspend fun submitSetup(body: KioskSetupIn) = run { bodies += body; gate.await() }
    }

    @Test fun openLoadsTheTypesAndMarksTheCurrentOne() = runTest {
        val api = FakeKioskApi().apply { setupOptionsResult = { types } }
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), backgroundScope)
        vm.open(); settle()
        assertEquals(listOf("pre_stage", "loaded"), vm.state.value.options!!.map { it.key })
        assertEquals("pre_stage", vm.state.value.current)
    }

    @Test fun aLoadFailureShowsAndRetryLoadsAgain() = runTest {
        val api = FakeKioskApi().apply { setupOptionsResult = { throw ApiError(500, "unknown_error") } }
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), backgroundScope)
        vm.open(); settle()
        assertTrue(vm.state.value.loadError)
        api.setupOptionsResult = { types }
        vm.load(); settle()
        assertFalse(vm.state.value.loadError)
        assertEquals(2, vm.state.value.options!!.size)
    }

    @Test fun pickingAnotherTypeSavesItOnTheServerThenOnThePhone() = runTest {
        val gate = CompletableDeferred(loadedResult)
        val api = GatedApi(gate, types)
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val identity = Identity(prefs)
        val vm = ScanTypePickerViewModel(api, prefs, identity, backgroundScope)
        vm.open(); settle()
        vm.pick("loaded"); settle()
        assertEquals(listOf(KioskSetupIn(identity.get().serial, "i1", "s2", "loaded")), api.bodies)
        assertNull(api.bodies.single().station_type)
        val sel = prefs.setupSelection.first()!!
        assertEquals("loaded", sel.scanStatus)
        assertEquals("Loaded", sel.scanLabel)
        assertEquals("front", sel.labelKind)
        assertEquals("Dest", sel.siteName)
        assertTrue(vm.state.value.saved)
        assertNull(vm.state.value.saving)
        assertFalse("syncAssets" in api.calls)
    }

    @Test fun aFailedSaveKeepsTheOldTypeAndShowsTheCode() = runTest {
        val api = FakeKioskApi().apply {
            setupOptionsResult = { types }
            submitSetupResult = { throw ApiError(422, "bad_initiative") }
        }
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), backgroundScope)
        vm.open(); settle()
        vm.pick("loaded"); settle()
        assertEquals("pre_stage", prefs.setupSelection.first()!!.scanStatus)
        assertEquals("bad_initiative", vm.state.value.saveError)
        assertNull(vm.state.value.saving)
        assertFalse(vm.state.value.saved)
    }

    @Test fun aSecondPickWhileSavingIsIgnored() = runTest {
        val gate = CompletableDeferred<KioskSetupResult>()
        val api = GatedApi(gate, types)
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), backgroundScope)
        vm.open(); settle()
        vm.pick("loaded"); settle()
        vm.pick("pre_stage"); settle()
        assertEquals(1, api.bodies.size)
        assertEquals("loaded", vm.state.value.saving)
        gate.complete(loadedResult); settle()
    }

    @Test fun aPickFinishesOnThePhoneWhenTheScreenGoesMidCall() = runTest {
        val gate = CompletableDeferred<KioskSetupResult>()
        val api = GatedApi(gate, types)
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val own = CoroutineScope(Job() + coroutineContext[ContinuationInterceptor]!!)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), own)
        vm.open(); settle()
        vm.pick("loaded"); settle()
        assertEquals(1, api.bodies.size)
        own.cancel()
        gate.complete(loadedResult); settle()
        assertEquals("loaded", prefs.setupSelection.first()!!.scanStatus)
    }

    @Test fun aSetupDroppedMidCallIsNotWrittenBack() = runTest {
        val gate = CompletableDeferred<KioskSetupResult>()
        val api = GatedApi(gate, types)
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), backgroundScope)
        vm.open(); settle()
        vm.pick("loaded"); settle()
        prefs.setSetupSelection(null)
        gate.complete(loadedResult); settle()
        assertNull(prefs.setupSelection.first())
    }

    @Test fun openStartsCleanAfterAFailure() = runTest {
        val api = FakeKioskApi().apply {
            setupOptionsResult = { types }
            submitSetupResult = { throw ApiError(422, "bad_initiative") }
        }
        val prefs = newPrefs(); prefs.setSetupSelection(seeded)
        val vm = ScanTypePickerViewModel(api, prefs, Identity(prefs), backgroundScope)
        vm.open(); settle()
        vm.pick("loaded"); settle()
        assertEquals("bad_initiative", vm.state.value.saveError)
        vm.open(); settle()
        assertNull(vm.state.value.saveError)
        assertFalse(vm.state.value.saved)
        assertEquals(2, vm.state.value.options!!.size)
        assertEquals(2, api.calls.count { it == "setupOptions" })
    }
}
