package com.serversherpa.kiosk.data.heartbeat

import com.serversherpa.kiosk.core.devices.RegistrationState
import com.serversherpa.kiosk.core.model.HeartbeatIn
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.data.api.KioskApi
import com.serversherpa.kiosk.data.auth.LoginMethod
import com.serversherpa.kiosk.data.config.KioskConfig
import com.serversherpa.kiosk.data.environment.EnvironmentStore
import com.serversherpa.kiosk.data.identity.Identity
import com.serversherpa.kiosk.data.prefs.KioskPrefs
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * While someone is signed in and the app is in front: an immediate beat,
 * then one a minute. Each beat upserts the kiosk's Device row and returns
 * the registration state. Failures keep the last state (and any pending
 * sign_in) and are retried next tick. A Clear Setup the reply asks for is
 * applied once (setup dropped, Setup banner raised), announced on
 * [setupCleared], and acknowledged on an immediate re-beat and every beat
 * after until the reply stops asking for it. A reply with any registration
 * but "none" sets the kiosk's has-been-registered flag. The reply's scan type is written into
 * the saved setup when it differs, unless the setup changed while the beat was out.
 * [stopAndDropReplies] (an environment switch) makes every beat already sent drop its reply.
 */
class Heartbeat(
    private val api: KioskApi,
    private val identity: Identity,
    private val config: KioskConfig,
    private val prefs: KioskPrefs,
    private val environments: EnvironmentStore,
    private val deviceInfo: () -> Map<String, String>,
    private val intervalMs: Long = 60_000,
) {
    private val _registration = MutableStateFlow<RegistrationState?>(null)
    val registration: StateFlow<RegistrationState?> = _registration

    // No replay: a collector that starts later (a shell composed for the next
    // route) never sees a clear that was already announced.
    private val _setupCleared = MutableSharedFlow<String>(extraBufferCapacity = 1)
    /** Emits a Clear Setup id the moment it is applied, so the UI can go to Setup. */
    val setupCleared: SharedFlow<String> = _setupCleared

    private var job: Job? = null
    @Volatile private var pendingSignIn: LoginMethod? = null
    /** A reply is applied under [replies], and only while [epoch] is still the one its beat was
     *  sent in: [stopAndDropReplies] bumps it under the same lock. */
    private val replies = Mutex()
    @Volatile private var epoch = 0

    fun start(scope: CoroutineScope, signIn: LoginMethod?) {
        stop()
        if (signIn != null) pendingSignIn = signIn
        job = scope.launch(start = CoroutineStart.UNDISPATCHED) {
            while (isActive) {
                beat()
                delay(intervalMs)
            }
        }
    }

    fun stop() {
        job?.cancel(); job = null
        _registration.value = null
    }

    /**
     * An environment switch: stops, forgets a pending sign-in, and makes every beat already sent
     * (the loop's, or a [now] or [signInNow] still waiting) drop the old server's reply instead of
     * writing it. A reply being applied right now finishes first, so once this returns nothing
     * from those beats is written. The next start beats again as usual.
     */
    suspend fun stopAndDropReplies() {
        stop()
        replies.withLock {
            epoch++
            pendingSignIn = null
            _registration.value = null            // again: a reply applied while this waited set it
        }
    }

    /** Beat right now (after a rename). Resolves after the attempt. */
    suspend fun now() = beat()

    /** A sign-in beat right now, so the portal records who is signed in here (a station key is
     *  issued only to that person), with the session's own method: a sign-in still pending, else
     *  the one the last sign-in beat recorded (a restored session is that sign-in). With neither
     *  known, the beat goes without a method rather than a made-up one. */
    suspend fun signInNow() {
        val method = pendingSignIn ?: LoginMethod.fromWire(prefs.signInMethod.first())
        if (method != null) { if (pendingSignIn == null) pendingSignIn = method; beat(); return }
        beat(signInWithoutMethod = true)
    }

    private suspend fun beat(signInWithoutMethod: Boolean = false) {
        val sentIn = epoch
        val (serial, name) = identity.get()
        val asSignIn = pendingSignIn
        try {
            val sentSelection = prefs.setupSelection.first()
            val ack = prefs.pendingSetupClearAck()
            val result = api.heartbeat(HeartbeatIn(
                serial = serial, name = name, mode = "android", version = config.kioskVersion,
                raw_info = deviceInfo(), sign_in = asSignIn != null || signInWithoutMethod, login_method = asSignIn?.wire,
                setup_cleared = ack,
            ))
            // Any registration at all, from any server, and the kiosk counts as registered for
            // good: marked before the stale-reply check below, as on iOS, so a beat that lands
            // across a switch still counts.
            if (result.registration != RegistrationState.NONE.wire) environments.markRegistered()
            val asked = result.clear_setup
            val applied = replies.withLock {
                if (sentIn != epoch) return                // sent before a switch: the old server's answer
                if (asSignIn != null && pendingSignIn === asSignIn) pendingSignIn = null
                if (asSignIn != null) prefs.setSignInMethod(asSignIn.wire)
                // Settle and apply before anything else can throw, so a clear is never deferred.
                prefs.settleSetupClearAck(ack, asked)
                // True only the first time for an id, so the re-beat below happens at most
                // once per clear: a server repeating the id can't drive a loop.
                val applied = asked != null && prefs.applySetupClear(asked)
                _registration.value = RegistrationState.fromWire(result.registration)
                // Skipped after a clear (the setup is gone) so no extra edit can cancel the announcement.
                // A failure here must never lose `applied`: the clear's announcement and re-beat still happen.
                if (!applied) {
                    try {
                        applyScanType(sentSelection, result.scan_status, result.scan_status_label)
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        /* the next beat brings the server's value again */
                    }
                }
                applied
            }
            if (applied) {
                _setupCleared.tryEmit(asked!!)
                if (job?.isActive == true) beat()      // acknowledge right away (not after stop())
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            /* keep the last known state, any pending sign-in and any unsent ack */
        }
    }

    private suspend fun applyScanType(sentSelection: KioskSetupSelection?, status: String?, rawLabel: String?) {
        if (status.isNullOrBlank() || sentSelection == null) return
        val label = rawLabel?.takeIf { it.isNotBlank() } ?: status
        if (sentSelection.scanStatus == status && sentSelection.scanLabel == label) return
        prefs.updateSetupSelection { now ->
            // A selection changed since the beat went out was saved server first, so this reply may predate it; the next beat brings the server's value.
            // A setup changed and changed back within one round trip passes this guard; the next beat corrects it.
            if (now != sentSelection) now else now.copy(scanStatus = status, scanLabel = label)
        }
    }
}
