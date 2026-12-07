package com.serversherpa.kiosk.ui.screens.rolodex

import com.serversherpa.kiosk.input.nfc.BADGE_BYTES
import com.serversherpa.kiosk.input.nfc.CardContent
import com.serversherpa.kiosk.input.nfc.FakeNfcCard
import com.serversherpa.kiosk.input.nfc.NfcCard
import com.serversherpa.kiosk.input.nfc.NfcState
import com.serversherpa.kiosk.input.nfc.badgeMessage
import com.serversherpa.kiosk.ui.sound.ScanSoundKind
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import android.nfc.NdefMessage
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class NfcCardWriterTest {
    private val badge = "6f1c2a3b-1111-4222-8333-444455556666"
    private val otherBadge = "aaaaaaaa-1111-4222-8333-444455556666"
    private val sounds = mutableListOf<ScanSoundKind>()

    private fun writer(nfc: NfcState = NfcState.ON) = NfcCardWriter(
        workerName = "Ann Lee",
        badgeUid = badge,
        owners = mapOf(otherBadge to "Bob Ray"),
        nfc = nfc,
        sound = { sounds += it },
    )

    private val waitingText = "Hold a blank NFC card to the back of the phone."

    private fun NfcCardWriter.ui() = state.value

    @Test fun startsWaitingOrNfcOff() {
        assertEquals(WriteUi(WriteStep.WAITING, waitingText), writer().ui())
        assertEquals(WriteUi(WriteStep.NFC_OFF, "NFC is turned off on this phone."), writer(NfcState.OFF).ui())
        assertEquals(WriteStep.NFC_OFF, writer(NfcState.ABSENT).ui().step)
    }

    @Test fun blankCardIsWritten() {
        val w = writer()
        val card = FakeNfcCard()
        w.onCard(card)
        assertEquals(1, card.written.size)
        assertArrayEquals(badgeMessage(badge).toByteArray(), card.written[0].toByteArray())
        assertEquals(
            WriteUi(WriteStep.DONE, "Card written. Tapping it on the Time Clock now finds Ann Lee."),
            w.ui(),
        )
    }

    @Test fun blankFormatableCardWithUnknownCapacityIsWritten() {
        val w = writer()
        val card = FakeNfcCard(capacity = -1)
        w.onCard(card)
        assertEquals(1, card.written.size)
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun unsupportedCardIsAnError() {
        val w = writer()
        val card = FakeNfcCard(content = CardContent.Unsupported)
        w.onCard(card)
        assertEquals(
            WriteUi(
                WriteStep.WAITING,
                waitingText,
                "This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card.",
            ),
            w.ui(),
        )
        assertTrue(card.written.isEmpty())
    }

    @Test fun cardWithThisBadgeIsAlreadyDone() {
        val w = writer()
        val card = FakeNfcCard(content = CardContent.Text(badge.uppercase()))
        w.onCard(card)
        assertEquals(WriteUi(WriteStep.DONE, "This card is already Ann Lee's badge."), w.ui())
        assertTrue(card.written.isEmpty())
    }

    @Test fun lockedCardWithThisBadgeIsAlreadyDone() {
        val w = writer()
        w.onCard(FakeNfcCard(content = CardContent.Text(badge), writable = false))
        assertEquals(WriteStep.DONE, w.ui().step)
        assertEquals("This card is already Ann Lee's badge.", w.ui().text)
    }

    @Test fun lockedCardIsAnError() {
        val w = writer()
        val card = FakeNfcCard(writable = false)
        w.onCard(card)
        assertEquals(WriteStep.WAITING, w.ui().step)
        assertEquals("This card is locked and can't be written.", w.ui().error)
        assertTrue(card.written.isEmpty())
    }

    @Test fun tooSmallCardIsAnError() {
        val w = writer()
        val card = FakeNfcCard(capacity = BADGE_BYTES - 1)
        w.onCard(card)
        assertEquals("This card is too small for a badge.", w.ui().error)
        assertTrue(card.written.isEmpty())
        w.onCard(FakeNfcCard(capacity = BADGE_BYTES))
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun anotherWorkersCardAsksWithTheirName() {
        val w = writer()
        val card = FakeNfcCard(content = CardContent.Text(" " + otherBadge.uppercase() + " "))
        w.onCard(card)
        assertEquals(
            WriteUi(WriteStep.CONFIRM, "This card is Bob Ray's badge. Write Ann Lee's badge over it?"),
            w.ui(),
        )
        assertTrue(card.written.isEmpty())
    }

    @Test fun foreignDataAsks() {
        val expected = WriteUi(
            WriteStep.CONFIRM,
            "This card already has other data on it. Replace it with Ann Lee's badge?",
        )
        val a = writer()
        a.onCard(FakeNfcCard(content = CardContent.Other))
        assertEquals(expected, a.ui())
        val b = writer()
        b.onCard(FakeNfcCard(content = CardContent.Text("hello")))
        assertEquals(expected, b.ui())
    }

    @Test fun confirmThenSameCardWrites() {
        val w = writer()
        val card = FakeNfcCard(content = CardContent.Other)
        w.onCard(card)
        w.confirm()
        assertEquals(WriteUi(WriteStep.HOLD_AGAIN, "Hold the same card to the phone again."), w.ui())
        w.onCard(card)
        assertEquals(1, card.written.size)
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun confirmThenDifferentBlankCardIsWrittenAfterAFreshCheck() {
        val w = writer()
        w.onCard(FakeNfcCard(id = "04A1", content = CardContent.Other))
        w.confirm()
        val blank = FakeNfcCard(id = "04B2")
        w.onCard(blank)
        assertEquals(1, blank.written.size)
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun confirmThenDifferentForeignCardAsksAgain() {
        val w = writer()
        w.onCard(FakeNfcCard(id = "04A1", content = CardContent.Other))
        w.confirm()
        val second = FakeNfcCard(id = "04B2", content = CardContent.Text(otherBadge))
        w.onCard(second)
        assertEquals(WriteStep.CONFIRM, w.ui().step)
        assertTrue(w.ui().text.startsWith("This card is Bob Ray's badge."))
        assertTrue(second.written.isEmpty())
        w.confirm()
        w.onCard(second)
        assertEquals(1, second.written.size)
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun confirmThenDifferentBadCardIsAnError() {
        val w = writer()
        w.onCard(FakeNfcCard(id = "04A1", content = CardContent.Other))
        w.confirm()
        w.onCard(FakeNfcCard(id = "04B2", writable = false))
        assertEquals(WriteStep.WAITING, w.ui().step)
        assertEquals("This card is locked and can't be written.", w.ui().error)
    }

    @Test fun writeFailureStaysOpenWithTheError() {
        val w = writer()
        val card = FakeNfcCard(writeResult = false)
        w.onCard(card)
        assertEquals(
            WriteUi(
                WriteStep.WAITING,
                waitingText,
                "Couldn't write the card. Hold it still against the phone and try again.",
            ),
            w.ui(),
        )
        card.writeResult = true
        w.onCard(card)
        assertEquals(WriteStep.DONE, w.ui().step)
        assertNull(w.ui().error)
    }

    @Test fun tapsDuringConfirmAreIgnored() {
        val w = writer()
        w.onCard(FakeNfcCard(id = "04A1", content = CardContent.Other))
        val before = w.ui()
        val blank = FakeNfcCard(id = "04B2")
        w.onCard(blank)
        assertEquals(before, w.ui())
        assertTrue(blank.written.isEmpty())
    }

    @Test fun tapsAfterDoneAreIgnored() {
        val w = writer()
        w.onCard(FakeNfcCard())
        val done = w.ui()
        val blank = FakeNfcCard(id = "04B2")
        w.onCard(blank)
        assertEquals(done, w.ui())
        assertTrue(blank.written.isEmpty())
    }

    @Test fun confirmOutsideConfirmDoesNothing() {
        val w = writer()
        w.confirm()
        assertEquals(WriteStep.WAITING, w.ui().step)
    }

    @Test fun nfcOffAndBackOn() {
        val w = writer()
        w.onNfc(NfcState.OFF)
        assertEquals(WriteStep.NFC_OFF, w.ui().step)
        w.onCard(FakeNfcCard())
        assertEquals(WriteStep.NFC_OFF, w.ui().step)
        w.onNfc(NfcState.ON)
        assertEquals(WriteUi(WriteStep.WAITING, waitingText), w.ui())
    }

    @Test fun nfcOffDuringConfirmDisarms() {
        val w = writer()
        val card = FakeNfcCard(content = CardContent.Other)
        w.onCard(card)
        w.onNfc(NfcState.OFF)
        assertEquals(WriteStep.NFC_OFF, w.ui().step)
        w.onNfc(NfcState.ON)
        assertEquals(WriteStep.WAITING, w.ui().step)
        w.onCard(card)
        assertEquals(WriteStep.CONFIRM, w.ui().step)
        w.confirm()
        w.onNfc(NfcState.ABSENT)
        assertEquals(WriteStep.NFC_OFF, w.ui().step)
    }

    @Test fun nfcOffAfterDoneStaysDone() {
        val w = writer()
        w.onCard(FakeNfcCard())
        w.onNfc(NfcState.OFF)
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun nextDecisionClearsTheError() {
        val w = writer()
        w.onCard(FakeNfcCard(writable = false))
        w.onCard(FakeNfcCard(content = CardContent.Other))
        assertNull(w.ui().error)
    }

    @Test fun soundsPlayed() {
        var w = writer()
        w.onCard(FakeNfcCard())
        assertEquals(listOf(ScanSoundKind.GOOD), sounds)
        sounds.clear()
        w = writer()
        w.onCard(FakeNfcCard(content = CardContent.Text(badge)))
        assertEquals(listOf(ScanSoundKind.GOOD), sounds)
        sounds.clear()
        w = writer()
        w.onCard(FakeNfcCard(content = CardContent.Unsupported))
        w.onCard(FakeNfcCard(writable = false))
        w.onCard(FakeNfcCard(capacity = 10))
        w.onCard(FakeNfcCard(writeResult = false))
        assertEquals(List(4) { ScanSoundKind.NOT_FOUND }, sounds)
        sounds.clear()
        w = writer()
        w.onCard(FakeNfcCard(content = CardContent.Other))
        assertTrue(sounds.isEmpty())
    }

    /** A blank card whose write() runs [onWrite] first and then answers true. */
    private fun cardWriting(onWrite: () -> Unit) = object : NfcCard {
        override val id = "04A1"
        override val content: CardContent = CardContent.Empty
        override val writable = true
        override val capacity = 137
        override fun write(message: NdefMessage): Boolean {
            onWrite()
            return true
        }
    }

    @Test fun unsupportedCardIsCheckedBeforeLockedAndSize() {
        val w = writer()
        w.onCard(FakeNfcCard(content = CardContent.Unsupported, writable = false, capacity = 0))
        assertEquals(
            "This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card.",
            w.ui().error,
        )
    }

    @Test fun writerBadgeIsNormalizedOnce() {
        val w = NfcCardWriter("Ann Lee", " AB-12 ", emptyMap(), NfcState.ON, { sounds += it })
        w.onCard(FakeNfcCard(content = CardContent.Text("ab-12")))
        assertEquals(WriteUi(WriteStep.DONE, "This card is already Ann Lee's badge."), w.ui())
    }

    @Test fun writingStepShowsItsTextAndIgnoresNfcOff() {
        val w = writer()
        var seen: WriteUi? = null
        w.onCard(cardWriting {
            seen = w.state.value
            w.onNfc(NfcState.OFF)
        })
        assertEquals(WriteUi(WriteStep.WRITING, "Writing\u2026 hold the card still."), seen)
        assertEquals(WriteStep.DONE, w.ui().step)
    }

    @Test fun aTapDuringWritingIsIgnored() {
        val w = writer()
        val other = FakeNfcCard(id = "OTHER")
        w.onCard(cardWriting { w.onCard(other) })
        assertTrue(other.written.isEmpty())
        assertEquals(WriteStep.DONE, w.ui().step)
        assertEquals(listOf(ScanSoundKind.GOOD), sounds)
    }

    @Test fun aWriteOnAnotherThreadDoesNotBlockOnNfc() {
        val w = writer()
        val inWrite = CountDownLatch(1)
        val release = CountDownLatch(1)
        val t = Thread { w.onCard(cardWriting { inWrite.countDown(); release.await(10, TimeUnit.SECONDS) }) }
        t.start()
        assertTrue(inWrite.await(10, TimeUnit.SECONDS))
        val nfc = Thread { w.onNfc(NfcState.OFF) }
        nfc.start()
        nfc.join(2000)
        val returned = !nfc.isAlive
        release.countDown()
        t.join(10000)
        assertTrue("onNfc blocked on the write", returned)
        assertEquals(WriteStep.DONE, w.ui().step)
    }
}
