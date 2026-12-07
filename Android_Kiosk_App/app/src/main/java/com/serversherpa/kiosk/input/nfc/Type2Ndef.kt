package com.serversherpa.kiosk.input.nfc

/** A Type 2 tag's data area starts at page 4; pages 0-3 hold the UID, lock bytes and capability container. */
private const val DATA_PAGE = 4
private const val NULL_TLV = 0x00
private const val NDEF_TLV = 0x03
private const val TERMINATOR_TLV = 0xFE

/**
 * The NDEF message bytes on a Type 2 tag (NTAG, Ultralight), read straight from its pages. The
 * data area, from page 4 on, is walked TLV by TLV (NULL padding, lock and memory control TLVs
 * skipped) to the NDEF Message TLV (0x03), whose value is returned. Null when a terminator (0xFE)
 * comes first or the walk would run past the first [maxBytes] bytes of the data area, so a damaged
 * card never sends the reads round its memory.
 *
 * [readPages] is `MifareUltralight.readPages`: the 16 bytes (4 pages) from the page given.
 */
internal fun type2NdefMessage(readPages: (Int) -> ByteArray, maxBytes: Int): ByteArray? {
    var area = ByteArray(0)
    fun at(index: Int): Int? {
        if (index >= maxBytes) return null
        while (area.size <= index) {
            val pages = readPages(DATA_PAGE + area.size / 4)
            if (pages.isEmpty()) return null
            area += pages
        }
        return area[index].toInt() and 0xFF
    }

    var i = 0
    while (true) {
        val type = at(i++) ?: return null
        if (type == NULL_TLV) continue
        if (type == TERMINATOR_TLV) return null
        var length = at(i++) ?: return null
        if (length == 0xFF) length = ((at(i++) ?: return null) shl 8) or (at(i++) ?: return null)
        if (type == NDEF_TLV) {
            val end = i + length
            if (end > maxBytes || (length > 0 && at(end - 1) == null)) return null
            return area.copyOfRange(i, end)
        }
        i += length
    }
}
