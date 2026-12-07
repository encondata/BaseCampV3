package com.serversherpa.kiosk.ui.screens.rolodex

import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.input.nfc.NfcReaderEffect
import com.serversherpa.kiosk.ui.components.KioskToast
import com.serversherpa.kiosk.ui.components.MiniButton
import com.serversherpa.kiosk.ui.components.SolidButton
import com.serversherpa.kiosk.ui.guards.LocalStationActivity
import com.serversherpa.kiosk.ui.screens.labels.open
import com.serversherpa.kiosk.ui.theme.LocalKioskColors

/**
 * Write NFC card: writes [workerName]'s badge ([badgeUid]) to a card. [NfcCardWriter] decides each
 * step and has all its words; this shows them with the step's buttons. [owners] (each badge,
 * lowercased, to its worker's name: the Rolodex's [RolodexUi.badgeOwners], from the phone's people
 * list or the server's) names a card that holds another worker's badge. The writer is made once,
 * and reader mode starts at once and is held for as long as the dialog is open (the writer ignores
 * taps it isn't waiting for): dropping it mid-dialog would let Android hand a card still on the
 * phone to another app. NFC turned off offers Android's own NFC settings: the app never turns NFC
 * on itself. The writer is closed when the dialog closes, so a card the NFC thread hands in late,
 * or a write still under way, changes nothing and plays nothing. Each card, button press and Back
 * counts as activity for a signed-in Time Clock station ([LocalStationActivity]): the dialog is its
 * own window, so the root never sees a touch on it, and its cards never reach the scan bus.
 */
@Composable
internal fun NfcWriteDialog(workerName: String, badgeUid: String, owners: Map<String, String>, onDismiss: () -> Unit) {
    val container = LocalAppContainer.current
    val context = LocalContext.current
    val c = LocalKioskColors.current
    val activity = LocalStationActivity.current
    val mainExecutor = remember(context) { ContextCompat.getMainExecutor(context) }
    val writer = remember { NfcCardWriter(workerName, badgeUid, owners, container.nfc.state.value, container.sound::play) }
    DisposableEffect(writer) { onDispose { writer.close() } }
    // Cards come on the NFC thread, straight to the writer: it is thread-safe and does the blocking
    // write itself. The card's activity goes to the main thread, since its callers may write state.
    // The activity is posted before the write, which blocks: a card tapped just before the return
    // must count while its "Card written" is still to come.
    NfcReaderEffect(container.nfc) {
        mainExecutor.execute { activity() }
        writer.onCard(it)
    }
    LaunchedEffect(writer) { container.nfc.state.collect { writer.onNfc(it) } }
    val ui by writer.state.collectAsStateWithLifecycle()

    // The admin grips the phone with a card on its back, so a stray touch outside the dialog
    // doesn't close it (and lose "Card written" or an armed Overwrite). Cancel, Done and Back do.
    Dialog(onDismissRequest = { activity(); onDismiss() }, properties = DialogProperties(dismissOnClickOutside = false, usePlatformDefaultWidth = false)) {
        Column(
            Modifier.fillMaxWidth().padding(16.dp).background(c.paper, RoundedCornerShape(16.dp)).padding(16.dp).testTag("nfc-write-dialog"),
        ) {
            Text("WRITE NFC CARD", style = MaterialTheme.typography.labelSmall, color = c.textMute)
            Text(
                workerName, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold, color = c.textDark,
                modifier = Modifier.padding(top = 4.dp),
            )
            Text(
                ui.text, style = MaterialTheme.typography.bodyLarge, color = c.textDark,
                modifier = Modifier.padding(top = 12.dp).testTag("nfc-write-text"),
            )
            ui.error?.let {
                Box(Modifier.padding(top = 8.dp).testTag("nfc-write-error").semantics(mergeDescendants = true) {}) { KioskToast(it, error = true) }
            }
            Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)) {
                if (ui.step != WriteStep.DONE) MiniButton("Cancel", onClick = { activity(); onDismiss() })
                when (ui.step) {
                    WriteStep.NFC_OFF -> MiniButton("Open NFC settings", onClick = { activity(); open(context, Intent(Settings.ACTION_NFC_SETTINGS)) }, modifier = Modifier.testTag("nfc-write-settings"))
                    WriteStep.CONFIRM -> SolidButton("Overwrite", onClick = { activity(); writer.confirm() }, modifier = Modifier.testTag("nfc-write-overwrite"))
                    WriteStep.DONE -> SolidButton("Done", onClick = { activity(); onDismiss() }, modifier = Modifier.testTag("nfc-write-done"))
                    WriteStep.WAITING, WriteStep.HOLD_AGAIN, WriteStep.WRITING -> Unit
                }
            }
        }
    }
}
