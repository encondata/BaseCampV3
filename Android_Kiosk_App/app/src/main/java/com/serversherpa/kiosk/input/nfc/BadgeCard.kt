package com.serversherpa.kiosk.input.nfc

import android.nfc.NdefMessage
import android.nfc.NdefRecord

/** What an NFC card holds, as far as the Time Clock cares. */
sealed interface CardContent {
    /** Nothing written on the card. */
    data object Empty : CardContent

    /** A Text record; [value] is its trimmed text. */
    data class Text(val value: String) : CardContent

    /** Something else is written on the card. */
    data object Other : CardContent

    /** The card's technology cannot be read or written by this app. */
    data object Unsupported : CardContent
}

/** Bytes a badge needs on a card: Text record header 4 + status 1 + "en" 2 + a 36-character UUID. */
const val BADGE_BYTES = 43

/** The card message for a badge: one English UTF-8 Text record, the UUID trimmed and lowercased. */
fun badgeMessage(badgeUid: String): NdefMessage =
    NdefMessage(NdefRecord.createTextRecord("en", badgeUid.trim().lowercase()))

private fun textOf(record: NdefRecord): String? {
    if (record.tnf != NdefRecord.TNF_WELL_KNOWN || !record.type.contentEquals(NdefRecord.RTD_TEXT)) return null
    val payload = record.payload
    if (payload.isEmpty()) return null
    val status = payload[0].toInt()
    val languageLength = status and 0x3f
    if (1 + languageLength > payload.size) return null
    val charset = if (status and 0x80 != 0) Charsets.UTF_16 else Charsets.UTF_8
    return String(payload, 1 + languageLength, payload.size - 1 - languageLength, charset).trim()
}

/** The first Text record's text, trimmed. Null when there is none or it is malformed. */
fun badgeText(message: NdefMessage?): String? =
    message?.records?.firstNotNullOfOrNull { textOf(it) }

/** Classifies a card's cached message: no message or only empty records, a Text record, or something else. */
fun cardContent(message: NdefMessage?): CardContent {
    val records = message?.records
    if (records == null || records.all { it.tnf == NdefRecord.TNF_EMPTY }) return CardContent.Empty
    return badgeText(message)?.let { CardContent.Text(it) } ?: CardContent.Other
}
