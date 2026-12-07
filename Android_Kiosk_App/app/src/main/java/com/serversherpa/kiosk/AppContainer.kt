package com.serversherpa.kiosk

import android.Manifest
import android.app.Application
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.SystemClock
import android.util.Log
import android.view.KeyEvent
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.core.content.ContextCompat
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.preferencesDataStore
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import com.serversherpa.kiosk.core.environment.Environments
import com.serversherpa.kiosk.core.environment.SavedEnvironment
import com.serversherpa.kiosk.core.environment.asSaved
import com.serversherpa.kiosk.core.environment.portalUrl
import com.serversherpa.kiosk.core.labels.SavedPrinter
import com.serversherpa.kiosk.core.rfid.SledBarcode
import com.serversherpa.kiosk.core.rfid.SledInfo
import com.serversherpa.kiosk.core.rfid.SledScannerState
import com.serversherpa.kiosk.core.scan.SledScanGuard
import com.serversherpa.kiosk.core.settings.SettingsTabId
import com.serversherpa.kiosk.data.api.AndroidSecretStore
import com.serversherpa.kiosk.data.api.KioskApi
import com.serversherpa.kiosk.data.api.OkHttpKioskApi
import com.serversherpa.kiosk.data.api.OkHttpStationApi
import com.serversherpa.kiosk.data.api.RefreshCookieJar
import com.serversherpa.kiosk.data.api.SecretStore
import com.serversherpa.kiosk.data.api.SessionStore
import com.serversherpa.kiosk.data.api.kioskDispatcher
import com.serversherpa.kiosk.data.api.StationApi
import com.serversherpa.kiosk.data.auth.AuthState
import com.serversherpa.kiosk.data.auth.AndroidBiometricKeys
import com.serversherpa.kiosk.data.auth.BiometricKeys
import com.serversherpa.kiosk.data.auth.BiometricSignIn
import com.serversherpa.kiosk.data.auth.KioskAuth
import com.serversherpa.kiosk.data.auth.MoveSetupGuard
import com.serversherpa.kiosk.data.auth.SessionCoordinator
import com.serversherpa.kiosk.data.config.KioskConfig
import com.serversherpa.kiosk.data.update.AppUpdates
import com.serversherpa.kiosk.data.update.UpdateDeps
import com.serversherpa.kiosk.data.update.createAppUpdates
import com.serversherpa.kiosk.data.db.KioskDatabase
import com.serversherpa.kiosk.data.environment.EnvironmentListFetcher
import com.serversherpa.kiosk.data.environment.EnvironmentStore
import com.serversherpa.kiosk.data.environment.EnvironmentSwitcher
import com.serversherpa.kiosk.data.heartbeat.Heartbeat
import com.serversherpa.kiosk.data.identity.Identity
import com.serversherpa.kiosk.data.labels.LabelBuilder
import com.serversherpa.kiosk.data.labels.LabelEngine
import com.serversherpa.kiosk.data.labels.LabelGenerator
import com.serversherpa.kiosk.data.labels.LabelSettingsStore
import com.serversherpa.kiosk.data.outbox.Outbox
import com.serversherpa.kiosk.data.outbox.RoomOutboxStore
import com.serversherpa.kiosk.data.prefs.KioskPrefs
import com.serversherpa.kiosk.data.printer.AndroidBluetoothLe
import com.serversherpa.kiosk.data.printer.BluetoothLeClient
import com.serversherpa.kiosk.data.printer.LabelSender
import com.serversherpa.kiosk.data.printer.LocalNetworks
import com.serversherpa.kiosk.data.printer.NetworkZebra
import com.serversherpa.kiosk.data.printer.PrinterGuard
import com.serversherpa.kiosk.data.printer.PrinterLock
import com.serversherpa.kiosk.data.printer.ZebraBluetooth
import com.serversherpa.kiosk.data.printer.ZebraTransport
import com.serversherpa.kiosk.data.printer.isUpTo
import com.serversherpa.kiosk.data.printer.lockedSender
import com.serversherpa.kiosk.data.printer.send
import com.serversherpa.kiosk.data.printer.transportFor
import com.serversherpa.kiosk.data.push.FcmTokens
import com.serversherpa.kiosk.data.push.FirebaseFcmTokens
import com.serversherpa.kiosk.data.push.PendingOpen
import com.serversherpa.kiosk.data.push.PushActions
import com.serversherpa.kiosk.data.push.PushKeyStore
import com.serversherpa.kiosk.data.push.PushRegistrar
import com.serversherpa.kiosk.data.rolodex.RolodexCacheStore
import com.serversherpa.kiosk.data.station.StationKeyStore
import com.serversherpa.kiosk.data.station.StationStatus
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.data.station.issueAndStore
import com.serversherpa.kiosk.data.sync.Sync
import com.serversherpa.kiosk.input.ScanBus
import com.serversherpa.kiosk.input.ScanEvent
import com.serversherpa.kiosk.input.ScanSource
import com.serversherpa.kiosk.input.camera.hasCamera
import com.serversherpa.kiosk.input.datawedge.DataWedge
import com.serversherpa.kiosk.input.datawedge.DataWedgeReceiver
import com.serversherpa.kiosk.input.datawedge.isZebraHost
import com.serversherpa.kiosk.input.nfc.AndroidNfcCards
import com.serversherpa.kiosk.input.nfc.NfcCards
import com.serversherpa.kiosk.input.rfid.RfidController
import com.serversherpa.kiosk.input.rfid.RfidPermissions
import com.serversherpa.kiosk.input.rfid.RfidReader
import com.serversherpa.kiosk.input.rfid.SledNudgeReceiver
import com.serversherpa.kiosk.input.rfid.ZebraRfidReader
import com.serversherpa.kiosk.nettest.InternetTest // INTERNET-TEST
import com.serversherpa.kiosk.nettest.InternetTestRoutes // INTERNET-TEST
import com.serversherpa.kiosk.ui.flash.FlashController
import com.serversherpa.kiosk.ui.guards.StationSignedInCount
import com.serversherpa.kiosk.ui.screens.login.EnrollOffer
import com.serversherpa.kiosk.ui.sound.SoundPlayer
import java.io.File
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.OkHttpClient

