package com.serversherpa.kiosk.data.auth

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.stringPreferencesKey
import com.serversherpa.kiosk.core.ApiError
import com.serversherpa.kiosk.core.model.BiometricChallengeOut
import com.serversherpa.kiosk.core.model.BiometricEnrollOut
import com.serversherpa.kiosk.core.model.KioskMove
import com.serversherpa.kiosk.core.model.KioskSetupSelection
import com.serversherpa.kiosk.data.FakeKioskApi
import com.serversherpa.kiosk.data.FakeRefresher
import com.serversherpa.kiosk.data.fakeSession
import com.serversherpa.kiosk.data.identity.Identity
import com.serversherpa.kiosk.data.prefs.BiometricEnrollment
import com.serversherpa.kiosk.data.prefs.KioskPrefs
import java.io.File
import java.io.IOException
import java.security.MessageDigest
import java.security.Signature
import java.util.Base64
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.async
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class BiometricSignInTest {
    @get:Rule val tmp = TemporaryFolder()

    private val ok = BiometricPrompter { it }
    private val cancel = BiometricPrompter { null }

    private class Rig(
        val api: FakeKioskApi,
        val keys: FakeBiometricKeys,
        val prefs: KioskPrefs,
        val auth: KioskAuth,
        val refresher: FakeRefresher,
        val bio: BiometricSignIn,
        var stationKey: Boolean,
        var stationKeyError: Exception? = null,
        /** While true, every read of the store throws once a setup is stored (KioskPrefs reads all
         *  go through it); writes still work. */
        var setupUnreadable: Boolean = false,
    ) {
        suspend fun serial() = prefs.serial.first()!!
    }

    private var stores = 0

    private fun TestScope.rig(scope: CoroutineScope = backgroundScope): Rig {
        val api = FakeKioskApi().apply {
            loginResult = { fakeSession() }
            moveLoginResult = { fakeSession(kioskMove = KioskMove("m1", "Move")) }
        }
        val keys = FakeBiometricKeys()
        val store = PreferenceDataStoreFactory.create(scope = scope) { File(tmp.root, "bio-${stores++}.preferences_pb") }
        lateinit var r: Rig
        val setupKey = stringPreferencesKey("ss.kiosk.setup")
        val prefs = KioskPrefs(object : DataStore<Preferences> by store {
            override val data = store.data.map { p ->
                if (r.setupUnreadable && p.contains(setupKey)) throw IOException("setup unreadable")
                p
            }
        })
        val identity = Identity(prefs)
        val refresher = FakeRefresher()
        val auth = KioskAuth(api, refresher, identity, scope)
        val bio = BiometricSignIn(api, auth, keys, prefs, identity, stationKeyPresent = { r.stationKeyError?.let { throw it }; r.stationKey })
        r = Rig(api, keys, prefs, auth, refresher, bio, stationKey = false)
        return r
    }

    private fun card(keyId: String = "key-1", challenge: String = "chal.lenge.1", expired: Boolean = false) =
        BiometricChallengeOut(keyId, challenge, "Tina T", "https://photos/p1.jpg", expired)

    /** A password sign-in and an enrollment, then signed out, as the next launch finds it. */
    private suspend fun Rig.enrolledAndSignedOut() {
        auth.login("tina@example.com", "pw")
        assertEquals(EnrollOutcome.Enrolled, bio.enroll(BiometricPrompter { it }))
        auth.logout()
        api.calls.clear()
    }

    private fun sha256(s: String) = MessageDigest.getInstance("SHA-256").digest(s.toByteArray(Charsets.UTF_8))

    // ── enroll ──────────────────────────────────────────────────────

    @Test fun enrollSendsChainAndStoresKeyId() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        assertTrue(r.bio.offerEnroll())
        assertEquals(EnrollOutcome.Enrolled, r.bio.enroll(ok))
        // The attestation challenge is the SHA-256 of the nonce's UTF-8 bytes, not the nonce.
        assertArrayEquals(sha256("nonce-1"), r.keys.challenges.single())
        val (serial, nonce, chain) = r.api.bioEnrolls.single()
        assertEquals(r.serial(), serial)
        assertEquals("nonce-1", nonce)
        assertEquals(r.keys.chain.map { Base64.getEncoder().encodeToString(it) }, chain)
        assertEquals(BiometricEnrollment("key-1", "p1", "tina@example.com"), r.prefs.biometric.first())
        assertEquals(BiometricEnrollment("key-1", "p1", "tina@example.com"), r.bio.enrollment.first())
        assertTrue(r.keys.hasKey)
    }

    @Test fun enrollTakesAFreshNonceAndProvesTheKeyBehindThePrompt() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        var prompted = 0
        assertEquals(EnrollOutcome.Enrolled, r.bio.enroll { s -> prompted++; s })
        assertEquals(1, prompted)
        assertEquals(listOf("login", "bioEnrollChallenge", "bioEnroll"), r.api.calls)
    }

    @Test fun canceledEnrollPromptLeavesNoKey() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        assertEquals(EnrollOutcome.Canceled, r.bio.enroll(cancel))
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
        assertTrue(r.api.bioEnrolls.isEmpty())
    }

    @Test fun attestationRefusedIsUnsupportedAndLeavesNoKey() = runTest {
        for (code in listOf("attestation_failed", "not_personal_device")) {
            val r = rig()
            r.auth.login("tina@example.com", "pw")
            r.api.bioEnrollResult = { _, _, _ -> throw ApiError(if (code == "attestation_failed") 422 else 403, code) }
            assertEquals(code, EnrollOutcome.Unsupported, r.bio.enroll(ok))
            assertFalse(code, r.keys.hasKey)
            assertNull(code, r.prefs.biometric.first())
        }
    }

    @Test fun enrollOtherFailuresAreFailedWithAMessage() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.api.bioEnrollResult = { _, _, _ -> throw ApiError(403, "enroll_window_closed") }
        val out = r.bio.enroll(ok)
        assertTrue(out is EnrollOutcome.Failed)
        assertTrue((out as EnrollOutcome.Failed).message.isNotBlank())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun enrollWhereTheKeystoreFailsIsUnsupported() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.keys.createError = java.security.ProviderException("no keymint")
        assertEquals(EnrollOutcome.Unsupported, r.bio.enroll(ok))
        assertTrue(r.api.bioEnrolls.isEmpty())
        assertNull(r.prefs.biometric.first())
    }

    // ── who is offered ──────────────────────────────────────────────

    @Test fun moveSessionNeverOffersEnroll() = runTest {
        val r = rig()
        r.auth.loginWithMovePassword("orange-kayak-42")
        assertFalse(r.bio.offerEnroll())
        // Even a session that came back move-locked from a password sign-in.
        r.api.loginResult = { fakeSession(kioskMove = KioskMove("m1", "Move")) }
        r.auth.login("tina@example.com", "pw")
        assertFalse(r.bio.offerEnroll())
        assertFalse("bioEnrollChallenge" in r.api.calls)
    }

    @Test fun onlyAFreshPasswordSignInIsOffered() = runTest {
        val r = rig()
        r.auth.completePair(fakeSession())
        assertFalse(r.bio.offerEnroll())
        r.refresher.refreshResult = { fakeSession() }
        r.auth.restore()
        assertFalse(r.bio.offerEnroll())
        r.auth.signInWithBiometric(fakeSession())
        assertFalse(r.bio.offerEnroll())
        r.auth.logout()
        assertFalse(r.bio.offerEnroll())
        assertFalse("bioEnrollChallenge" in r.api.calls)
        r.auth.login("tina@example.com", "pw")
        assertTrue(r.bio.offerEnroll())
    }

    @Test fun onlyATimeClockStationOffersAndEnrolls() = runTest {
        val r = rig()
        for (setup in listOf(KioskSetupSelection(stationType = "label"), null)) {
            r.prefs.setSetupSelection(setup)
            r.stationKey = setup == null                // a bare station key, no setup
            r.auth.login("tina@example.com", "pw")
            assertFalse("$setup", r.bio.offerEnroll())
            assertEquals("$setup", EnrollOutcome.Unsupported, r.bio.enroll(ok))
            r.auth.logout()
        }
        assertFalse("bioEnrollChallenge" in r.api.calls)
        assertFalse(r.keys.hasKey)
        // A Time Clock station, which always holds a station key: its person is offered and turns it on.
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKey = true
        r.auth.login("tina@example.com", "pw")
        assertTrue(r.bio.offerEnroll())
        assertEquals(EnrollOutcome.Enrolled, r.bio.enroll(ok))
        assertTrue(r.keys.hasKey)
        assertEquals(BiometricEnrollment("key-1", "p1", "tina@example.com"), r.prefs.biometric.first())
    }

    @Test fun anUnreadableSetupNeverOffers() = runTest {
        val r = rig()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKey = true
        r.auth.login("tina@example.com", "pw")
        r.setupUnreadable = true
        assertFalse(r.bio.offerEnroll())
        assertEquals(EnrollOutcome.Failed(BIOMETRIC_ENROLL_FAILED_MESSAGE), r.bio.enroll(ok))
        assertFalse("bioEnrollChallenge" in r.api.calls)
        assertFalse(r.keys.hasKey)
        r.setupUnreadable = false
        assertTrue(r.bio.offerEnroll())                 // offered again once the setup reads
    }

    @Test fun anUnreadableStationKeyNeverOffers() = runTest {
        // No setup, so the station key decides, and its lookup throws: not now, and Turn on fails.
        val r = rig()
        r.stationKeyError = SecurityException("secure store locked")
        r.auth.login("tina@example.com", "pw")
        assertFalse(r.bio.offerEnroll())
        assertEquals(EnrollOutcome.Failed(BIOMETRIC_ENROLL_FAILED_MESSAGE), r.bio.enroll(ok))
        assertFalse("bioEnrollChallenge" in r.api.calls)
        assertFalse(r.keys.hasKey)
        r.stationKeyError = null
        assertTrue(r.bio.offerEnroll())                 // offered once the lookup reads
    }

    // ── a Time Clock station ────────────────────────────────────────

    @Test fun aTimeClockStationShowsTheCardAndSignsIn() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKey = true
        r.api.bioChallengeResult = { card() }
        assertNotNull(r.bio.card())
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn(ok))
        assertTrue(r.auth.state.value is AuthState.Authed)
    }

    @Test fun aTimeClockStationNeverReadsTheStationKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKeyError = IllegalStateException("secure store locked")
        r.api.bioChallengeResult = { card() }
        assertNotNull(r.bio.card())
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn(ok))
    }

    @Test fun aTimeClockStationKeepsItsKeyWhenTheSetupCantBeReadOnARefusal() = runTest {
        // The last readable setup was a Time Clock station; the read fails as the refusal lands.
        val r = rig()
        r.enrolledAndSignedOut()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.api.bioChallengeResult = { r.setupUnreadable = true; throw ApiError(404, "no_biometric") }
        assertNull(r.bio.card())
        r.setupUnreadable = false
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> r.setupUnreadable = true; throw ApiError(403, "not_personal_device") }
        assertEquals(BiometricOutcome.NotAllowed(BIOMETRIC_REMOVED_MESSAGE, NotAllowedReason.REMOVED), r.bio.signIn(ok))
        r.setupUnreadable = false
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        assertEquals(1, r.api.bioSignIns.size)          // the refusal came from the server
    }

    @Test fun otherStationsAndABareKeyShowNoCard() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        val label = KioskSetupSelection(stationType = "label")
        val rfid = KioskSetupSelection(stationType = "rfid")
        val dock = KioskSetupSelection(stationType = "dock")
        for (setup in listOf(label, rfid, dock, null)) {
            r.prefs.setSetupSelection(setup)
            r.stationKey = setup == null                // a bare station key, no setup
            assertNull("$setup", r.bio.card())
            assertEquals("$setup", BiometricOutcome.NotAllowed(BIOMETRIC_REMOVED_MESSAGE, NotAllowedReason.REMOVED), r.bio.signIn(ok))
            assertTrue("$setup", r.keys.hasKey)
            assertNotNull("$setup", r.prefs.biometric.first())
        }
        assertFalse("bioChallenge" in r.api.calls)
    }

    @Test fun aTimeClockStationKeepsItsKeyWhateverTheServerSays() = runTest {
        // An older server still answers no_biometric / not_personal_device on a station.
        val r = rig()
        r.enrolledAndSignedOut()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKey = true
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }
        assertNull(r.bio.card())
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        assertEquals(BiometricOutcome.NotAllowed(BIOMETRIC_REMOVED_MESSAGE, NotAllowedReason.REMOVED), r.bio.signIn(ok))
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        r.api.bioChallengeResult = { card() }
        for (code in listOf("not_personal_device", "no_biometric")) {
            r.api.bioSignInResult = { _, _, _ -> throw ApiError(if (code == "no_biometric") 404 else 403, code) }
            assertEquals(code, BiometricOutcome.NotAllowed(BIOMETRIC_REMOVED_MESSAGE, NotAllowedReason.REMOVED), r.bio.signIn(ok))
            assertTrue(code, r.keys.hasKey)
            assertNotNull(code, r.prefs.biometric.first())
        }
        assertEquals(2, r.api.bioSignIns.size)          // both refusals came from the server
        assertNotNull(r.bio.card())                     // the card comes back once the server agrees
    }

    @Test fun aTimeClockStationKeepsItsKeyWhenAnOlderServerRefusesTheOffer() = runTest {
        // An older server answers no_biometric and not_personal_device on any station.
        val r = rig()
        r.enrolledAndSignedOut()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKey = true
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }
        r.api.bioEnrollChallengeResult = { throw ApiError(403, "not_personal_device") }
        r.auth.login("tina@example.com", "pw")         // from the gear
        assertFalse(r.bio.offerEnroll())
        assertTrue("bioEnrollChallenge" in r.api.calls) // asked, and refused
        assertTrue(r.keys.hasKey)
        assertEquals(BiometricEnrollment("key-1", "p1", "tina@example.com"), r.prefs.biometric.first())
        assertEquals(EnrollOutcome.Unsupported, r.bio.enroll(ok))
        assertTrue(r.keys.hasKey)
        assertEquals(BiometricEnrollment("key-1", "p1", "tina@example.com"), r.prefs.biometric.first())
    }

    @Test fun aTimeClockStationTurnsOnAgainAfterItsKeyIsRevoked() = runTest {
        // A password reset revoked the station's key on the server: no card and the key kept; then
        // a password sign-in from the gear, the offer, and Turn on replaces it with a new key.
        val r = rig()
        r.enrolledAndSignedOut()
        r.prefs.setSetupSelection(KioskSetupSelection(stationType = "timeclock"))
        r.stationKey = true
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }
        assertNull(r.bio.card())
        assertTrue(r.keys.hasKey)
        r.auth.login("tina@example.com", "pw")
        assertTrue(r.bio.offerEnroll())
        assertTrue(r.keys.hasKey)                       // kept until Turn on replaces it
        assertNotNull(r.prefs.biometric.first())
        r.api.bioEnrollResult = { _, _, _ -> BiometricEnrollOut("key-2", "tee", "2026-12-07T00:00:00Z") }
        assertEquals(EnrollOutcome.Enrolled, r.bio.enroll(ok))
        assertEquals(2, r.keys.challenges.size)        // a new key, made for the new nonce
        assertTrue(r.keys.hasKey)
        assertEquals(BiometricEnrollment("key-2", "p1", "tina@example.com"), r.prefs.biometric.first())
    }

    @Test fun aRegularKioskStillDropsAKeyTheServerNoLongerHas() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }
        assertNull(r.bio.card())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun offerNeedsAStrongBiometricReady() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        for (no in listOf(BiometricReadiness.NO_HARDWARE, BiometricReadiness.NONE_ENROLLED, BiometricReadiness.NO_SECURE_LOCK)) {
            r.keys.readiness = no
            assertFalse(no.name, r.bio.offerEnroll())
        }
        assertFalse("bioEnrollChallenge" in r.api.calls)
        r.keys.readiness = BiometricReadiness.READY
        assertTrue(r.bio.offerEnroll())
    }

    @Test fun offerAsksTheServerWhetherThisPhoneIsPersonal() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.api.bioEnrollChallengeResult = { throw ApiError(403, "not_personal_device") }
        assertFalse(r.bio.offerEnroll())
        r.api.bioEnrollChallengeResult = { throw ApiError(0, "network") }
        assertFalse(r.bio.offerEnroll())
        r.api.bioEnrollChallengeResult = { "nonce-2" }
        assertTrue(r.bio.offerEnroll())
    }

    @Test fun aLiveKeyIsNotOfferedAgainButADeadOneIs() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.auth.login("tina@example.com", "pw")
        assertFalse(r.bio.offerEnroll())                // the password sign-in renews it
        assertTrue(r.keys.hasKey)
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }   // revoked (a password reset)
        assertTrue(r.bio.offerEnroll())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun anotherPersonsPasswordSignInLeavesTheOwnersKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.loginResult = { fakeSession(personId = "p2") }
        r.api.bioEnrollChallengeResult = { throw ApiError(403, "not_personal_device") }
        r.auth.login("sam@example.com", "pw")
        assertFalse(r.bio.offerEnroll())
        assertTrue(r.keys.hasKey)
        assertEquals("p1", r.prefs.biometric.first()?.personId)
    }

    // ── the card ────────────────────────────────────────────────────

    @Test fun cardNullWithoutLocalKey() = runTest {
        val r = rig()
        r.api.bioChallengeResult = { card() }
        assertNull(r.bio.card())
        assertTrue(r.api.calls.isEmpty())
    }

    @Test fun cardCarriesTheServersNameAndTheLocalEmail() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card(expired = true) }
        assertEquals(
            BiometricCard("key-1", "chal.lenge.1", "Tina T", "https://photos/p1.jpg", true, "tina@example.com"),
            r.bio.card(),
        )
    }

    @Test fun cardGoneOnTheServerForgetsTheLocalKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }
        assertNull(r.bio.card())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun cardForAnotherKeyForgetsTheLocalKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card(keyId = "key-other") }
        assertNull(r.bio.card())
        assertFalse(r.keys.hasKey)
    }

    @Test fun cardOfflineOrThrottledKeepsTheKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        for (e in listOf(ApiError(0, "network"), ApiError(429, "biometric_rate_limited"))) {
            r.api.bioChallengeResult = { throw e }
            assertNull(r.bio.card())
            assertTrue(r.keys.hasKey)
            assertNotNull(r.prefs.biometric.first())
        }
    }

    // ── sign in ─────────────────────────────────────────────────────

    @Test fun signInSignsTheChallengeBytes() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card(challenge = "chal.lenge.1") }
        val session = fakeSession(roles = listOf("worker", "x"))
        r.api.bioSignInResult = { _, _, _ -> session }
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn(ok))
        val (keyId, challenge, sig) = r.api.bioSignIns.single()
        assertEquals("key-1", keyId)
        assertEquals("chal.lenge.1", challenge)
        val verify = Signature.getInstance("SHA256withECDSA").apply {
            initVerify(r.keys.pair!!.public); update("chal.lenge.1".toByteArray(Charsets.UTF_8))
        }
        assertTrue(verify.verify(Base64.getDecoder().decode(sig)))
        assertEquals(session, (r.auth.state.value as AuthState.Authed).session)
        assertEquals(LoginMethod.BIOMETRIC, r.auth.takePendingSignIn())
    }

    @Test fun expiredMapsToExpired() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        // Already past the 30 days: the card says so (the UI skips the prompt), and a sign-in
        // whose challenge says so ends Expired without sending anything.
        r.api.bioChallengeResult = { card(expired = true) }
        assertEquals(true, r.bio.card()?.expired)
        assertEquals(BiometricOutcome.Expired, r.bio.signIn(ok))
        assertTrue(r.api.bioSignIns.isEmpty())
        // Crossed the line while the card was up.
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(403, "biometric_expired") }
        assertEquals(BiometricOutcome.Expired, r.bio.signIn(ok))
        assertTrue(r.keys.hasKey)                       // the next password sign-in renews it
        assertTrue(r.auth.state.value !is AuthState.Authed)
    }

    @Test fun passwordChangeMapsToPasswordChange() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(403, "password_change_required") }
        assertEquals(BiometricOutcome.PasswordChange, r.bio.signIn(ok))
        assertTrue(r.keys.hasKey)
    }

    @Test fun notAllowedMaps() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(403, "kiosk_not_allowed") }
        val out = r.bio.signIn(ok)
        assertTrue(out is BiometricOutcome.NotAllowed)
        assertTrue((out as BiometricOutcome.NotAllowed).message.isNotBlank())
        assertEquals(NotAllowedReason.KIOSK_NOT_ALLOWED, out.reason)
        assertTrue(r.keys.hasKey)                       // access can come back
        assertNotNull(r.prefs.biometric.first())
    }

    @Test fun aDisabledAccountForgetsLocallySoTheCardStopsComingBack() = runTest {
        // an archived person's phone otherwise looped: card → account_disabled → card
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(403, "account_disabled") }
        val out = r.bio.signIn(ok)
        assertTrue(out is BiometricOutcome.NotAllowed)
        assertEquals(BIOMETRIC_ACCOUNT_DISABLED_MESSAGE, (out as BiometricOutcome.NotAllowed).message)
        assertEquals(NotAllowedReason.ACCOUNT_DISABLED, out.reason)
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
        assertNull(r.bio.card())
    }

    @Test fun reassignedOrRevokedForgetsLocallyAndFallsBack() = runTest {
        for (code in listOf("not_personal_device", "no_biometric")) {
            val r = rig()
            r.enrolledAndSignedOut()
            r.api.bioChallengeResult = { card() }
            r.api.bioSignInResult = { _, _, _ -> throw ApiError(if (code == "no_biometric") 404 else 403, code) }
            val out = r.bio.signIn(ok)
            assertTrue(code, out is BiometricOutcome.NotAllowed)
            assertEquals(code, NotAllowedReason.REMOVED, (out as BiometricOutcome.NotAllowed).reason)
            assertFalse(code, r.keys.hasKey)
            assertNull(code, r.prefs.biometric.first())
            assertNull(code, r.bio.card())
        }
    }

    @Test fun reassignedAtTheChallengeForgetsLocally() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }
        assertEquals(NotAllowedReason.REMOVED, (r.bio.signIn(ok) as BiometricOutcome.NotAllowed).reason)
        assertTrue(r.api.bioSignIns.isEmpty())
        assertFalse(r.keys.hasKey)
    }

    @Test fun thePromptComesBeforeTheChallenge() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        var callsAtPrompt: List<String>? = null
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn { callsAtPrompt = r.api.calls.toList(); it })
        assertEquals(emptyList<String>(), callsAtPrompt)
        assertEquals(listOf("bioChallenge", "bioSignIn"), r.api.calls)
    }

    @Test fun invalidatedKeyIsDeletedLocallyAndFallsBack() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.keys.invalidated = true                       // a new fingerprint was enrolled
        var prompted = false
        assertEquals(BiometricOutcome.Invalidated, r.bio.signIn { prompted = true; it })
        assertFalse(prompted)
        assertTrue(r.api.bioSignIns.isEmpty())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
        // No loop: the card is gone, and a second try says the same without the Keystore again.
        assertNull(r.bio.card())
        assertEquals(BiometricOutcome.Invalidated, r.bio.signIn(ok))
        // The next password sign-in offers enrollment again.
        r.auth.login("tina@example.com", "pw")
        assertTrue(r.bio.offerEnroll())
    }

    @Test fun invalidatedKeyHasNoCard() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.keys.invalidated = true
        assertNull(r.bio.card())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
        assertFalse("bioChallenge" in r.api.calls)
    }

    @Test fun canceledPromptStaysOnCard() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        assertEquals(BiometricOutcome.Canceled, r.bio.signIn(cancel))
        assertTrue(r.api.calls.isEmpty())               // a canceled prompt spends no challenge
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        assertNotNull(r.bio.card())
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn(ok))
    }

    @Test fun rateLimitedIsFailedWithAFriendlyMessage() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(429, "biometric_rate_limited") }
        val out = r.bio.signIn(ok)
        assertEquals(BiometricOutcome.Failed(BIOMETRIC_RATE_LIMITED_MESSAGE), out)
        r.api.bioChallengeResult = { throw ApiError(429, "biometric_rate_limited") }
        assertEquals(BiometricOutcome.Failed(BIOMETRIC_RATE_LIMITED_MESSAGE), r.bio.signIn(ok))
        assertTrue(r.keys.hasKey)
    }

    @Test fun aSpentChallengeOrBadSignatureIsFailedAndKeepsTheKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        for (code in listOf("bad_challenge", "bad_signature", "unknown_error", "network")) {
            r.api.bioSignInResult = { _, _, _ -> throw ApiError(if (code == "network") 0 else 401, code) }
            val out = r.bio.signIn(ok)
            assertTrue(code, out is BiometricOutcome.Failed)
            assertTrue(code, (out as BiometricOutcome.Failed).message.isNotBlank())
        }
        assertTrue(r.keys.hasKey)
        assertTrue(r.auth.state.value !is AuthState.Authed)
    }

    @Test fun eachSignInFetchesItsOwnChallenge() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        var n = 0
        r.api.bioChallengeResult = { n++; card(challenge = "c$n") }
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(401, "bad_challenge") }
        r.bio.signIn(ok)
        r.api.bioSignInResult = { _, _, _ -> fakeSession() }
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn(ok))
        assertEquals(listOf("c1", "c2"), r.api.bioSignIns.map { it.second })
    }

    // ── forget ──────────────────────────────────────────────────────

    @Test fun forgetSignedOutDeletesLocallyOnly() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        assertTrue(r.bio.forget(signedIn = false))
        assertTrue(r.api.calls.isEmpty())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun forgetSignedInCallsServer() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.bio.enroll(ok)
        var keyAtServerCall: Boolean? = null
        r.api.bioForgetResult = { keyAtServerCall = r.keys.hasKey }
        assertTrue(r.bio.forget(signedIn = true))
        assertEquals("bioForget:${r.serial()}", r.api.calls.last())
        assertEquals(true, keyAtServerCall)             // the server first, then the phone
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun forgetSignedInOfflineStillForgetsOnThePhone() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.bio.enroll(ok)
        r.api.bioForgetResult = { throw ApiError(0, "network") }
        assertFalse(r.bio.forget(signedIn = true))
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    // ── fix round 1 ─────────────────────────────────────────────────

    @Test fun aStaleEnrollNonceIsTryAgain() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.api.bioEnrollResult = { _, _, _ -> throw ApiError(422, "bad_enroll_nonce") }
        assertEquals(EnrollOutcome.Failed(BIOMETRIC_ENROLL_RETRY_MESSAGE), r.bio.enroll(ok))
        assertFalse(r.keys.hasKey)
        assertTrue(r.auth.state.value is AuthState.Authed)
    }

    @Test fun aThrowingKeystoreIsUnusableThisTimeAndKeepsTheKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.keys.signerError = java.security.ProviderException("keystore busy")
        assertNull(r.bio.card())
        var prompted = false
        assertEquals(BiometricOutcome.Failed(BIOMETRIC_TRY_AGAIN_MESSAGE), r.bio.signIn { prompted = true; it })
        assertFalse(prompted)
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        assertTrue(r.api.calls.isEmpty())
        r.keys.signerError = null
        assertNotNull(r.bio.card())
        assertEquals(BiometricOutcome.SignedIn, r.bio.signIn(ok))
    }

    @Test fun aThrowingKeystoreNeverOffersAndNeverThrows() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.auth.login("tina@example.com", "pw")
        r.keys.signerError = java.security.ProviderException("keystore busy")
        assertFalse(r.bio.offerEnroll())               // this person's key may still be live
        assertTrue(r.keys.hasKey)
        r.keys.signerError = null
        r.keys.canUseError = IllegalStateException("no BiometricManager")
        assertFalse(r.bio.offerEnroll())
        r.keys.canUseError = null
        r.stationKeyError = SecurityException("secure store locked")
        assertFalse(r.bio.offerEnroll())
        assertFalse("bioEnrollChallenge" in r.api.calls)
    }

    @Test fun aKeystoreThatThrowsAfterCreateIsUnsupported() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        r.keys.signerError = java.security.ProviderException("keystore busy")
        assertEquals(EnrollOutcome.Unsupported, r.bio.enroll(ok))
        assertTrue(r.api.bioEnrolls.isEmpty())
        assertFalse(r.keys.hasKey)
        assertNull(r.prefs.biometric.first())
    }

    @Test fun anUnreadableStationLookupShowsNoCardAndKeepsTheKey() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.stationKeyError = SecurityException("secure store locked")
        assertNull(r.bio.card())
        assertEquals(BiometricOutcome.Failed(BIOMETRIC_TRY_AGAIN_MESSAGE), r.bio.signIn(ok))
        r.auth.login("tina@example.com", "pw")
        assertTrue(r.bio.enroll(ok) is EnrollOutcome.Failed)
        assertTrue(r.keys.hasKey)
        assertNotNull(r.prefs.biometric.first())
        assertTrue(r.api.calls.none { it.startsWith("bio") })
    }

    @Test fun aSecondEnrollWhileOneRunsIsCanceled() = runTest {
        val r = rig()
        r.auth.login("tina@example.com", "pw")
        val gate = kotlinx.coroutines.CompletableDeferred<Unit>()
        r.api.bioEnrollChallengeResult = { gate.await(); "nonce-1" }
        val first = async { r.bio.enroll(ok) }
        runCurrent()
        assertEquals(EnrollOutcome.Canceled, r.bio.enroll(ok))
        assertEquals(BiometricOutcome.Canceled, r.bio.signIn(ok))
        gate.complete(Unit)
        assertEquals(EnrollOutcome.Enrolled, first.await())
        assertEquals(1, r.keys.challenges.size)
        assertTrue(r.keys.hasKey)
        assertEquals("key-1", r.prefs.biometric.first()?.keyId)
        assertEquals(EnrollOutcome.Enrolled, r.bio.enroll(ok))      // free again once it ends
    }

    @Test fun aSecondSignInWhileThePromptIsUpIsCanceled() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        val gate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val first = async { r.bio.signIn { gate.await(); it } }
        runCurrent()
        assertEquals(BiometricOutcome.Canceled, r.bio.signIn(ok))
        assertEquals(EnrollOutcome.Canceled, r.bio.enroll(ok))
        gate.complete(Unit)
        assertEquals(BiometricOutcome.SignedIn, first.await())
        assertEquals(1, r.api.bioSignIns.size)
        assertTrue(r.keys.hasKey)
    }

    @Test fun anUndecodableAnswerIsSomethingWentWrongNotTheNetwork() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { card() }
        r.api.bioSignInResult = { _, _, _ -> throw kotlinx.serialization.SerializationException("bad body") }
        assertEquals(BiometricOutcome.Failed(BIOMETRIC_SOMETHING_WRONG_MESSAGE), r.bio.signIn(ok))
        r.api.bioSignInResult = { _, _, _ -> throw ApiError(0, "network") }
        assertEquals(BiometricOutcome.Failed(BIOMETRIC_NETWORK_MESSAGE), r.bio.signIn(ok))
        assertTrue(r.keys.hasKey)
    }

    @Test fun aFailedPrefsWriteNeverEscapes() = runTest {
        val r = rig()
        r.enrolledAndSignedOut()
        r.api.bioChallengeResult = { throw ApiError(404, "no_biometric") }   // card() and signIn() forget…
        assertTrue(tmp.root.setWritable(false))                              // …and the write fails
        try {
            assertNull(r.bio.card())
            assertEquals(BiometricOutcome.Failed(BIOMETRIC_TRY_AGAIN_MESSAGE), r.bio.signIn(ok))
        } finally {
            tmp.root.setWritable(true)
        }
    }
}
