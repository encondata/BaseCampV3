package com.serversherpa.kiosk.input.nfc

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Reading a Type 2 tag's NDEF message from its pages: the read-back after a blank card's format. */
class Type2NdefTest {
    /** A 43-byte message, the size of a badge. */
    private val message = ByteArray(43) { (it + 1).toByte() }

    /** A card whose data area (page 4 on) holds [data], zeros after; records the pages read. */
    private class Card(data: List<Int>) {
        private val area = ByteArray(888).also { a -> data.forEachIndexed { i, b -> a[i] = b.toByte() } }
        val reads = mutableListOf<Int>()
        fun readPages(page: Int): ByteArray {
            reads += page
            val start = (page - 4) * 4
            return area.copyOfRange(start, start + 16)
        }
    }

    private fun bytes(vararg b: Int) = b.toList()
    private fun ByteArray.ints() = map { it.toInt() and 0xFF }

    @Test fun theMessageRightAtPageFour() {
        val card = Card(bytes(0x03, 43) + message.ints() + bytes(0xFE))
        assertArrayEquals(message, type2NdefMessage(card::readPages, 75))
        // 2 + 43 bytes: three reads of four pages each, from page 4.
        assertEquals(listOf(4, 8, 12), card.reads)
    }

    @Test fun nullPaddingAndControlTlvsBeforeTheMessageAreSkipped() {
        val lock = bytes(0x01, 0x03, 0xA0, 0x10, 0x44)
        val memory = bytes(0x02, 0x03, 0xAC, 0x10, 0x00)
        val card = Card(bytes(0x00, 0x00) + lock + memory + bytes(0x03, 43) + message.ints() + bytes(0xFE))
        assertArrayEquals(message, type2NdefMessage(card::readPages, 75))
    }

    @Test fun theThreeByteLengthForm() {
        val card = Card(bytes(0x03, 0xFF, 0x00, 43) + message.ints() + bytes(0xFE))
        assertArrayEquals(message, type2NdefMessage(card::readPages, 75))
    }

    @Test fun aFormattedCardWithNothingWrittenHoldsAnEmptyMessage() {
        val card = Card(bytes(0x03, 0x00, 0xFE))
        assertArrayEquals(ByteArray(0), type2NdefMessage(card::readPages, 75))
    }

    @Test fun aTerminatorBeforeAnyMessageIsNoMessage() {
        assertNull(type2NdefMessage(Card(bytes(0xFE, 0x03, 43) + message.ints())::readPages, 75))
    }

    @Test fun aMessageRunningPastTheLimitIsNoMessageAndIsNotRead() {
        val card = Card(bytes(0x03, 0xFF, 0x03, 0x00) + List(800) { 0x55 })
        assertNull(type2NdefMessage(card::readPages, 75))
        // Only the TLV's header was read.
        assertEquals(listOf(4), card.reads)
    }

    @Test fun aWalkThatNeverReachesAMessageStopsAtTheLimit() {
        // A blank data area: NULL TLVs all the way.
        val card = Card(emptyList())
        assertNull(type2NdefMessage(card::readPages, 75))
        assertEquals(listOf(4, 8, 12, 16, 20), card.reads)
    }
}
