package com.serversherpa.kiosk.input.nfc

import android.app.Activity
import android.nfc.NdefMessage
import com.serversherpa.kiosk.core.nfc.CardContent
import kotlinx.coroutines.flow.StateFlow

/** The phone's NFC: none at all, turned off in Android's settings, or on. */
enum class NfcState { ABSENT, OFF, ON }

/** A card held to the phone, as read when it was tapped. */
interface NfcCard {
    /** The card's hardware UID, uppercase hex. */
    val id: String
    val content: CardContent
    val writable: Boolean
    /** The most NDEF bytes the card holds; -1 when unknown (a blank NTAG not yet formatted). */
    val capacity: Int

    /** Writes [message] and reads it back. Blocking. True only when written and read back byte-equal. */
    fun write(message: NdefMessage): Boolean
}

/** The phone's NFC reader, behind an interface so tests use a fake. */
interface NfcCards {
    val state: StateFlow<NfcState>

    /** Reads whether NFC is on again (the app came back from Android's settings, say). */
    fun refresh()

    /** Holds NFC in reader mode for [activity]; each card tapped goes to [onCard], on the NFC binder thread. */
    fun start(activity: Activity, onCard: (NfcCard) -> Unit)

    /** Gives NFC back to the system for [activity]. */
    fun stop(activity: Activity)
}
