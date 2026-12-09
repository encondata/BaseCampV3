package com.serversherpa.kiosk.ui.screens.scan

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.KioskSetupIn
import com.serversherpa.kiosk.core.model.SetupOptionScanType
import com.serversherpa.kiosk.data.api.KioskApi
import com.serversherpa.kiosk.data.identity.Identity
import com.serversherpa.kiosk.data.prefs.KioskPrefs
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

data class ScanTypePickerUi(
    /** null while loading. */
    val options: List<SetupOptionScanType>? = null,
    val loadError: Boolean = false,
    /** The saved setup's scan type, read by open(). */
    val current: String? = null,
    /** The key being saved. */
    val saving: String? = null,
    /** The last save's error code. */
    val saveError: String? = null,
    /** A save landed: the dialog closes. */
    val saved: Boolean = false,
)

/** Changes the scan type of the setup Kiosk Setup saved: the server first (through Kiosk
 *  Setup's own save, same move and site), then the phone. It never touches the setup state
 *  and never syncs, since the move and site are unchanged. */
class ScanTypePickerViewModel(
    private val api: KioskApi, private val prefs: KioskPrefs, private val identity: Identity,
    scopeOverride: CoroutineScope? = null,
) : ViewModel() {
    private val scope = scopeOverride ?: viewModelScope
    private val _state = MutableStateFlow(ScanTypePickerUi())
    val state: StateFlow<ScanTypePickerUi> = _state
    /** The load in flight: a newer load supersedes it, so a late answer never lands over the newer list. */
    private var loadJob: Job? = null

    fun open() {
        _state.value = ScanTypePickerUi()
        scope.launch {
            val current = prefs.setupSelection.first()?.scanStatus
            _state.update { it.copy(current = current) }
        }
        load()
    }

    fun load() {
        loadJob?.cancel()
        _state.update { it.copy(options = null, loadError = false) }
        loadJob = scope.launch {
            try {
                val options = api.setupOptions().scan_types
                _state.update { it.copy(options = options, loadError = false) }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                _state.update { it.copy(loadError = true) }
            }
        }
    }

    fun pick(key: String) {
        if (_state.value.saving != null) return
        scope.launch {
            val sel = prefs.setupSelection.first()
            val initiativeId = sel?.initiativeId
            val siteId = sel?.siteId
            if (initiativeId == null || siteId == null) return@launch
            if (_state.value.saving != null) return@launch
            _state.update { it.copy(saving = key, saveError = null) }
            try {
                // Held open once the server has the new type, so the phone never disagrees with it.
                withContext(NonCancellable) {
                    val r = api.submitSetup(KioskSetupIn(identity.get().serial, initiativeId, siteId, key))
                    // One read-and-write: a setup cleared meanwhile stays cleared.
                    prefs.updateSetupSelection { now ->
                        now.copy(
                            initiativeId = r.initiative_id, initiativeName = r.initiative_name,
                            siteId = r.site_id, siteName = r.site_name, siteRole = r.site_role,
                            scanStatus = r.scan_status, scanLabel = r.scan_status_label,
                        )
                    }
                }
                _state.update { it.copy(saving = null, saved = true) }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                _state.update { it.copy(saving = null, saveError = (e as? ApiError)?.code ?: "unknown_error") }
            }
        }
    }
}
