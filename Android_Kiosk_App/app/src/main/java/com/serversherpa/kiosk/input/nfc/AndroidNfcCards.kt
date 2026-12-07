package com.serversherpa.kiosk.input.nfc

import android.app.Activity
import android.app.Application
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.nfc.NdefMessage
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.nfc.tech.MifareUltralight
import android.nfc.tech.Ndef
import android.nfc.tech.NdefFormatable
import android.util.Log
import androidx.core.content.ContextCompat
import com.serversherpa.kiosk.core.nfc.CardContent
import com.serversherpa.kiosk.core.nfc.cardContent
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

private const val TAG = "NfcCards"

/** Reader mode's tag types; the platform's NFC sound is off (the screens play their own). */
private const val READER_FLAGS = NfcAdapter.FLAG_READER_NFC_A or NfcAdapter.FLAG_READER_NFC_B or
    NfcAdapter.FLAG_READER_NFC_F or NfcAdapter.FLAG_READER_NFC_V or NfcAdapter.FLAG_READER_NO_PLATFORM_SOUNDS

/**
 * Bytes a freshly formatted Type 2 tag may hold before the message: lock and memory control TLVs
 * (5 bytes each), NULL padding and the message TLV's own header (up to 4).
 */
private const val TLV_ROOM = 32

/**
 * The phone's own NFC adapter. No adapter: [NfcState.ABSENT] for good. Otherwise on or off from
 * Android's setting, read again by [refresh] and by a receiver for the adapter's state changes
 * (registered once, when this is built). Only maps Android's calls; nothing here decides anything.
 */
class AndroidNfcCards(app: Application) : NfcCards {
    private val adapter: NfcAdapter? = NfcAdapter.getDefaultAdapter(app)
    private val current = MutableStateFlow(read())
    override val state: StateFlow<NfcState> = current.asStateFlow()

    init {
        if (adapter != null) {
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(context: Context, intent: Intent) = refresh()
            }
            // Exported: ADAPTER_STATE_CHANGED comes from the NFC service (com.android.nfc, its own
            // uid), which a receiver that is not exported never hears (on API 33 and up only the
            // system and this app reach one; below, ContextCompat stands in with this app's
            // signature permission, which the NFC app does not hold). Without it, NFC switched from
            // the quick-settings tile goes unseen until the next resume. It is a protected broadcast
            // that only the system side can send, so exporting opens nothing (SledNudgeReceiver and
            // BluetoothLeClient do the same for the Bluetooth process).
            ContextCompat.registerReceiver(
                app, receiver, IntentFilter(NfcAdapter.ACTION_ADAPTER_STATE_CHANGED), ContextCompat.RECEIVER_EXPORTED,
            )
        }
    }

    private fun read(): NfcState = when {
        adapter == null -> NfcState.ABSENT
        adapter.isEnabled -> NfcState.ON
        else -> NfcState.OFF
    }

    override fun refresh() {
        current.value = read()
    }

    override fun start(activity: Activity, onCard: (NfcCard) -> Unit) {
        val nfc = adapter ?: return
        try {
            nfc.enableReaderMode(activity, NfcAdapter.ReaderCallback { tag -> onCard(AndroidNfcCard(tag)) }, READER_FLAGS, null)
        } catch (e: IllegalStateException) {
            Log.w(TAG, "Reader mode didn't start", e)
        } catch (e: UnsupportedOperationException) {
            Log.w(TAG, "Reader mode didn't start", e)
        }
    }

    override fun stop(activity: Activity) {
        val nfc = adapter ?: return
        try {
            nfc.disableReaderMode(activity)
        } catch (e: IllegalStateException) {
            Log.w(TAG, "Reader mode didn't stop", e)
        } catch (e: UnsupportedOperationException) {
            Log.w(TAG, "Reader mode didn't stop", e)
        }
    }
}

/** A tapped [Tag]: an NDEF card, a blank NTAG/Ultralight that can be formatted, or neither. */
private class AndroidNfcCard(private val tag: Tag) : NfcCard {
    override val id: String = tag.id.joinToString("") { "%02X".format(it) }
    override val content: CardContent
    override val writable: Boolean
    override val capacity: Int

    init {
        val ndef = Ndef.get(tag)
        when {
            ndef != null -> {
                content = cardContent(ndef.cachedNdefMessage)
                writable = ndef.isWritable
                capacity = ndef.maxSize
            }
            isBlankUltralight() -> {
                content = CardContent.Empty
                writable = true
                capacity = -1
            }
            else -> {
                content = CardContent.Unsupported
                writable = false
                capacity = 0
            }
        }
    }

    private fun isBlankUltralight() = NdefFormatable.get(tag) != null && MifareUltralight.get(tag) != null

    override fun write(message: NdefMessage): Boolean = try {
        val ndef = Ndef.get(tag)
        when {
            ndef != null -> ndef.use {
                it.connect()
                it.writeNdefMessage(message)
                sameBytes(it.ndefMessage, message)
            }
            isBlankUltralight() -> {
                NdefFormatable.get(tag).use {
                    it.connect()
                    it.format(message)
                }
                // A Tag keeps the technologies it was found with, so Ndef.get(tag) is still null
                // after the format (only a rediscovered Tag, a hidden API, gains Ndef): read the
                // message back from the card's pages instead.
                val expected = message.toByteArray()
                MifareUltralight.get(tag).use {
                    it.connect()
                    type2NdefMessage(it::readPages, expected.size + TLV_ROOM)?.contentEquals(expected) == true
                }
            }
            else -> false
        }
    } catch (e: Exception) {
        Log.w(TAG, "Card write failed", e)
        false
    }

    private fun sameBytes(read: NdefMessage?, written: NdefMessage) =
        read != null && read.toByteArray().contentEquals(written.toByteArray())
}