private val Context.kioskDataStore by preferencesDataStore(name = "kiosk_prefs")

/** Manual dependency wiring: one instance, built by KioskApplication. */
class AppContainer(
    private val app: Application,
    secrets: SecretStore? = null,
    val db: KioskDatabase = KioskDatabase.build(app),
    dataStore: DataStore<Preferences> = app.kioskDataStore,
    rfidReaderOverride: RfidReader? = null,
    /** Tests: fakes for the portal's session and station clients. */
    apiOverride: KioskApi? = null,
    stationApiOverride: StationApi? = null,
    /** Tests: a fake Bluetooth LE adapter for the printer link. */
    bluetoothOverride: BluetoothLeClient? = null,
    /** Tests: the biometric sign-in key (JVM tests have no AndroidKeyStore). */
    biometricKeysOverride: BiometricKeys? = null,
    /** Tests: the FCM token source (JVM tests never touch Firebase). */
    fcmTokensOverride: FcmTokens? = null,
    /** Tests: the update check (the direct flavor's real one talks to devices.<env>). */
    updatesOverride: AppUpdates? = null,
    /** Tests: the phone's NFC (JVM tests have no NFC adapter). */
    nfcOverride: NfcCards? = null,
    /** Tests: where the environment list is downloaded from (never the status site). */
    environmentListUrl: String = Environments.STATUS_LIST_URL,
) {
    /** EncryptedSharedPreferences unlocks an Android Keystore key — too slow for
     *  Application.onCreate. The jar's first use builds it, on whatever OkHttp
     *  thread that turns out to be, never the main thread. */
    private val androidSecrets by lazy { AndroidSecretStore(app) }
    private val secretStore: SecretStore = secrets ?: object : SecretStore {
        override fun get(key: String): String? = androidSecrets.get(key)
        override fun put(key: String, value: String) = androidSecrets.put(key, value)
        override fun remove(key: String) = androidSecrets.remove(key)
        override fun keys(): Set<String> = androidSecrets.keys()
    }
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    val prefs = KioskPrefs(dataStore)
    val internetTest = InternetTest(dataStore, scope) // INTERNET-TEST
    /** The saved environment, the last good environment list and the has-been-registered flag. */
    val environments = EnvironmentStore(prefs)
    /** Where the kiosk connects until an environment is picked: Dev in debug builds, Prod in release. */
    val defaultEnvironment: SavedEnvironment = checkNotNull(Environments.byId(BuildConfig.DEFAULT_ENVIRONMENT_ID)) {
        "DEFAULT_ENVIRONMENT_ID ${BuildConfig.DEFAULT_ENVIRONMENT_ID} is not a built-in environment"
    }.asSaved()
    val config = KioskConfig(environments, defaultEnvironment, BuildConfig.KIOSK_VERSION)
    val identity = Identity(prefs)
    val cookieJar = RefreshCookieJar(secretStore)
    val httpClient: OkHttpClient = OkHttpClient.Builder().cookieJar(cookieJar).dispatcher(kioskDispatcher())
        .connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS).build()
    /** The environment chooser's list (status site, else the last good copy, else built in). */
    val environmentList = EnvironmentListFetcher(httpClient, environments, environmentListUrl)
    val session = SessionStore(httpClient, config, scope)
    val api: KioskApi = apiOverride ?: OkHttpKioskApi(httpClient, config, session,
        route = InternetTestRoutes::portal, // INTERNET-TEST
    )
    /** A Time Clock station's signed-out calls: the station key only, no session. */
    val stationApi: StationApi = stationApiOverride ?: OkHttpStationApi(httpClient)
    val stationKeys = StationKeyStore(secretStore)
    /** Whether a Time Clock station's key is there, and whether the portal has paused it. */
    val station = StationStatus(stationKeys, apiBase = { config.apiUrlNow() })
    /** "This is my phone" and its push registration. Firebase only when this build has a Firebase
     *  project (google-services.json); otherwise the push step says push isn't available. Chosen
     *  on first use, after Firebase's own startup has run. */
    val pushKeys = PushKeyStore(secretStore)
    val pushRegistrar by lazy {
        PushRegistrar(
            api, pushKeys, fcmTokensOverride ?: FirebaseFcmTokens.forApp(app), apiBase = { config.apiUrlNow() },
            personId = { (auth.state.value as? AuthState.Authed)?.person?.id },
        )
    }
    /** A push alert's Snooze and Mark read buttons (data/push/PushActionReceiver.kt). */
    val pushActions by lazy { PushActions(api, pushKeys, apiBase = { config.apiUrlNow() }) }
    /** A tapped alert waiting to open Notifications (MainActivity offers it, the shell takes it). */
    val pendingOpen = PendingOpen()
    val auth = KioskAuth(api, session, identity, scope)
    /** Fingerprint or face sign-in on a personal phone: the offer, Turn on, the card, Forget. */
    val biometric = BiometricSignIn(
        api, auth, biometricKeysOverride ?: AndroidBiometricKeys(app), prefs, identity,
        // Read at the API's origin, where the key is stored: a read under any other URL deletes it.
        stationKeyPresent = { station.credentials() != null },
    )
    /** The Turn on sheet after a password sign-in (KioskApp shows it over any signed-in screen). */
    val enrollOffer = EnrollOffer(biometric, auth, scope)
    /** The Rolodex's offline list: kept only while an admin is signed in. */
    val rolodexCache = RolodexCacheStore(db) { (auth.state.value as? AuthState.Authed)?.isAdmin == true }
    val sync = Sync(api, db, scope, fontsDir = File(app.filesDir, "label-fonts"))
    val labelEngine: LabelEngine = LabelGenerator(app)
    /** One connection to the saved printer at a time, app-wide: Print Labels' sends and every
     *  Printer Setup call (identify, checks, font installs, test labels) go through it. */
    val printerLock = PrinterLock()
    /** Each printer's state after a failed send or a cut font install (the `~JX` clear, the stop),
     *  keyed to the printer and applied under [printerLock] by the same callers. The stops are kept
     *  across launches (`KioskPrefs.printerStops`: a cut font leaves the printer waiting for the
     *  rest of it, relaunch or not) and read back here in [scope]; saving another printer keeps
     *  every mark (each belongs to its printer: Ruling 16). */
    val printerGuard = PrinterGuard(prefs.printerStops, scope)
    /** The app's one Bluetooth LE link to a Zebra (D4): it connects on first need and stays up while
     *  the app is in use, and closes when the app goes to the background, on sign-out, when the
     *  session ends, and when another printer is saved. Its own scope, a child of [scope] (canceling
     *  that stops the link's event loop), runs on Default, never Main: its progress callbacks (a font
     *  install's) run there. Nothing scans, and nothing asks for a permission, until Bluetooth is
     *  picked in Printer Setup or a Bluetooth printer is used. */
    val zebraBluetooth = ZebraBluetooth(
        bluetoothOverride ?: AndroidBluetoothLe(app),
        CoroutineScope(SupervisorJob(scope.coroutineContext[Job]) + Dispatchers.Default),
    )
    /** The one writer of the saved printer. Another printer saved (or none): a link up to the
     *  printer just saved stays (Printer Setup brought it up to choose it); a link to any other
     *  printer lets it go. The guard's marks stay: each belongs to its printer, so switching A→B→A
     *  still owes A its `~JX` (Ruling 16). */
    val labelSettings = LabelSettingsStore(prefs, onConnectionChange = {
        if (!zebraBluetooth.link.value.isUpTo(prefs.labels.first().printer)) zebraBluetooth.close()
    })
    /** Print Labels' sender: straight to the printer (no status checks before or after), one
     *  connection at a time with Printer Setup's calls, under the guard's rules. */
    val labelSender: LabelSender = lockedSender(printerLock, printerGuard) { printer, zpl ->
        withContext(Dispatchers.IO) { zebraFor(printer).send(zpl) }
    }
    val labelBuilder = LabelBuilder(db, labelEngine, labelSettings, scope)
    val outbox = Outbox(RoomOutboxStore(db.outbox()), api, identity, scope)
    val hasDataWedge: Boolean = DataWedge.isPresent(app)
    val isZebraHost: Boolean = isZebraHost(app)
    val hasCamera: Boolean = hasCamera(app)
    val heartbeat = Heartbeat(api, identity, config, prefs, environments, deviceInfo = {
        mapOf(
            "manufacturer" to Build.MANUFACTURER, "model" to Build.MODEL,
            "android_version" to Build.VERSION.RELEASE, "sdk_int" to Build.VERSION.SDK_INT.toString(),
            "datawedge" to hasDataWedge.toString(),
        )
    })
    val foreground = MutableStateFlow(false)
    /** Settings › This Kiosk's environment change: the gates, then everything of the old server cleared. */
    val environmentSwitcher by lazy {
        EnvironmentSwitcher(
            environments, api, authState = { auth.state.value }, outbox, biometric, push = { pushRegistrar }, pushKeys,
            stationKeys, prefs, cookieJar, heartbeat, logout = { logout() }, resetApp = { resetApp() },
        )
    }

    /** The in-app update check: real in the direct flavor, [NoAppUpdates] in the Play one. */
    val updates: AppUpdates by lazy {
        updatesOverride ?: createAppUpdates(
            UpdateDeps(app, httpClient, session, apiUrl = { config.apiUrlNow() },
                authState = auth.state, foreground = foreground, scope = scope),
        )
    }
    /** The phone's NFC: the Time Clock's card taps and the Rolodex's card writer. Built on first use,
     *  so nothing touches the NFC adapter until a screen asks for it. */
    val nfc: NfcCards by lazy { nfcOverride ?: AndroidNfcCards(app) }
    val scanBus = ScanBus()

    private val _lastInput = MutableStateFlow(Long.MIN_VALUE)
    /** The last key down anywhere in the app's window, or the last change typed into a text field,
     *  on elapsedRealtime: a signed-in Time Clock station's return counts both. MainActivity notes
     *  every key ([noteKey]) before passing it on, whether or not anything has focus; the text
     *  fields note each change ([noteTyping], through LocalStationActivity), since the system
     *  keyboard sends no key the window sees, and the Write NFC card dialog notes each card, button
     *  and Back the same way. */
    val lastInput: StateFlow<Long> = _lastInput.asStateFlow()

    /** A key down counts for [lastInput]. Reads the key only: never consumes or changes it. */
    fun noteKey(event: KeyEvent) {
        if (event.action == KeyEvent.ACTION_DOWN) _lastInput.value = SystemClock.elapsedRealtime()
    }

    /** A call to LocalStationActivity counts for [lastInput]: a change typed into a text field,
     *  a card, button or Back in the Write NFC card dialog, and the other places that call it. */
    fun noteTyping() { _lastInput.value = SystemClock.elapsedRealtime() }

    /** A signed-in Time Clock station's 5-minute count (StationSignedInReturn), here so it
     *  outlives the composition: an activity that finishes while someone is signed in leaves the
     *  session in this process, and the next composition counts on from it. */
    val stationCount = StationSignedInCount()

    /** One station sign-out at a time: the Time Clock tile ([startTimeclock]), each attempt of
     *  the idle return ([returnStationToTimeclock]) and the launch's ([restoreSession]). */
    private val stationSignOut = Mutex()
    private val _stationReturnsUnderWay = MutableStateFlow(0)
    /** Idle-return attempts under way: while above 0 and someone is still signed in, KioskApp
     *  holds every touch (nothing is shown). Each attempt lets go as it ends, however it ends. */
    val stationReturnsUnderWay: StateFlow<Int> = _stationReturnsUnderWay.asStateFlow()
    /** How long a failed idle return waits before it tries again; a test seam. */
    internal var stationReturnRetryMs = STATION_RETURN_RETRY_MS

    val dataWedgeReceiver = DataWedgeReceiver(scanBus)
    val flash = FlashController(scope)
    val sound = SoundPlayer(prefs, scope)

    // Every test passes rfidReaderOverride (see TestContainer.kt) so it never
    // constructs the real Zebra reader. Nothing above the interface can tell
    // the difference between this and the fake.
    val rfidReader: RfidReader = rfidReaderOverride ?: ZebraRfidReader(app, scope, isZebraHost)
    val rfid = RfidController(
        rfidReader, prefs.rfid, scope, zebraHost = isZebraHost, printerBusy = { printerLock.isLocked }, sledFlashesOn = prefs.sledFlash,
    )

    /** Delivers each sled scan once, typed or through the sled's scanner, whichever comes first
     *  (ruling 3). MainActivity provides it to the scan boxes; typing counts as sled activity. */
    val sledScanGuard = SledScanGuard(log = { Log.i(SLED_LOG_TAG, it) }, onTyping = { rfid.noteActivity() })

    /** The Settings tab on screen while Settings is composed, else null (ruling 33): with the
     *  route, it tells the controller whether Settings › RFID, a sled screen, is open. */
    val settingsTab = MutableStateFlow<SettingsTabId?>(null)

    /** Bluetooth on, or the sled's link appearing: a nudge for the reconnect (registered while
     *  in front, by [processLifecycle]). Whose link counts is the controller's own rule
     *  (`nudgeAddress()`: the last or saved sled while it is still paired), so the two filters
     *  never disagree. */
    internal val sledNudgeReceiver = SledNudgeReceiver(
        nudge = { reason, address, name -> rfid.nudge(reason, address, name) },
        lastSledAddress = { rfid.nudgeAddress() },
        canReadDevices = { context ->
            Build.VERSION.SDK_INT < Build.VERSION_CODES.S ||
                ContextCompat.checkSelfPermission(context, Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED
        },
    )

    private val scannerInputSent = AtomicBoolean(false)

    /** Ruling 2: on a Zebra host, turns DataWedge's scanner input back on once per process (an
     *  earlier build's plugin setting could have left the handheld's own scanner off). Called
     *  from MainActivity's onResume, after [start] has configured DataWedge. */
    fun enableScannerInputOnce(context: Context) {
        if (!isZebraHost) return
        if (scannerInputSent.compareAndSet(false, true)) {
            DataWedge.enableScannerInput(context)
            // Hardware script step 30 counts this line: one per process.
            Log.i(DATAWEDGE_LOG_TAG, "Sent DataWedge's ENABLE_PLUGIN for the scanner input (once per process).")
        }
    }

    /** The app coming to the front and going to the background (ProcessLifecycleOwner; [start]
     *  registers it). */
    internal val processLifecycle: DefaultLifecycleObserver = object : DefaultLifecycleObserver {
        override fun onStart(owner: LifecycleOwner) {
            foreground.value = true
            outbox.start()
            // Called directly here, not from inside a scope.launch: a
            // fast background/foreground/background flurry (an incoming
            // call, the notification shade, a screen lock) must not let
            // this land after a disconnectForLifecycle() a later onStop
            // issues, or the reverse. connectForLifecycle() enqueues
            // synchronously onto RfidController's own command channel —
            // the same one arm()/disarm()/stopBurst() use — so as long
            // as onStart/onStop each call straight in like this, the
            // order those calls land in that channel always matches the
            // order Android delivered the lifecycle events, regardless
            // of how long the enabled/permission check or the connect
            // itself then takes. See RfidController's class doc.
            rfid.connectForLifecycle { prefs.rfid.first().enabled && RfidPermissions.granted(app) }
            sledNudgeReceiver.register(app)
            // Back from Settings, say: Android sends nothing when a permission is granted.
            zebraBluetooth.refreshAvailability()
        }
        override fun onStop(owner: LifecycleOwner) {
            foreground.value = false
            rfid.disconnectForLifecycle()
            sledNudgeReceiver.unregister(app)
            outbox.stop()
            // No Bluetooth in the background: a label already going out finishes, then the link closes.
            zebraBluetooth.close()
        }
    }

    fun start() {
        // URLs typed before the environment picker become the saved environment (once), then the
        // build's default is saved when nothing is, so a later build with another default never
        // moves this kiosk. Until they land, config already resolves the same way. Nothing may
        // escape the scope.
        scope.launch {
            try { environments.migrateIfNeeded(defaultEnvironment.portalUrl) } catch (e: CancellationException) { throw e } catch (_: Exception) { }
            try { environments.pinIfUnsaved(defaultEnvironment) } catch (e: CancellationException) { throw e } catch (_: Exception) { }
        }
        internetTest.start(auth.state, prefs.devMode, heartbeat.setupCleared) // INTERNET-TEST
        // Two launches: the footer's sync line must not wait on auth's network call.
        scope.launch { identity.get(); restoreSession() }
        scope.launch { sync.hydrate() }
        labelBuilder.start(sync.status)
        scope.launch {
            session.sessionEnded.collect {
                cookieJar.clearRefreshCookie()
                zebraBluetooth.close()
            }
        }
        watchRolodexCache()
        // Clear Setup revokes a Time Clock station's key on the portal; drop it here too.
        scope.launch(Dispatchers.IO) { heartbeat.setupCleared.collect { stationKeys.clear() } }
        SessionCoordinator(auth, heartbeat, foreground, scope).start()
        updates.start()
        // A dropped setup can't keep a Time Clock station's key either.
        MoveSetupGuard(auth.state, prefs, scope, onSetupDropped = { station.drop() },
            onDropped = internetTest::onSetupDropped, // INTERNET-TEST
        ).start()
        ProcessLifecycleOwner.get().lifecycle.addObserver(processLifecycle)
        DataWedge.configure(app)
        rfid.start()
        startSledWiring()
        // A push token update that failed before (network, read-only mode) goes again.
        // The scope has no exception handler, so nothing may escape: this runs on every start of
        // every device, and the Keystore-backed key store can throw.
        scope.launch {
            try { pushRegistrar.onAppStart() } catch (e: CancellationException) { throw e } catch (_: Exception) { }
        }
        watchPersonalPhone()
    }

    /**
     * The launch's cookie restore. A Time Clock station never adopts the session it finds: its
     * 5-minute count (StationSignedInReturn) ended with the process, so whoever was signed in when
     * the app stopped (a crash, an update or a reboot overnight, the phone short of memory) may
     * have left hours ago. That session is signed out as the idle return would sign it out, while
     * auth is still Loading, so nothing shows it, and the station rests on Welcome. A sign-out
     * that fails drops the session on this phone (its tokens and cookie) and logs why. Never
     * throws, except to cancel. Called by [start].
     */
    internal suspend fun restoreSession() {
        if (auth.restore(adopt = { !isTimeclockStationNow() })) return
        stationSignOut.withLock {
            try {
                signOutAtStation()
            } catch (e: CancellationException) { throw e } catch (e: Exception) {
                Log.w(STATION_RETURN_LOG_TAG, "A Time Clock station couldn't sign out the session it found at launch; dropped it here.", e)
                auth.dropUnadopted()
                cookieJar.clearRefreshCookie()
                try { rolodexCache.clear() } catch (e: CancellationException) { throw e } catch (_: Exception) { /* the watch tries again */ }
            }
        }
    }

    /** Whether the saved setup is a Time Clock station's; a setup that can't be read is not. */
    private suspend fun isTimeclockStationNow(): Boolean = try {
        prefs.setupSelection.first()?.stationType == TIMECLOCK_STATION
    } catch (e: CancellationException) { throw e } catch (_: Exception) { false }

    /** Each sign-in and each start or return to the front, once the heartbeat has bound the session
     *  to this phone: an admin's phone is brought in line with the server (PushRegistrar.check:
     *  push registered again silently, or a released phone's key dropped). Never on a Zebra.
     *  Failures are let go; the next sign-in, return or Settings open tries again. Called by start(). */
    internal fun watchPersonalPhone(): Job = scope.launch {
        combine(auth.state, heartbeat.registration) { state, registration ->
            (state as? AuthState.Authed)?.takeIf { registration != null && it.isAdmin && !isZebraHost }?.person?.id
        }.distinctUntilChanged().collect { personId ->
            if (personId == null) return@collect
            try { pushRegistrar.check() } catch (e: CancellationException) { throw e } catch (_: Exception) { }
        }
    }

    /** The sled's scanner state into the guard, its barcodes onto the scan bus once, and the
     *  address of a sled the adapter chose by itself saved. Called by [start]. */
    private fun startSledWiring() {
        scope.launch { rfidReader.scanner.collect { sledScanGuard.scannerReady = it == SledScannerState.Ready } }
        scope.launch { rfidReader.barcodes.collect { onSledBarcode(it) } }
        scope.launch { rfidReader.info.collect { onSledInfo(it) } }
    }

    /**
     * A barcode from the sled's scanner session: held while a typed copy may still be arriving,
     * then offered to the guard, then published as [ScanSource.SLED] while the app is in front
     * (ruling 19: in the background it is dropped, as a DataWedge scan is). The hold advances by
     * the waits it made rather than by reading the clock again, so it always ends.
     */
    private suspend fun onSledBarcode(barcode: SledBarcode) {
        val arrived = SystemClock.elapsedRealtime()
        var waited = 0L
        while (true) {
            val hold = sledScanGuard.sessionHoldMs(arrived, arrived + waited)
            if (hold == 0L) break
            delay(hold)
            waited += hold
        }
        if (!sledScanGuard.acceptSession(barcode.value, arrived + waited)) return
        if (!foreground.value) {
            Log.i(SLED_LOG_TAG, "A sled barcode arrived with the app in the background; dropped (${barcode.value.length} characters).")
            return
        }
        scanBus.publish(ScanEvent(barcode.value, ScanSource.SLED, barcode.label))
        // The positive line for the route (hardware script step 18): length and type, never the value.
        Log.i(SLED_LOG_TAG, "Delivered a sled scan through the scanner session (${barcode.value.length} characters, ${barcode.label ?: "type unknown"}).")
        rfid.noteActivity()
    }

    /**
     * Ruling 38: the address of a sled the adapter chose by itself is saved, so the next connect
     * goes straight to it. The edit re-checks the saved address: a sled the operator picked
     * meanwhile (one still paired) is kept.
     */
    private suspend fun onSledInfo(info: SledInfo?) {
        if (info == null || !info.autoChosen) return
        val address = info.address ?: return
        if (prefs.rfid.first().readerAddress.equals(address, ignoreCase = true)) return
        val paired = rfidReader.pairedSleds()
        prefs.updateRfid { s ->
            val saved = s.readerAddress
            if (saved == null || paired.none { it.address.equals(saved, ignoreCase = true) }) s.copy(readerAddress = address) else s
        }
    }

    /**
     * Settings › Developer › Reset app: a fresh setup on a kiosk that stays signed in. Clears the
     * synced move data (with the generated labels, templates and font files: Sync.clearLocalData),
     * the Kiosk Setup selection and setup state, the label settings (printer, offsets, peel) and the
     * Rolodex's offline list.
     * Drops a Time Clock station's key with the setup. Keeps the outbox (unsent scans), the sign-in, the API and portal URLs, the kiosk's identity
     * and name, and the appearance, sound, RFID, camera, checkpoint and developer-mode
     * preferences. The label builder ends stopped, waiting for a sync. The Print Labels list
     * lives in its screen's ViewModel, which the caller's trip Home clears. Throws when the local
     * data couldn't be cleared; the setup is then left as it was. [clearLocalData] is a test seam.
     */
    suspend fun resetApp(clearLocalData: suspend () -> Unit = { sync.clearLocalData() }) {
        clearLocalData()
        rolodexCache.clear()
        prefs.clearSetup()
        withContext(Dispatchers.IO) { stationKeys.clear() }
        labelSettings.reset()
        // No build left over. A settings change may still start one, which finds no synced move
        // and ends at once waiting for a sync, as the stop does.
        labelBuilder.stop()
    }

    /** The saved printer the way its connection reaches it: the network printer at its host, over
     *  the Wi-Fi or Ethernet network's own sockets; the Bluetooth printer over [zebraBluetooth] (by
     *  the address it was saved with, else its serial). */
    fun zebraFor(printer: SavedPrinter): ZebraTransport = transportFor(
        printer,
        network = { host -> NetworkZebra(host, socketFactory = LocalNetworks.socketFactoryFor(app, host)) },
        bluetooth = zebraBluetooth::transport,
    )

    suspend fun logout() {
        internetTest.beforeSignOut() // INTERNET-TEST
        zebraBluetooth.close()
        auth.logout()
        cookieJar.clearRefreshCookie()
        // Also done by the watch below; here too so it's done when this returns. The delete runs to
        // the end even though signing out disposes the screen whose scope called this.
        try { rolodexCache.clear() } catch (e: CancellationException) { throw e } catch (_: Exception) { /* the watch tries again */ }
    }

    /** The Rolodex's offline list holds names an admin loaded: it goes on every end of a session
     *  (Sign out, a session that ended, one that couldn't be restored at launch). Called by start(). */
    internal fun watchRolodexCache(): Job = rolodexCache.clearWhenTheSessionEnds(auth.state, scope)

    /** Issues this kiosk's station key under the signed-in session and stores it bound to the
     *  API origin, with the one sign-in heartbeat and retry a `not_signed_in_here` answer calls
     *  for. Throws ApiError. */
    suspend fun issueStationKey() {
        station.issueAndStore(api, identity.get().serial) { heartbeat.signInNow() }
    }

    /**
     * A Time Clock station's Home tile (the web's Start Time Clock): closes the fingerprint offer,
     * makes sure the station has its key, then signs the person out, which leaves the station on
     * Welcome. A key that can't be had throws ApiError and keeps the person signed in. One at a
     * time with the idle return: when that signed the person out first, this finds nobody signed
     * in and does nothing.
     */
    suspend fun startTimeclock() {
        stationSignOut.withLock {
            if (auth.state.value !is AuthState.Authed) return
            enrollOffer.close()      // no offer or Turn on while the sign-out runs
            if (station.credentials() == null) issueStationKey()
            logout()
        }
    }

    /**
     * A signed-in Time Clock station left idle (StationSignedInReturn): the Time Clock tile's work,
     * except that a key that can't be had never keeps anyone signed in. The person is signed out
     * anyway, and Welcome shows its missing-key state. One at a time with the tile, and touches are
     * held while an attempt runs ([stationReturnsUnderWay]). A sign-out that fails is logged and
     * tried again after [stationReturnRetryMs] while someone is still signed in at a Time Clock
     * station; it stops once nobody is. Never throws, except to cancel.
     */
    suspend fun returnStationToTimeclock() {
        while (true) {
            try {
                returnStationOnce()
                return
            } catch (e: CancellationException) { throw e } catch (e: Exception) {
                Log.w(STATION_RETURN_LOG_TAG, "The idle Time Clock station couldn't sign the person out; trying again.", e)
            }
            val signedOutMeanwhile = withTimeoutOrNull(stationReturnRetryMs) { auth.state.first { it !is AuthState.Authed } } != null
            if (signedOutMeanwhile) return
            val stillStation = try {
                prefs.setupSelection.first()?.stationType == TIMECLOCK_STATION
            } catch (e: CancellationException) { throw e } catch (_: Exception) { true /* can't tell: keep trying */ }
            if (!stillStation) return
        }
    }

    /** One attempt of [returnStationToTimeclock]: touches held until it ends. */
    private suspend fun returnStationOnce() {
        _stationReturnsUnderWay.update { it + 1 }
        try {
            stationSignOut.withLock {
                if (auth.state.value !is AuthState.Authed) return
                signOutAtStation()
            }
        } finally {
            _stationReturnsUnderWay.update { it - 1 }
        }
    }

    /** A Time Clock station's sign-out with nobody left to decide: the fingerprint offer closed,
     *  its key fetched first when missing (one that can't be had keeps nobody signed in: Welcome
     *  waits for its key), then [logout], which throws when it fails. Run under [stationSignOut]. */
    private suspend fun signOutAtStation() {
        enrollOffer.close()          // no offer or Turn on while the sign-out runs
        try {
            if (station.credentials() == null) issueStationKey()
        } catch (e: CancellationException) { throw e } catch (_: Exception) { /* Welcome waits for its key */ }
        logout()
    }
}

/** How long a Time Clock station's failed idle return waits before it tries again. */
internal const val STATION_RETURN_RETRY_MS = 30_000L

val LocalAppContainer = staticCompositionLocalOf<AppContainer> { error("No AppContainer provided") }

/** The log tag of the sled scan path: the guard, sled barcodes and the external keyboard log. */
internal const val SLED_LOG_TAG = "SledScanGuard"

/** The tag of the one DataWedge line the container writes (its ENABLE_PLUGIN broadcast). */
internal const val DATAWEDGE_LOG_TAG = "DataWedge"

/** The tag of a signed-in Time Clock station's idle return (a sign-out that failed). */
internal const val STATION_RETURN_LOG_TAG = "StationSignedInReturn"
