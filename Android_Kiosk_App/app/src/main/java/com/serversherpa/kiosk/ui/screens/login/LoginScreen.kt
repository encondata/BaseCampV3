package com.serversherpa.kiosk.ui.screens.login

import android.os.SystemClock
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.min
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavHostController
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.core.model.SessionData
import com.serversherpa.kiosk.data.auth.BiometricCard
import com.serversherpa.kiosk.data.identity.KioskIdentity
import com.serversherpa.kiosk.data.station.TIMECLOCK_STATION
import com.serversherpa.kiosk.input.camera.CameraScanSheet
import com.serversherpa.kiosk.ui.Routes
import com.serversherpa.kiosk.ui.guards.StationIdleReturn
import com.serversherpa.kiosk.ui.screens.settings.EnvironmentBadge
import com.serversherpa.kiosk.ui.components.LocalSledScanGuard
import com.serversherpa.kiosk.ui.components.kioskViewModel
import com.serversherpa.kiosk.ui.screens.timeclock.flow.initialsOf
import com.serversherpa.kiosk.ui.screens.timeclock.screens.TcArrowLeftIcon
import com.serversherpa.kiosk.ui.screens.timeclock.screens.loadPhoto
import com.serversherpa.kiosk.ui.theme.Geologica
import com.serversherpa.kiosk.ui.theme.StatusBarIcons
import kotlinx.coroutines.flow.map

/**
 * The sign-in screen, in the light mockup style of the portal's login page
 * (portal/src/styles/login-light.css). Behavior is the old screen's: this file only
 * wires [LoginViewModel] and [PairViewModel] to [LoginContent], which is stateless
 * and takes the whole UI state, so every state is testable without a container.
 */
@Composable
fun LoginScreen(nav: NavHostController) {
    val container = LocalAppContainer.current
    val guard = LocalSledScanGuard.current
    val vm = kioskViewModel { LoginViewModel(container.auth, container.api, container.biometric, container.enrollOffer) }
    val pairVm = kioskViewModel { PairViewModel(container.api, container.identity) }
    val ui by vm.state.collectAsStateWithLifecycle()
    val identity by container.identity.identity.collectAsStateWithLifecycle(initialValue = KioskIdentity("", ""))
    val portalUrl by container.config.portalUrl.collectAsStateWithLifecycle(initialValue = "")
    LaunchedEffect(Unit) { vm.loadBanners(); vm.loadCard() }
    StatusBarIcons(darkIcons = true)
    val goHome = { nav.navigate(Routes.HOME) { popUpTo(0) } }
    // The card's prompt starts on its own when the card appears; the ViewModel lets it run once.
    val prompter = rememberBiometricPrompter(ui.card?.let { "Sign in as ${it.displayName}" } ?: SIGN_IN_PROMPT_TITLE)
    LaunchedEffect(ui.view, ui.card) { vm.autoPrompt(prompter, goHome) }
    var scanning by rememberSaveable { mutableStateOf(false) }
    // A Time Clock station (Login.tsx): the way back to its Welcome, which Home shows while
    // nobody is signed in, also taken on its own after a quiet minute (StationIdleReturn) so a
    // worker who tapped the gear by mistake can't strand the station here. An open fingerprint
    // prompt doesn't hold it (leaving the page closes the prompt); a matched print the server is
    // checking does.
    val station by remember(container) { container.prefs.setupSelection.map { it?.stationType == TIMECLOCK_STATION } }
        .collectAsStateWithLifecycle(initialValue = false)

    StationIdleReturn(nav, restartKey = listOf(ui.email, ui.password, ui.movePassword, ui.view), paused = ui.bioChecking,
        isPaused = { vm.state.value.bioChecking }, onLeave = vm::cancelBiometric) { LoginContent(
        ui = ui,
        backToTimeclock = if (station) goHome else null,
        kioskName = identity.name,
        environmentBadge = { EnvironmentBadge() },
        actions = LoginActions(
            setEmail = vm::setEmail, setPassword = vm::setPassword, togglePassword = vm::togglePassword,
            submitPassword = { vm.submitPassword(goHome) },
            setView = vm::setView,
            // The Move password field goes through the guard like a scan box (ruling 3): a sled
            // that types the move QR and also sends it through its scanner, whose copy the bus
            // below signs in with, makes one attempt. A code the scanner already delivered is cleared.
            setMovePassword = { next ->
                if (next.length > vm.state.value.movePassword.length) guard.noteTyping(SystemClock.elapsedRealtime())
                vm.setMovePassword(next)
            },
            submitMove = { vm.submitMove(goHome) },
            submitMoveTyped = {
                val typed = vm.state.value.movePassword.trim()
                if (typed.isEmpty() || guard.acceptTyped(typed, SystemClock.elapsedRealtime())) vm.submitMove(goHome) else vm.setMovePassword("")
            },
            openSettings = { nav.navigate(Routes.settings("this-kiosk")) },
            scanMove = { scanning = true },
            bioSignIn = { vm.signInWithBiometric(prompter, goHome) },
            usePassword = vm::usePassword,
            otherAccount = vm::otherAccount,
        ),
        canScan = container.hasCamera,
        pairPanel = { PairPanel(pairVm, portalUrl) { session: SessionData -> container.auth.completePair(session); goHome() } },
    ) }
    // The kiosk's own camera, QR only: the first code read is the move password and is submitted at once.
    // Only over the Move password view: `scanning` is saved across process death but the view isn't, and a
    // scan's error lands in moveError, which no other view shows.
    // It also resets when the view leaves MOVE, so coming back never reopens the camera.
    LaunchedEffect(ui.view) { if (ui.view != LoginView.MOVE) scanning = false }
    // The same over the scan bus: a sled barcode (or a DataWedge scan) of the move QR signs in.
    val onMoveScan by rememberUpdatedState { value: String -> vm.submitScannedMove(value, goHome) }
    LaunchedEffect(ui.view) {
        if (ui.view == LoginView.MOVE) container.scanBus.events.collect { onMoveScan(it.value) }
    }
    if (scanning && ui.view == LoginView.MOVE) CameraScanSheet(
        onScan = { vm.submitScannedMove(it.value, goHome) },
        onDismiss = { scanning = false },
        qrOnly = true,
    )
}

