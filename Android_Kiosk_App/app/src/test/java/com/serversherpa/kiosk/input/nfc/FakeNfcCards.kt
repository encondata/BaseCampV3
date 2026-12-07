package com.serversherpa.kiosk.input.nfc

import android.app.Activity
import android.nfc.NdefMessage
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** An [NfcCards] for tests: no NFC ([NfcState.ABSENT]) unless told otherwise. Counts each call;
 *  [tap] hands a card to the callback reader mode was started with. */
class FakeNfcCards(initial: NfcState = NfcState.ABSENT) : NfcCards {
    private val current = MutableStateFlow(initial)
    override val state: StateFlow<NfcState> = current.asStateFlow()

    /** The callback reader mode was started with; null while it is off. A test may keep it to hand a card in late, as the NFC thread can. */
    @Volatile var onCard: ((NfcCard) -> Unit)? = null
        private set
    @Volatile var starts = 0
        private set
    @Volatile var stops = 0
        private set
    @Volatile var refreshes = 0

    /** Reader mode is on: started and not stopped since. */
    val reading: Boolean get() = onCard != null

    /** NFC turned on or off, as in Android's settings. */
    fun set(state: NfcState) {
        current.value = state
    }

    /** A card held to the phone: the callback runs on the calling thread. Throws when not reading. */
    fun tap(card: NfcCard) {
        val callback = checkNotNull(onCard) { "Tapped a card while reader mode is off" }
        callback(card)
    }

    override fun refresh() {
        refreshes++
    }

    override fun start(activity: Activity, onCard: (NfcCard) -> Unit) {
        starts++
        this.onCard = onCard
    }

    override fun stop(activity: Activity) {
        stops++
        onCard = null
    }
}

/** A card for [FakeNfcCards.tap]: a blank NTAG213 (137 NDEF bytes) unless told otherwise.
 *  Every write is recorded, whatever [writeResult] answers. */
class FakeNfcCard(
    override val id: String = "04A1",
    override val content: CardContent = CardContent.Empty,
    override val writable: Boolean = true,
    override val capacity: Int = 137,
    var writeResult: Boolean = true,
) : NfcCard {
    val written: MutableList<NdefMessage> = CopyOnWriteArrayList()

    override fun write(message: NdefMessage): Boolean {
        written += message
        return writeResult
    }
}
