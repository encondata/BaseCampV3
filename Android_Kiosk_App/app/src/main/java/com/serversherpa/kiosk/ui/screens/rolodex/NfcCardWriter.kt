package com.serversherpa.kiosk.ui.screens.rolodex

import com.serversherpa.kiosk.input.nfc.BADGE_BYTES
import com.serversherpa.kiosk.input.nfc.CardContent
import com.serversherpa.kiosk.input.nfc.NfcCard
import com.serversherpa.kiosk.input.nfc.NfcState
import com.serversherpa.kiosk.input.nfc.badgeMessage
import com.serversherpa.kiosk.ui.sound.ScanSoundKind
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Where the write-a-badge-card dialog is. */
enum class WriteStep { NFC_OFF, WAITING, CONFIRM, HOLD_AGAIN, WRITING, DONE }

/** What the dialog shows: the step, its message, and the reason the last card was refused, if any. */
data class WriteUi(val step: WriteStep, val text: String, val error: String? = null)

/**
 * Writes a worker's badge onto an NFC card. Cards arrive through [onCard] on the NFC binder
 * thread, which may block on the write. Replacing anything already on a card takes a
 * [confirm] and then the same card held again. Once the dialog has gone, [close] stops it for good.
 *
 * [owners] maps a lowercased badge to the name of the worker who has it.
 */
class NfcCardWriter(
    private val workerName: String,
    badgeUid: String,
    private val owners: Map<String, String>,
    nfc: NfcState,
    private val sound: (ScanSoundKind) -> Unit = {},
) {
    /** The one spelling of the badge used for comparing and writing. */
    private val badge = badgeUid.trim().lowercase()

    private val ui = MutableStateFlow(if (nfc == NfcState.ON) waiting() else nfcOff())
    val state: StateFlow<WriteUi> = ui.asStateFlow()

    /** The card the dialog asked to see again; set from CONFIRM until the write or a disarm. */
    private var armedId: String? = null

    /** Counts writes; a finished write only applies if it is still the current one. */
    private var writeToken = 0

    /** NFC as [onNfc] last heard it, even while a write runs: a write that fails with NFC off ends on NFC_OFF. */
    private var nfcState = nfc

    /** The dialog has gone ([close]): no card is taken, and a write still running changes nothing. */
    private var closed = false

    private fun waiting(error: String? = null) = WriteUi(WriteStep.WAITING, WAITING_TEXT, error)

    private fun nfcOff() = WriteUi(WriteStep.NFC_OFF, "NFC is turned off on this phone.")

    private fun done(text: String) {
        ui.value = WriteUi(WriteStep.DONE, text)
        sound(ScanSoundKind.GOOD)
    }

    private fun fail(error: String) {
        ui.value = waiting(error)
        sound(ScanSoundKind.NOT_FOUND)
    }

    /** NFC changed in Android's settings. Turning it off disarms; turning it on resumes waiting. */
    @Synchronized
    fun onNfc(state: NfcState) {
        nfcState = state
        if (closed) return
        val step = ui.value.step
        if (state == NfcState.ON) {
            if (step == WriteStep.NFC_OFF) ui.value = waiting()
        } else if (step != WriteStep.DONE && step != WriteStep.WRITING) {
            armedId = null
            ui.value = nfcOff()
        }
    }

    /**
     * The dialog closed (Cancel, Done, Back, another worker). A card the NFC thread hands in after
     * this is not written; a write already under way ends on the card, but its result changes
     * nothing and plays no sound.
     */
    @Synchronized
    fun close() {
        closed = true
        armedId = null
    }

    /** The user said yes to replacing what is on the card. */
    @Synchronized
    fun confirm() {
        if (closed || ui.value.step != WriteStep.CONFIRM) return
        ui.value = WriteUi(WriteStep.HOLD_AGAIN, "Hold the same card to the phone again.")
    }

    /** A card was tapped. Ignored unless the dialog is waiting for one. The write itself runs outside the lock. */
    fun onCard(card: NfcCard) {
        val token = synchronized(this) { decide(card) } ?: return
        val ok = card.write(badgeMessage(badge))
        synchronized(this) {
            if (closed || ui.value.step != WriteStep.WRITING || writeToken != token) return
            when {
                ok -> done("Card written. Tapping it on the Time Clock now finds $workerName.")
                // NFC went off during the write (onNfc leaves WRITING alone): say so, not why the write failed.
                nfcState != NfcState.ON -> {
                    ui.value = nfcOff()
                    sound(ScanSoundKind.NOT_FOUND)
                }
                else -> fail("Couldn't write the card. Hold it still against the phone and try again.")
            }
        }
    }

    /** Under the lock: moves the dialog on. Returns a write token when the card is to be written now. */
    private fun decide(card: NfcCard): Int? {
        if (closed) return null
        val step = ui.value.step
        if (step != WriteStep.WAITING && step != WriteStep.HOLD_AGAIN) return null
        if (step == WriteStep.HOLD_AGAIN) {
            if (card.id == armedId) return startWrite()
            armedId = null
        }
        val content = card.content
        if (content is CardContent.Unsupported) {
            fail("This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card.")
            return null
        }
        val text = (content as? CardContent.Text)?.value
        if (text != null && text.trim().lowercase() == badge) {
            done("This card is already $workerName's badge.")
            return null
        }
        if (!card.writable) {
            fail("This card is locked and can't be written.")
            return null
        }
        if (card.capacity in 0 until BADGE_BYTES) {
            fail("This card is too small for a badge.")
            return null
        }
        if (content is CardContent.Empty) return startWrite()
        val owner = text?.let { owners[it.trim().lowercase()] }
        armedId = card.id
        val message = if (owner != null) {
            "This card is $owner's badge. Write $workerName's badge over it?"
        } else {
            "This card already has other data on it. Replace it with $workerName's badge?"
        }
        ui.value = WriteUi(WriteStep.CONFIRM, message)
        return null
    }

    private fun startWrite(): Int {
        armedId = null
        ui.value = WriteUi(WriteStep.WRITING, "Writing\u2026 hold the card still.")
        return ++writeToken
    }

    private companion object {
        const val WAITING_TEXT = "Hold a blank NFC card to the back of the phone."
    }
}