/** Everything the screen can do; one place so the stateless [LoginContent] stays readable. */
internal class LoginActions(
    val setEmail: (String) -> Unit,
    val setPassword: (String) -> Unit,
    val togglePassword: () -> Unit,
    val submitPassword: () -> Unit,
    val setView: (LoginView) -> Unit,
    val setMovePassword: (String) -> Unit,
    /** The Sign in button. */
    val submitMove: () -> Unit,
    val openSettings: () -> Unit,
    val scanMove: () -> Unit,
    /** The card's own button: the prompt again. */
    val bioSignIn: () -> Unit = {},
    val usePassword: () -> Unit = {},
    val otherAccount: () -> Unit = {},
    /** Enter in the Move password field: what a sled typing the move QR ends with. */
    val submitMoveTyped: () -> Unit = submitMove,
)

/** The artwork's band takes up to this share of the screen's height (a 480x800 Zebra MC2200 is ~533 dp tall). */
private const val MAX_ART_SHARE = 0.40f

/** On a narrow screen the art may be drawn up to this much taller than its width allows, cropping the misty right side. */
private const val ART_ZOOM = 1.6f

/** The peaks start ~36% down the art; the form only has to clear what is below that. */
private const val ART_CLEAR_SHARE = 0.40f

/** The band's height: [MAX_ART_SHARE] of the screen, unless the screen is too narrow to fill it even zoomed in. */
internal fun loginArtHeight(maxWidth: Dp, maxHeight: Dp): Dp = min(maxWidth / MOUNTAINS_ASPECT * ART_ZOOM, maxHeight * MAX_ART_SHARE)

/** The band's width: the whole screen, or the art's natural width at [loginArtHeight] when the screen is wider (it then sits bottom-right). */
internal fun loginArtWidth(maxWidth: Dp, artHeight: Dp): Dp = min(maxWidth, artHeight * MOUNTAINS_ASPECT)

