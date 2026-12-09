package com.serversherpa.kiosk.ui.screens.scan

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.ProvidableCompositionLocal
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.serversherpa.kiosk.LocalAppContainer
import com.serversherpa.kiosk.ui.components.KioskToast
import com.serversherpa.kiosk.ui.components.MiniButton
import com.serversherpa.kiosk.ui.components.kioskViewModel
import com.serversherpa.kiosk.ui.screens.setup.parseCssColor
import com.serversherpa.kiosk.ui.theme.LocalKioskColors
import kotlinx.coroutines.flow.first

/** True while the shell's scan type dialog is open; the Scanning page's scan box stops reclaiming focus. */
val LocalScanTypePickerOpen: ProvidableCompositionLocal<Boolean> = compositionLocalOf { false }

/** The Scan type dialog: Kiosk Setup's scan types; a tap saves one (server first) and closes. */
@Composable
fun ScanTypeDialog(onDismiss: () -> Unit) {
    val container = LocalAppContainer.current
    val vm = kioskViewModel { ScanTypePickerViewModel(container.api, container.prefs, container.identity) }
    val c = LocalKioskColors.current
    val dismiss by rememberUpdatedState(onDismiss)
    // The ViewModel outlives the dialog, so until this opening's open() has run its state is the
    // last opening's (a landed save, an old list or error): none of it is drawn or acted on.
    var opened by remember { mutableStateOf(false) }
    val ui = if (opened) vm.state.collectAsState().value else ScanTypePickerUi()
    LaunchedEffect(Unit) {
        vm.open()
        opened = true
        vm.state.first { it.saved }
        dismiss()
    }
    AlertDialog(
        onDismissRequest = { if (ui.saving == null) onDismiss() },
        title = { Text("Scan type") },
        // Cancel lives outside the scrolling list, so it never scrolls out of view.
        confirmButton = { TextButton(onClick = onDismiss, enabled = ui.saving == null) { Text("Cancel") } },
        text = {
            Column {
                // Above the scrolling list, so a failed tap on a low row still shows why.
                ui.saveError?.let { KioskToast("Couldn't change the scan type ($it). Try again.", error = true) }
                Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()).testTag("scan-type-list")) {
                    val options = ui.options
                    if (options == null && !ui.loadError) {
                        Text("Loading scan types…", color = c.textMute)
                    } else if (ui.loadError) {
                        KioskToast("Couldn't load the scan types.", error = true)
                        MiniButton("Retry", { vm.load() })
                    } else for (o in options.orEmpty()) {
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 48.dp)
                                .clickable(enabled = ui.saving == null, role = Role.Button) { if (o.key == ui.current) onDismiss() else vm.pick(o.key) }
                                .testTag("scan-type-row-${o.key}"),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            Box(Modifier.size(14.dp).background(parseCssColor(o.color), CircleShape))
                            Text(if (ui.saving == o.key) "Saving…" else o.label, Modifier.weight(1f))
                            if (o.key == ui.current) Text("✓", color = c.accent)
                        }
                    }
                }
            }
        },
    )
}
