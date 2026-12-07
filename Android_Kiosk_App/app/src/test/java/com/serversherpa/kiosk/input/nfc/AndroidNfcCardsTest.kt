package com.serversherpa.kiosk.input.nfc

import android.app.Activity
import android.app.Application
import android.content.Intent
import android.content.pm.PackageManager
import android.nfc.NdefMessage
import android.nfc.NdefRecord
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.os.Bundle
import android.os.Looper
import androidx.core.content.ContextCompat
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.Implements
import java.lang.reflect.Method
import java.lang.reflect.Proxy

/** The real adapter over Robolectric's NFC: the on/off receiver, and writing a card that is blank or NDEF-formatted. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], shadows = [RealTagTechnology::class])
class AndroidNfcCardsTest {
    private val app = ApplicationProvider.getApplicationContext<Application>()

    @Before fun nfcHardware() {
        shadowOf(app.packageManager).setSystemFeature(PackageManager.FEATURE_NFC, true)
    }

    private fun adapter(): NfcAdapter = checkNotNull(NfcAdapter.getDefaultAdapter(app))

    private fun registration() =
        shadowOf(app).registeredReceivers.single { it.intentFilter.hasAction(NfcAdapter.ACTION_ADAPTER_STATE_CHANGED) }

    /** NFC switched from the quick-settings tile: the NFC service (its own uid, not the system)
     *  sends the broadcast, which a receiver that is not exported never hears on API 33 and up. */
    @Test fun theStateReceiverIsExportedSoTheNfcServiceReachesIt() {
        AndroidNfcCards(app)
        val flags = registration().flags
        assertTrue("exported: $flags", flags and ContextCompat.RECEIVER_EXPORTED != 0)
        assertEquals("not marked not exported: $flags", 0, flags and ContextCompat.RECEIVER_NOT_EXPORTED)
    }

    /** Below API 33 (the MC2200 on API 30), ContextCompat would stand in for "not exported"
     *  with this app's own signature permission, which the NFC app does not hold. */
    @Test @Config(sdk = [30]) fun onApi30TheStateReceiverAsksNoPermissionOfTheSender() {
        AndroidNfcCards(app)
        assertNull(registration().broadcastPermission)
    }

    @Test fun theBroadcastKeepsTheStateCurrent() {
        shadowOf(adapter()).setEnabled(false)
        val cards = AndroidNfcCards(app)
        assertEquals(NfcState.OFF, cards.state.value)

        shadowOf(adapter()).setEnabled(true)
        app.sendBroadcast(Intent(NfcAdapter.ACTION_ADAPTER_STATE_CHANGED))
        shadowOf(Looper.getMainLooper()).idle()
        assertEquals(NfcState.ON, cards.state.value)

        shadowOf(adapter()).setEnabled(false)
        app.sendBroadcast(Intent(NfcAdapter.ACTION_ADAPTER_STATE_CHANGED))
        shadowOf(Looper.getMainLooper()).idle()
        assertEquals(NfcState.OFF, cards.state.value)
    }

    /** Taps [tag] in reader mode and returns the card the adapter made of it. */
    private fun tap(tag: Tag): NfcCard {
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        val cards = AndroidNfcCards(app)
        var card: NfcCard? = null
        cards.start(activity) { card = it }
        shadowOf(adapter()).dispatchTagDiscovered(tag)
        cards.stop(activity)
        return checkNotNull(card)
    }

    private val badge = NdefMessage(NdefRecord.createTextRecord("en", "3f2c9a4e-5b1d-4c7a-9e2f-8d6b0a1c4e7f"))

    /** The Tag keeps the technologies it was found with (no Ndef), so the read-back after the
     *  format has to come from the pages: a blank card written well reports written. */
    @Test fun aBlankUltralightIsFormattedWrittenAndReadBackFromItsPages() {
        val chip = BlankNtag()
        val card = tap(chip.tag)
        assertEquals(CardContent.Empty, card.content)
        assertTrue(card.writable)
        assertEquals(-1, card.capacity)

        assertTrue(card.write(badge))
        assertTrue(chip.formatted)
        assertTrue("the read-back went through the pages", chip.pagesRead)
    }

    @Test fun aBlankUltralightWhosePagesReadBackSomethingElseIsNotWritten() {
        val chip = BlankNtag(keepsWrites = false)
        assertFalse(tap(chip.tag).write(badge))
        assertTrue(chip.formatted)
    }

    /** A factory-blank NTAG213/215/216 comes NDEF-formatted (an empty NDEF message), so Android
     *  finds it as Ndef: empty, writable, its NDEF size. The write and the read-back go through Ndef. */
    @Test fun anNdefFormattedBlankIsEmptyWritableAndWrittenThroughNdef() {
        val chip = NdefNtag()
        val card = tap(chip.tag)
        assertEquals(CardContent.Empty, card.content)
        assertTrue(card.writable)
        assertEquals(137, card.capacity)

        assertTrue(card.write(badge))
        assertEquals(listOf(badge), chip.writes)
        assertTrue("the read-back went through Ndef", chip.reads > 0)
    }

    @Test fun anNdefCardThatReadsBackSomethingElseIsNotWritten() {
        val chip = NdefNtag(keepsWrites = false)
        assertFalse(tap(chip.tag).write(badge))
        assertEquals(1, chip.writes.size)
    }

    @Test fun anNdefCardHoldingABadgeIsReadAsThatBadge() {
        assertEquals(CardContent.Text("3f2c9a4e-5b1d-4c7a-9e2f-8d6b0a1c4e7f"), tap(NdefNtag(holding = badge).tag).content)
    }

    @Test fun aLockedNdefCardIsNotWritable() {
        assertFalse(tap(NdefNtag(locked = true).tag).writable)
    }
}

