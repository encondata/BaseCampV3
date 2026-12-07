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
 * [confirm] and then the same card held again.
 *
 * [owners] maps a lowercased badge to the name of the worker who has it.
 */
class NfcCardWriter(
    private val workerName: String,
    private val badgeUid: String,
    private val owners: Map<String, String>,
    nfc: NfcState,
    private val sound: (ScanSoundKind) -> Unit = {},
) {
    private val ui = MutableStateFlow(if (nfc == NfcState.ON) waiting() else nfcOff())
    val state: StateFlow<WriteUi> = ui.asStateFlow()

    /** The card the dialog asked to see again; set from CONFIRM until the write or a disarm. */
    private var armedId: String? = null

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
        val step = ui.value.step
        if (state == NfcState.ON) {
            if (step == WriteStep.NFC_OFF) ui.value = waiting()
        } else if (step != WriteStep.DONE && step != WriteStep.WRITING) {
            armedId = null
            ui.value = nfcOff()
        }
    }

    /** The user said yes to replacing what is on the card. */
    @Synchronized
    fun confirm() {
        if (ui.value.step != WriteStep.CONFIRM) return
        ui.value = WriteUi(WriteStep.HOLD_AGAIN, "Hold the same card to the phone again.")
    }

    /** A card was tapped. Ignored unless the dialog is waiting for one. */
    @Synchronized
    fun onCard(card: NfcCard) {
        val step = ui.value.step
        if (step != WriteStep.WAITING && step != WriteStep.HOLD_AGAIN) return
        if (step == WriteStep.HOLD_AGAIN) {
            if (card.id == armedId) return write(card)
            armedId = null
        }
        val content = card.content
        if (content is CardContent.Unsupported) {
            return fail("This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card.")
        }
        val text = (content as? CardContent.Text)?.value
        if (text != null && text.equals(badgeUid, ignoreCase = true)) {
            return done("This card is already $workerName's badge.")
        }
        if (!card.writable) return fail("This card is locked and can't be written.")
        if (card.capacity in 0 until BADGE_BYTES) return fail("This card is too small for a badge.")
        if (content is CardContent.Empty) return write(card)
        val owner = text?.let { owners[it.trim().lowercase()] }
        armedId = card.id
        val message = if (owner != null) {
            "This card is $owner's badge. Write $workerName's badge over it?"
        } else {
            "This card already has other data on it. Replace it with $workerName's badge?"
        }
        ui.value = WriteUi(WriteStep.CONFIRM, message)
    }

    private fun write(card: NfcCard) {
        armedId = null
        ui.value = WriteUi(WriteStep.WRITING, "Writing… hold the card still.")
        if (card.write(badgeMessage(badgeUid))) {
            done("Card written. Tapping it on the Time Clock now finds $workerName.")
        } else {
            fail("Couldn't write the card. Hold it still against the phone and try again.")
        }
    }

    private companion object {
        const val WAITING_TEXT = "Hold a blank NFC card to the back of the phone."
    }
}
