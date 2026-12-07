package com.serversherpa.kiosk.input.nfc

import android.nfc.NdefMessage
import android.nfc.NdefRecord
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class BadgeCardTest {
    private val uuid = "6f1c2a3b-1111-4222-8333-444455556666"

    private fun textRecord(status: Int, vararg body: Byte): NdefRecord =
        NdefRecord(NdefRecord.TNF_WELL_KNOWN, NdefRecord.RTD_TEXT, ByteArray(0), byteArrayOf(status.toByte()) + body)

    @Test fun badgeMessageIsOneEnglishTextRecordInLowercase() {
        val message = badgeMessage("  6F1C2A3B-1111-4222-8333-444455556666-UPPER  ")
        assertEquals(1, message.records.size)
        val record = message.records[0]
        assertEquals(NdefRecord.TNF_WELL_KNOWN, record.tnf)
        assertArrayEquals(NdefRecord.RTD_TEXT, record.type)
        assertEquals("6f1c2a3b-1111-4222-8333-444455556666-upper", badgeText(message))
        assertEquals(0x02, record.payload[0].toInt())
        assertEquals("en", String(record.payload, 1, 2, Charsets.US_ASCII))
    }

    @Test fun noApplicationRecord() {
        val message = badgeMessage(uuid)
        assertFalse(message.records.any {
            it.tnf == NdefRecord.TNF_EXTERNAL_TYPE && String(it.type, Charsets.US_ASCII) == "android.com:pkg"
        })
    }

    @Test fun badgeTextReadsUtf16Text() {
        val body = "ab-12 ".toByteArray(Charsets.UTF_16BE)
        val record = textRecord(0x80 or 2, 'e'.code.toByte(), 'n'.code.toByte(), *body)
        assertEquals("ab-12", badgeText(NdefMessage(record)))
    }

    @Test fun badgeTextIsNullForMalformedOrMissingText() {
        assertNull(badgeText(NdefMessage(textRecord(0x3f, 'e'.code.toByte()))))
        assertNull(badgeText(NdefMessage(NdefRecord.createUri("https://example.com"))))
        assertNull(badgeText(null))
    }

    @Test fun cardContentClassifies() {
        assertEquals(CardContent.Empty, cardContent(null))
        val empty = NdefRecord(NdefRecord.TNF_EMPTY, ByteArray(0), ByteArray(0), ByteArray(0))
        assertEquals(CardContent.Empty, cardContent(NdefMessage(empty)))
        assertEquals(CardContent.Text(uuid), cardContent(badgeMessage(uuid)))
        assertEquals(CardContent.Other, cardContent(NdefMessage(NdefRecord.createUri("https://example.com"))))
        val both = NdefMessage(NdefRecord.createUri("https://example.com"), badgeMessage(uuid).records[0])
        assertEquals(CardContent.Text(uuid), cardContent(both))
    }

    @Test fun badgeBytesFitsAnNtag213() {
        assertTrue(BADGE_BYTES in 1..137)
    }

    @Test fun badgeBytesIsTheSizeOfAUuidBadge() {
        assertEquals(36, uuid.length)
        assertEquals(BADGE_BYTES, badgeMessage(uuid).byteArrayLength)
    }
}