/**
 * An NDEF-formatted NTAG213 (NFC-A, MifareUltralight and Ndef, as a factory-blank one is found:
 * [holding] null is its empty NDEF message) behind a stand-in for Android's NFC service, the hidden
 * `INfcTag`. ndefWrite keeps the message (each is recorded in [writes]) and ndefRead answers it;
 * with [keepsWrites] false the card keeps what it held. [locked] marks it read-only.
 */
private class NdefNtag(
    private val holding: NdefMessage? = null,
    private val keepsWrites: Boolean = true,
    locked: Boolean = false,
) {
    private var held: NdefMessage? = holding
    val writes = mutableListOf<NdefMessage>()
    var reads = 0
        private set

    private val service: Any = Proxy.newProxyInstance(INFC_TAG.classLoader, arrayOf(INFC_TAG)) { proxy, method, args ->
        answer(proxy, method, args ?: emptyArray())
    }

    val tag: Tag = Tag::class.java
        .getConstructor(
            ByteArray::class.java, IntArray::class.java, Array<Bundle>::class.java,
            Int::class.javaPrimitiveType, Long::class.javaPrimitiveType, INFC_TAG,
        )
        .newInstance(
            byteArrayOf(0x04, 0x5A, 0x31, 0x22, 0x6B, 0x70, 0x11),
            intArrayOf(NFC_A, MIFARE_ULTRALIGHT, NDEF),
            arrayOf(
                Bundle().apply { putShort("sak", 0); putByteArray("atqa", byteArrayOf(0x44, 0x00)) },
                Bundle(),
                Bundle().apply {
                    holding?.let { putParcelable("ndefmsg", it) }
                    putInt("ndefmaxlength", 137)
                    putInt("ndefcardstate", if (locked) READ_ONLY else READ_WRITE)
                    putInt("ndeftype", TYPE_2)
                },
            ),
            1, 1L, service,
        )

    private fun answer(proxy: Any, method: Method, args: Array<out Any?>): Any? = when (method.name) {
        "isTagUpToDate", "isNdef", "isPresent" -> true
        "connect", "reconnect" -> SUCCESS
        "ndefWrite" -> {
            val message = args[1] as NdefMessage
            writes += message
            if (keepsWrites) held = message
            SUCCESS
        }
        "ndefRead" -> {
            reads++
            held
        }
        "equals" -> proxy === args[0]
        "hashCode" -> System.identityHashCode(proxy)
        "toString" -> "NdefNtag"
        else -> when (method.returnType) {
            Int::class.javaPrimitiveType -> SUCCESS
            Boolean::class.javaPrimitiveType -> false
            else -> null
        }
    }

    private companion object {
        val INFC_TAG: Class<*> = Class.forName("android.nfc.INfcTag")
        const val SUCCESS = 0

        // TagTechnology's codes and Ndef's extras (hidden).
        const val NFC_A = 1
        const val NDEF = 6
        const val MIFARE_ULTRALIGHT = 9
        const val READ_ONLY = 1
        const val READ_WRITE = 2
        const val TYPE_2 = 2
    }
}

