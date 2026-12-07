package com.serversherpa.kiosk.input.nfc

import android.app.Activity
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner

/**
 * Holds the phone's NFC in reader mode while this is composed, the screen is resumed and NFC is
 * on, so a card tapped here reaches [onCard] (on the NFC binder thread) and never another app.
 * NFC's state is read again on every `ON_RESUME` (the user may have turned it on in Android's
 * settings). Reader mode stops on `ON_PAUSE`, when NFC goes off, and when this leaves the screen.
 * Does nothing without an activity (a preview).
 */
@Composable
fun NfcReaderEffect(cards: NfcCards, onCard: (NfcCard) -> Unit) {
    val activity = LocalActivity.current ?: return
    val lifecycleOwner = LocalLifecycleOwner.current
    val latestOnCard by rememberUpdatedState(onCard)
    val reader = remember(cards, activity, lifecycleOwner) {
        ReaderSwitch(cards, activity, lifecycleOwner.lifecycle) { latestOnCard(it) }
    }
    DisposableEffect(reader) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) cards.refresh()
            if (event == Lifecycle.Event.ON_RESUME || event == Lifecycle.Event.ON_PAUSE) reader.sync()
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            reader.release()
        }
    }
    LaunchedEffect(reader) { cards.state.collect { reader.sync() } }
}

/** Starts and stops reader mode to match the screen and NFC's state. Main thread only. */
private class ReaderSwitch(
    private val cards: NfcCards,
    private val activity: Activity,
    private val lifecycle: Lifecycle,
    private val onCard: (NfcCard) -> Unit,
) {
    private var reading = false

    fun sync() {
        val wanted = lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) && cards.state.value == NfcState.ON
        if (wanted == reading) return
        reading = wanted
        if (wanted) cards.start(activity, onCard) else cards.stop(activity)
    }

    fun release() {
        if (!reading) return
        reading = false
        cards.stop(activity)
    }
}
