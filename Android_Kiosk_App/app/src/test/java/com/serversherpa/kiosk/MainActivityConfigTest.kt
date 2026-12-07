package com.serversherpa.kiosk

import android.app.Activity
import android.app.Application
import android.content.ComponentName
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Looper
import android.os.SystemClock
import android.view.InputDevice
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.ViewRootForTest
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.core.view.WindowCompat
import androidx.test.core.app.ApplicationProvider
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import com.serversherpa.kiosk.core.rfid.RfidConnection
import com.serversherpa.kiosk.core.rfid.SLED_FLASH_HOLD_MS
import com.serversherpa.kiosk.core.rfid.TriggerEvent
import com.serversherpa.kiosk.ui.components.LocalSledScanGuard
import com.serversherpa.kiosk.ui.components.ScanInput
import com.serversherpa.kiosk.ui.flash.SLED_FLASH_TAG
import com.serversherpa.kiosk.ui.theme.StatusBarIcons
import com.serversherpa.kiosk.ui.theme.uiModeNightChanged
import java.time.Duration
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowInputDevice
import org.robolectric.shadows.ShadowLog
import org.robolectric.shadows.ShadowSystemClock
import org.robolectric.util.ReflectionHelpers

/**
 * The activity and manifest (spec tests 26, 29 and 30; ruling 15): every configuration change of
 * ruling 15 is handled in place (a burst survives a keyboard attaching or the phone turning),
 * edge-to-edge and the status-bar icons follow only a night-mode change, the vendor's
 * READ_EXTERNAL_STORAGE is gone, and every key goes on to the screen (each key down noted first for
 * a Time Clock station's return). Every activity a test here builds is destroyed before the test
 * ends ([closeEveryActivity], task H8).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = TestKioskApplication::class)
class MainActivityConfigTest {
    private val app = ApplicationProvider.getApplicationContext<Application>()

    private fun idle(ms: Long = 0) = shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(ms))

    /** Every activity a test here builds, for [closeEveryActivity]. */
    private val built = mutableListOf<ActivityController<*>>()

    /** Builds an activity for this test only: every test here builds its activities with this,
     *  never with `Robolectric.buildActivity` itself, so the end of the test destroys them. */
    private fun <A : Activity> build(type: Class<A>): ActivityController<A> = Robolectric.buildActivity(type).also { built += it }

    /**
     * Task H8: no activity outlives its test. Robolectric runs every test of a sandbox on one
     * main thread and clears its looper between tests, so a composition left running (a built
     * MainActivity runs the whole KioskApp) can post to the main looper after its test, lose
     * that post at the reset, and leave Compose's AndroidUiDispatcher.Main wedged for every later
     * Compose test in the sandbox ([aSledFlashShowingWhenATestEndsQueuesNothingAfterIt]).
     * Destroying an activity cancels its compositions, and the idle runs those cancellations
     * here, inside the test. The check fails a test that left an activity alive.
     */
    @After fun closeEveryActivity() {
        built.forEach { it.close() }
        built.clear()
        idle()
        val monitor = ActivityLifecycleMonitorRegistry.getInstance()
        val alive = Stage.values().filter { it != Stage.DESTROYED }.flatMap { monitor.getActivitiesInStage(it) }
        assertTrue("activities left alive at the end of the test (build them with build()): $alive", alive.isEmpty())
    }

    /** Whether a node tagged [tag] is in this activity's composition. Read from the activity's own
     *  roots: a compose rule would run the content on a test dispatcher, not on Compose's own. */
    private fun Activity.shows(tag: String): Boolean {
        fun roots(v: View): List<ViewRootForTest> = when (v) {
            is ViewRootForTest -> listOf(v)
            is ViewGroup -> (0 until v.childCount).flatMap { roots(v.getChildAt(it)) }
            else -> emptyList()
        }
        fun SemanticsNode.has(): Boolean = config.getOrNull(SemanticsProperties.TestTag) == tag || children.any { it.has() }
        return roots(window.decorView).any { it.semanticsOwner.unmergedRootSemanticsNode.has() }
    }

    /**
     * Task H8: nothing a built activity started runs after its test. A built MainActivity runs
     * the real KioskApp, whose sled flash holds for SLED_FLASH_HOLD_MS on the real clock (a
     * `delay` on Compose's AndroidUiDispatcher is timed by kotlinx's DefaultExecutor) and then
     * fades. Left alive past its test, that hold woke up during a later test and posted to the
     * main looper; Robolectric's reset between tests dropped the post, and Compose's
     * AndroidUiDispatcher.Main, whose "already scheduled" flags stayed set, never ran anything
     * again in that sandbox. Every later Compose test then waited out its 60 s idle timeout
     * (AppNotIdleException) and the full suite ran past its watchdog.
     */
    @Test fun aSledFlashShowingWhenATestEndsQueuesNothingAfterIt() {
        val activity = build(MainActivity::class.java).setup().get()
        val reader = (activity.application as TestKioskApplication).reader
        reader.setConnection(RfidConnection.Connected("Fake RFD40", 80)) // a new connection, ready: the green flash
        val deadline = System.currentTimeMillis() + 5_000
        while (!activity.shows(SLED_FLASH_TAG)) {
            assertTrue("the ready flash never showed", System.currentTimeMillis() < deadline)
            Thread.sleep(10)
            idle(20)
        }
        idle() // the flash's hold has started

        closeEveryActivity() // what the end of every test here runs
        val mainLooper = shadowOf(Looper.getMainLooper())
        assertTrue("work was left on the main thread at the end of the test", mainLooper.isIdle)
        Thread.sleep(SLED_FLASH_HOLD_MS + 500L) // past the hold, on the real clock
        assertTrue("the flash's hold queued work on the main thread after its test ended", mainLooper.isIdle)
    }

    @Test fun mainActivityHandlesEveryConfigChangeOfRuling15() {
        val info = app.packageManager.getActivityInfo(ComponentName(app, MainActivity::class.java), 0)
        val ruling15 = mapOf(
            "orientation" to ActivityInfo.CONFIG_ORIENTATION,
            "screenSize" to ActivityInfo.CONFIG_SCREEN_SIZE,
            "smallestScreenSize" to ActivityInfo.CONFIG_SMALLEST_SCREEN_SIZE,
            "screenLayout" to ActivityInfo.CONFIG_SCREEN_LAYOUT,
            "keyboard" to ActivityInfo.CONFIG_KEYBOARD,
            "keyboardHidden" to ActivityInfo.CONFIG_KEYBOARD_HIDDEN,
            "navigation" to ActivityInfo.CONFIG_NAVIGATION,
            "uiMode" to ActivityInfo.CONFIG_UI_MODE,
            "density" to ActivityInfo.CONFIG_DENSITY,
            "fontScale" to ActivityInfo.CONFIG_FONT_SCALE,
        )
        for ((name, bit) in ruling15) assertTrue(name, info.configChanges and bit == bit)
    }

    /** Hardware session 2026-11-11 (log audit Problem 3): started by `am start -n`, a later
     *  launcher tap stacked a second MainActivity in the same task, and with two copies on scan
     *  screens one scan could be handled twice. One activity, however it is launched. */
    @Test fun mainActivityIsSingleTask() {
        val info = app.packageManager.getActivityInfo(ComponentName(app, MainActivity::class.java), 0)
        assertEquals(ActivityInfo.LAUNCH_SINGLE_TASK, info.launchMode)
    }

    @Test fun theAppNoLongerRequestsReadExternalStorage() {
        @Suppress("DEPRECATION")
        val requested = app.packageManager.getPackageInfo(app.packageName, PackageManager.GET_PERMISSIONS).requestedPermissions!!.toList()
        // The merged manifest is the one read: the sled's permissions are there.
        assertTrue(requested.toString(), "android.permission.BLUETOOTH_CONNECT" in requested)
        assertFalse(requested.toString(), "android.permission.READ_EXTERNAL_STORAGE" in requested)
    }

    @Test fun edgeToEdgeRunsAgainOnlyOnANightModeChange() {
        val no = Configuration.UI_MODE_NIGHT_NO
        val yes = Configuration.UI_MODE_NIGHT_YES
        val normal = Configuration.UI_MODE_TYPE_NORMAL
        val desk = Configuration.UI_MODE_TYPE_DESK
        assertTrue(uiModeNightChanged(no or normal, yes or normal))
        assertTrue(uiModeNightChanged(yes or normal, no or normal))
        assertTrue(uiModeNightChanged(Configuration.UI_MODE_NIGHT_UNDEFINED, no))
        assertFalse(uiModeNightChanged(no or normal, no or normal))
        assertFalse(uiModeNightChanged(yes or normal, yes or desk))
        assertFalse(uiModeNightChanged(no or normal, no or desk))

        // On the activity: an orientation change re-applies nothing (an icon color set by hand
        // stays); a night-mode change does.
        val controller = build(MainActivity::class.java).setup()
        idle(500)
        val activity = controller.get()
        val insets = WindowCompat.getInsetsController(activity.window, activity.window.decorView)
        val screens = insets.isAppearanceLightStatusBars
        insets.isAppearanceLightStatusBars = !screens
        controller.configurationChange(Configuration(activity.resources.configuration).apply { orientation = Configuration.ORIENTATION_LANDSCAPE })
        idle(500)
        assertEquals(!screens, insets.isAppearanceLightStatusBars)
        val night = Configuration(activity.resources.configuration).apply {
            uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or
                (if (uiMode and Configuration.UI_MODE_NIGHT_MASK == yes) no else yes)
        }
        assertSame(activity, controller.configurationChange(night).get())
        idle(500)
        assertEquals(screens, insets.isAppearanceLightStatusBars)
    }

    @Test fun statusBarIconsReapplyAfterANightModeChange() {
        val activity = build(ComponentActivity::class.java).setup().get()
        val base = Configuration(activity.resources.configuration).apply {
            uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or Configuration.UI_MODE_NIGHT_NO
        }
        var config by mutableStateOf(base)
        activity.setContent { CompositionLocalProvider(LocalConfiguration provides config) { StatusBarIcons(darkIcons = true) } }
        idle(200)
        val insets = WindowCompat.getInsetsController(activity.window, activity.window.decorView)
        assertTrue(insets.isAppearanceLightStatusBars)

        // enableEdgeToEdge() resets the color behind the screen's back.
        insets.isAppearanceLightStatusBars = false
        config = Configuration(base).apply { orientation = Configuration.ORIENTATION_LANDSCAPE }
        idle(200)
        assertFalse("nothing re-applied without a night-mode change", insets.isAppearanceLightStatusBars)
        config = Configuration(base).apply {
            uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or Configuration.UI_MODE_NIGHT_YES
        }
        idle(200)
        assertTrue(insets.isAppearanceLightStatusBars)
    }

    @Test fun aConfigurationChangeMidBurstKeepsTheSession() = runBlocking<Unit> {
        val activityController = build(MainActivity::class.java).setup()
        val activity = activityController.get()
        val testApp = activity.application as TestKioskApplication
        val container = testApp.container
        val reader = testApp.reader
        reader.setConnection(RfidConnection.Connected("Fake RFD40", 80))
        container.rfid.arm()
        delay(300)
        reader.emitTrigger(TriggerEvent.PRESSED)
        withTimeout(5_000) { while (container.rfid.session.value == null) delay(20) }
        reader.emitTag("000000000000000000100348")
        withTimeout(5_000) { while (container.rfid.session.value?.tags.isNullOrEmpty()) delay(20) }

        val after = activityController.configurationChange(
            Configuration(activity.resources.configuration).apply {
                keyboard = Configuration.KEYBOARD_QWERTY
                orientation = Configuration.ORIENTATION_LANDSCAPE
            },
        )
        idle(200)
        delay(300)

        assertSame("the activity is kept, not recreated", activity, after.get())
        val session = container.rfid.session.value
        assertNotNull("the burst is still open", session)
        assertEquals(listOf("000000000000000000100348"), session!!.tags.map { it.epc })
        assertTrue(reader.inventoryRunning)
    }

    @Test fun dispatchKeyEventAlwaysPassesTheKeyOn() {
        val controller = build(MainActivity::class.java).setup()
        val activity = controller.get()
        val container = (activity.application as TestKioskApplication).container
        val sled = ShadowInputDevice.makeInputDeviceNamed("RFD4031")
        ReflectionHelpers.setField(sled, "mId", 7)
        ReflectionHelpers.setField(sled, "mIsExternal", true)
        ReflectionHelpers.setField(sled, "mVendorId", 1504)
        ReflectionHelpers.setField(sled, "mProductId", 6400)
        activity.inputDeviceFor = { if (it == 7) sled else null }
        var text = ""
        activity.setContent {
            CompositionLocalProvider(LocalAppContainer provides container, LocalSledScanGuard provides container.sledScanGuard) {
                var value by remember { mutableStateOf("") }
                ScanInput(value, { value = it; text = it }, onSubmit = {}, placeholder = "Scan")
            }
        }
        idle(500)
        ShadowLog.clear()

        fun key(action: Int, code: Int) = KeyEvent(0L, 0L, action, code, 0, 0, 7, 0, 0, InputDevice.SOURCE_KEYBOARD)
        assertTrue(activity.dispatchKeyEvent(key(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_A)))
        activity.dispatchKeyEvent(key(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_A))
        idle(100)
        assertEquals("a", text)
        fun sledLines() = ShadowLog.getLogsForTag("SledScanGuard").count { it.msg.contains("RFD4031") }
        assertEquals(1, sledLines())

        activity.dispatchKeyEvent(key(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_B))
        activity.dispatchKeyEvent(key(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_B))
        idle(100)
        assertEquals("ab", text)
        assertEquals(1, sledLines())
    }

    /** Every key down is noted for a signed-in Time Clock station's return, also with nothing
     *  focused (no screen sees such a key), and the key still goes on untouched. */
    @Test fun dispatchKeyEventNotesEveryKeyDownForTheStationReturn() {
        val controller = build(MainActivity::class.java).setup()
        val activity = controller.get()
        val container = (activity.application as TestKioskApplication).container
        activity.setContent { Text("Nothing here takes a key") }
        idle(500)

        fun key(action: Int) = KeyEvent(0L, 0L, action, KeyEvent.KEYCODE_A, 0, 0, 7, 0, 0, InputDevice.SOURCE_KEYBOARD)
        ShadowSystemClock.advanceBy(Duration.ofSeconds(5))
        val downAt = SystemClock.elapsedRealtime()
        assertFalse("nothing took the key, so it went on as it came", activity.dispatchKeyEvent(key(KeyEvent.ACTION_DOWN)))
        assertEquals(downAt, container.lastInput.value)
        ShadowSystemClock.advanceBy(Duration.ofSeconds(5))
        assertFalse(activity.dispatchKeyEvent(key(KeyEvent.ACTION_UP)))
        assertEquals("a key down counts, its release doesn't", downAt, container.lastInput.value)
    }
}