/**
 * Robolectric's own shadow turns a tag technology's connect() and close() into no-ops, so none
 * ever counts as connected and format() or readPages() throw. This empty shadow replaces it and
 * lets Android's real code run, against [BlankNtag]'s stand-in service.
 */
@Implements(className = "android.nfc.tech.BasicTagTechnology")
class RealTagTechnology

/**
 * A blank NTAG213 (NFC-A, MifareUltralight and NdefFormatable; no Ndef, as found unformatted)
 * behind a stand-in for Android's NFC service, the hidden `INfcTag`, so the adapter's real write
 * runs end to end. Format and ndefWrite lay the message out as the chip holds it (page 4 on: 0x03,
 * length, message, 0xFE); READ (0x30) answers the 16 bytes from the page given. With [keepsWrites]
 * false, ndefWrite reports success but the pages keep the empty message the format left.
 */
private class BlankNtag(private val keepsWrites: Boolean = true) {
    private val memory = ByteArray(45 * 4)
    var formatted = false
        private set
    var pagesRead = false
        private set

    private val service: Any = Proxy.newProxyInstance(INFC_TAG.classLoader, arrayOf(INFC_TAG)) { proxy, method, args ->
        answer(proxy, method, args ?: emptyArray())
    }

    val tag: Tag = Tag::class.java
        .getConstructor(
            ByteArray::class.java, IntArray::class.java, Array<Bundle>::class.java,
            Int::class.javaPrimitiveType, Long::class.javaPrimitiveType, INFC_TAG,
        )
        .newInstance(
            byteArrayOf(0x04, 0x5A, 0x31, 0x22, 0x6B, 0x70, 0x10),
            intArrayOf(NFC_A, MIFARE_ULTRALIGHT, NDEF_FORMATABLE),
            arrayOf(
                Bundle().apply { putShort("sak", 0); putByteArray("atqa", byteArrayOf(0x44, 0x00)) },
                Bundle(),
                Bundle(),
            ),
            1, 1L, service,
        )

    private fun lay(message: ByteArray) {
        memory.fill(0, 16)
        (byteArrayOf(0x03, message.size.toByte()) + message + byteArrayOf(0xFE.toByte())).copyInto(memory, 16)
    }

    private fun read(page: Int): ByteArray {
        pagesRead = true
        return ByteArray(16) { memory[(page * 4 + it) % memory.size] }
    }

    private fun answer(proxy: Any, method: Method, args: Array<out Any?>): Any? = when (method.name) {
        "isTagUpToDate" -> true
        "connect", "reconnect" -> SUCCESS
        "formatNdef" -> {
            formatted = true
            lay(ByteArray(0))
            SUCCESS
        }
        "isNdef" -> formatted
        "ndefWrite" -> {
            if (keepsWrites) lay((args[1] as NdefMessage).toByteArray())
            SUCCESS
        }
        "transceive" -> {
            val command = args[1] as ByteArray
            check(command[0] == 0x30.toByte()) { "only READ is expected" }
            TRANSCEIVE_RESULT.getConstructor(Int::class.javaPrimitiveType, ByteArray::class.java)
                .newInstance(SUCCESS, read(command[1].toInt() and 0xFF))
        }
        "getMaxTransceiveLength" -> 253
        "equals" -> proxy === args[0]
        "hashCode" -> System.identityHashCode(proxy)
        "toString" -> "BlankNtag"
        else -> when (method.returnType) {
            Int::class.javaPrimitiveType -> SUCCESS
            Boolean::class.javaPrimitiveType -> false
            else -> null
        }
    }

    private companion object {
        val INFC_TAG: Class<*> = Class.forName("android.nfc.INfcTag")
        val TRANSCEIVE_RESULT: Class<*> = Class.forName("android.nfc.TransceiveResult")
        const val SUCCESS = 0

        // TagTechnology's codes (hidden).
        const val NFC_A = 1
        const val NDEF_FORMATABLE = 7
        const val MIFARE_ULTRALIGHT = 9
    }
}