@Composable
internal fun LoginContent(
    ui: LoginUi, kioskName: String, actions: LoginActions, canScan: Boolean = false,
    /** Set on a Time Clock station: the "Back to the time clock" button. */
    backToTimeclock: (() -> Unit)? = null,
    /** Beside the kiosk's name under the brand: the non-Prod environment badge (EnvironmentBadge). */
    environmentBadge: @Composable () -> Unit = {},
    pairPanel: @Composable () -> Unit,
) {
    BoxWithConstraints(Modifier.fillMaxSize().background(LoginPalette.Canvas)) {
        // Anchored at the bottom right; on a phone it spans the screen and crops to the peaks.
        val artHeight = loginArtHeight(maxWidth, maxHeight)
        val artWidth = loginArtWidth(maxWidth, artHeight)
        LoginTopo(Modifier.matchParentSize())
        LoginMountains(Modifier.align(Alignment.BottomEnd).width(artWidth).height(artHeight), fadeLeft = artWidth < maxWidth)

        // The form scrolls over the art. The trailing spacer covers the art below its faded
        // sky, so at the end of the scroll (or on a tall screen) the last button sits above the peaks.
        Column(Modifier.fillMaxSize().statusBarsPadding().verticalScroll(rememberScrollState()), horizontalAlignment = Alignment.CenterHorizontally) {
            Column(Modifier.widthIn(max = 440.dp).fillMaxWidth().padding(horizontal = 20.dp).padding(top = 16.dp)) {
                LoginBrand(kioskName, badge = environmentBadge)

                if (ui.status.read_only) LoginNotice(
                    if (ui.status.read_only_message.isNotBlank()) "Read-only maintenance mode — ${ui.status.read_only_message}" else "Read-only maintenance mode",
                    error = true, modifier = Modifier.padding(top = 16.dp),
                )
                ui.status.banner?.let { LoginNotice(it, modifier = Modifier.padding(top = 8.dp)) }
                if (backToTimeclock != null) LoginSecondaryButton(
                    "Back to the time clock", TcArrowLeftIcon, backToTimeclock,
                    Modifier.padding(top = 16.dp).testTag("login-back-to-timeclock"),
                )

                Text(
                    "Sign in", color = LoginPalette.Ink, fontFamily = Geologica, fontWeight = FontWeight.ExtraBold,
                    fontSize = 34.sp, letterSpacing = (-0.85).sp, lineHeight = 38.sp,
                    modifier = Modifier.padding(top = 24.dp).semantics { heading() },
                )
                Text(
                    if (ui.view == LoginView.LINK) "Link this kiosk with your phone."
                    else if (ui.view == LoginView.MOVE) "Sign in with a move password."
                    else "Sign in to start scanning.",
                    color = LoginPalette.Slate, fontFamily = Geologica, fontWeight = FontWeight.Light, fontSize = 15.sp, lineHeight = 21.sp,
                    modifier = Modifier.padding(top = 8.dp, bottom = 20.dp),
                )

                when (ui.view) {
                    // The chooser is the password view with its routes showing; the routes are always
                    // shown now, so both views draw the same form.
                    LoginView.PASSWORD, LoginView.CHOOSER -> if (ui.cardPending) {
                        CardPendingView(actions)
                    } else {
                        LoginNotice(ui.notice, error = ui.noticeError, modifier = Modifier.padding(bottom = 12.dp))
                        PasswordForm(ui, actions)
                    }
                    LoginView.BIOMETRIC -> ui.card?.let { BiometricCardView(it, ui, actions) }
                    LoginView.LINK -> {
                        pairPanel()
                        LoginLink("Back to email & password", Modifier.align(Alignment.Start)) { actions.setView(LoginView.PASSWORD) }
                    }
                    LoginView.MOVE -> {
                        LoginField(
                            "Move password", ui.movePassword, actions.setMovePassword, tag = "login-move", masked = true, password = true,
                            invalid = ui.moveError != null, onDone = actions.submitMoveTyped,
                            trailing = if (canScan) ({ MoveScanButton(enabled = !ui.moveLoading, onClick = actions.scanMove) }) else null,
                        )
                        ui.moveError?.let { Text(it, color = LoginPalette.ErrorText, fontFamily = Geologica, fontSize = 13.sp, modifier = Modifier.padding(top = 8.dp)) }
                        LoginPrimaryButton(
                            if (ui.moveLoading) "Signing in…" else "Sign in", actions.submitMove,
                            Modifier.padding(top = 16.dp).testTag("login-submit-move"), loading = ui.moveLoading, enabled = !ui.moveLoading,
                        )
                        LoginLink("Back to email & password", Modifier.align(Alignment.Start)) { actions.setView(LoginView.PASSWORD) }
                    }
                }
                Spacer(Modifier.height(24.dp + artHeight * (1f - ART_CLEAR_SHARE)))
            }
        }
        LoginGear(actions.openSettings, Modifier.align(Alignment.TopEnd).statusBarsPadding().padding(top = 8.dp, end = 8.dp))
    }
}

@Composable
private fun ColumnScope.PasswordForm(ui: LoginUi, actions: LoginActions) {
    var forgotOpen by rememberSaveable { mutableStateOf(false) }
    LoginField("Email", ui.email, actions.setEmail, tag = "login-email", placeholder = "you@company.com", invalid = ui.invalidEmail,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email, autoCorrectEnabled = false, imeAction = ImeAction.Next),
    )
    LoginField(
        "Password", ui.password, actions.setPassword, tag = "login-password", invalid = ui.invalidPassword,
        masked = !ui.showPassword, password = true, onDone = actions.submitPassword, modifier = Modifier.padding(top = 16.dp),
        trailing = { PasswordEye(ui.showPassword, actions.togglePassword) },
    )
    LoginLink("Forgot password?", Modifier.align(Alignment.End).testTag("login-forgot")) { forgotOpen = !forgotOpen }
    if (forgotOpen) Text(
        "Forgot your password? Reset it in the portal.", color = LoginPalette.Slate, fontFamily = Geologica, fontSize = 13.sp,
        modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
    )
    ui.error?.let { Text(it, color = LoginPalette.ErrorText, fontFamily = Geologica, fontSize = 13.sp, modifier = Modifier.padding(bottom = 8.dp)) }
    LoginPrimaryButton(
        if (ui.loading) "Signing in…" else "Sign in", actions.submitPassword,
        Modifier.padding(top = 4.dp).testTag("login-submit"), loading = ui.loading, enabled = !ui.loading,
    )
    LoginOrDivider()
    LoginSecondaryButton("Link with phone", RouteLinkIcon, { actions.setView(LoginView.LINK) })
    LoginSecondaryButton("Move password", LockIcon, { actions.setView(LoginView.MOVE) }, Modifier.padding(top = 10.dp))
}

/**
 * The "Sign in as …" card: the person's photo (initials until it lands, or when there is none),
 * the button that brings the prompt back, the line from the last try, then Use password and
 * Other account (the password form with every route, for someone else).
 */
@Composable
private fun ColumnScope.BiometricCardView(card: BiometricCard, ui: LoginUi, actions: LoginActions) {
    LoginAvatar(card.photoUrl, card.displayName, Modifier.align(Alignment.CenterHorizontally).padding(bottom = 16.dp).testTag("login-bio-avatar"))
    LoginPrimaryButton(
        "Sign in as ${card.displayName}", actions.bioSignIn,
        Modifier.testTag("login-bio-sign-in"), loading = ui.bioBusy, enabled = !ui.bioBusy,
    )
    ui.bioError?.let { Text(it, color = LoginPalette.ErrorText, fontFamily = Geologica, fontSize = 13.sp, modifier = Modifier.padding(top = 8.dp)) }
    LoginSecondaryButton("Use password", LockIcon, actions.usePassword, Modifier.padding(top = 12.dp).testTag("login-bio-password"))
    LoginLink("Other account", Modifier.align(Alignment.Start).padding(top = 4.dp).testTag("login-bio-other"), actions.otherAccount)
}

/** The card on its way: the avatar's empty circle, "Checking…", and Use password for anyone who won't wait. */
@Composable
private fun ColumnScope.CardPendingView(actions: LoginActions) {
    Box(
        Modifier.align(Alignment.CenterHorizontally).padding(bottom = 16.dp).size(AVATAR_SIZE).clip(CircleShape)
            .background(LoginPalette.Line).testTag("login-bio-pending"),
    )
    Text(
        "Checking…", color = LoginPalette.Slate, fontFamily = Geologica, fontSize = 15.sp,
        modifier = Modifier.align(Alignment.CenterHorizontally).padding(bottom = 16.dp),
    )
    LoginSecondaryButton("Use password", LockIcon, actions.usePassword, Modifier.testTag("login-bio-password"))
}

private val AVATAR_SIZE = 88.dp

/** A round photo, or the initials on ink while it loads or when there is none. */
@Composable
private fun LoginAvatar(url: String?, name: String, modifier: Modifier = Modifier) {
    val client = LocalAppContainer.current.httpClient
    var bitmap by remember(url) { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(url) { if (url != null) bitmap = loadPhoto(client, url, maxSide = 256) }
    val ring = modifier.size(AVATAR_SIZE).clip(CircleShape).border(3.dp, Color.White, CircleShape)
    val bmp = bitmap
    if (bmp != null) {
        Image(bmp, contentDescription = null, contentScale = ContentScale.Crop, modifier = ring)
    } else {
        Box(ring.background(LoginPalette.Ink), contentAlignment = Alignment.Center) {
            Text(initialsOf(name), color = Color.White, fontFamily = Geologica, fontWeight = FontWeight.Bold, fontSize = 30.sp)
        }
    }
}
