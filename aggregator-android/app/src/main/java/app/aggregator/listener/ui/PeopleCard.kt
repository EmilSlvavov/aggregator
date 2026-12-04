package app.aggregator.listener.ui

import android.content.Context
import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import app.aggregator.listener.upload.Invite
import app.aggregator.listener.upload.Person
import app.aggregator.listener.upload.PersonToken
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.Settings
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

private fun pct(x: Double) = String.format(Locale.US, "%.0f", x)
private fun usd(x: Double) = String.format(Locale.US, "$%.2f", x)

/** Opens the share sheet with the invite message (Messenger, WhatsApp, …). */
private fun shareInvite(context: Context, token: PersonToken, tailscaleLink: String?) {
    val settings = Settings(context)
    val text = Invite.message(token.name, Invite.link(settings.serverUrl, token.token, token.name), tailscaleLink)
    val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text)
    context.startActivity(Intent.createChooser(send, "Send the invite to ${token.name}"))
}

/** Owner only: who uses the server, their weekly AI share, and invites. Hidden for everyone else. */
@Composable
fun PeopleCard() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val settings = remember { Settings(context) }
    var isOwner by remember { mutableStateOf(false) }
    var people by remember { mutableStateOf<List<Person>>(emptyList()) }
    var reload by remember { mutableIntStateOf(0) }
    var message by remember { mutableStateOf<String?>(null) }
    var inviting by remember { mutableStateOf(false) }
    var editingCap by remember { mutableStateOf<Person?>(null) }
    var confirmRemove by remember { mutableStateOf<Person?>(null) }
    var confirmReinvite by remember { mutableStateOf<Person?>(null) }

    LaunchedEffect(reload) {
        val client = ServerClient.fromSettings(context) ?: return@LaunchedEffect
        try {
            withContext(Dispatchers.IO) {
                if (client.me().isAdmin) {
                    people = client.people()
                    isOwner = true
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            // not the owner, or the server is out of reach: the card stays hidden
        }
    }
    if (!isOwner) return

    fun call(action: suspend (ServerClient) -> Unit) {
        val client = ServerClient.fromSettings(context) ?: return
        scope.launch {
            message = try {
                action(client)
                null
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                e.describe()
            }
            reload++
        }
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("People", style = MaterialTheme.typography.titleMedium)
            Text(
                "Everyone here uses your server and your Claude plan; each person sees only their own data.",
                style = MaterialTheme.typography.bodySmall,
            )
            people.forEach { p ->
                Card(
                    Modifier.fillMaxWidth(),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                ) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(if (p.isOwner) "${p.name} (you)" else p.name, fontWeight = FontWeight.SemiBold)
                        val w = p.week
                        Text(
                            "This week ${usd(w.spentUsd)}" +
                                (if (w.capUsd != null) " of ${usd(w.capUsd)} (${pct(w.capPercent ?: 0.0)}% share)" else " · no cap") +
                                " · ${p.sources} source(s) · ${p.phones} phone(s)",
                            style = MaterialTheme.typography.bodySmall,
                        )
                        if (w.paused) {
                            Text("AI paused until ${w.resetsLabel}", style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.error)
                        }
                        if (p.phones == 0 && !p.isOwner) {
                            Text("Hasn't connected a phone yet", style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        if (!p.isOwner) {
                            Row {
                                TextButton(onClick = { editingCap = p }) { Text("Weekly share") }
                                TextButton(onClick = { confirmReinvite = p }) { Text("New invite") }
                                TextButton(onClick = { confirmRemove = p }) {
                                    Text("Remove", color = MaterialTheme.colorScheme.error)
                                }
                            }
                        }
                    }
                }
            }
            Button(onClick = { inviting = true }) { Text("Invite someone") }
            message?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
        }
    }

    if (inviting) {
        InviteDialog(
            serverUrl = settings.serverUrl,
            tailscaleLink = settings.tailscaleInvite,
            onDismiss = { inviting = false },
            onInvite = { name, cap, tsLink ->
                inviting = false
                settings.tailscaleInvite = tsLink
                call { client ->
                    val token = withContext(Dispatchers.IO) { client.invitePerson(name, cap) }
                    shareInvite(context, token, tsLink)
                }
            },
        )
    }
    editingCap?.let { p ->
        CapDialog(
            person = p,
            onDismiss = { editingCap = null },
            onSave = { cap ->
                editingCap = null
                call { client -> withContext(Dispatchers.IO) { client.setCap(p.id, cap) } }
            },
        )
    }
    confirmReinvite?.let { p ->
        AlertDialog(
            onDismissRequest = { confirmReinvite = null },
            title = { Text("New invite for ${p.name}?") },
            text = {
                Text(
                    "Makes a new invite link to send. ${p.name}'s current link and token stop working, so a " +
                        "phone that is already connected has to open the new link. Their data stays.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmReinvite = null
                    call { client ->
                        val token = withContext(Dispatchers.IO) { client.renewToken(p.id) }
                        shareInvite(context, token, settings.tailscaleInvite)
                    }
                }) { Text("Make new invite") }
            },
            dismissButton = { TextButton(onClick = { confirmReinvite = null }) { Text("Cancel") } },
        )
    }
    confirmRemove?.let { p ->
        AlertDialog(
            onDismissRequest = { confirmRemove = null },
            title = { Text("Remove ${p.name}?") },
            text = {
                Text(
                    "Deletes ${p.name} and everything of theirs on the server: sources, summaries, Google " +
                        "accounts and phones. Their app stops working. This can't be undone.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmRemove = null
                    call { client -> withContext(Dispatchers.IO) { client.removePerson(p.id) } }
                }) { Text("Remove", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { confirmRemove = null }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun InviteDialog(
    serverUrl: String,
    tailscaleLink: String,
    onDismiss: () -> Unit,
    onInvite: (name: String, capPercent: Double?, tailscaleLink: String) -> Unit,
) {
    var name by remember { mutableStateOf("") }
    var cap by remember { mutableStateOf("10") }
    var tsLink by remember { mutableStateOf(tailscaleLink) }
    val capValue = cap.trim().replace(',', '.').toDoubleOrNull()
    val capOk = cap.isBlank() || (capValue != null && capValue in 0.0..100.0)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Invite someone") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = name, onValueChange = { name = it.take(40) },
                    label = { Text("Their name") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = cap, onValueChange = { cap = it.take(5) },
                    label = { Text("Weekly AI share, % (empty = no cap)") }, singleLine = true,
                    isError = !capOk,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = tsLink, onValueChange = { tsLink = it.trim() },
                    label = { Text("Tailscale share link (optional)") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Text(
                    "To get one: Tailscale admin console → Machines → aggregator → ⋯ → Share → copy the link. " +
                        "It's remembered for next time. Without it, the message says you'll send it separately.",
                    style = MaterialTheme.typography.bodySmall,
                )
                if (!Invite.usesTailscaleIp(serverUrl)) {
                    Row(verticalAlignment = Alignment.Top) {
                        Text(
                            "⚠️ Your server address ($serverUrl) isn't a 100.x Tailscale address. Names only work " +
                                "on your own Tailscale; put the 100.x address in Settings → Server first.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error,
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = name.isNotBlank() && capOk,
                onClick = { onInvite(name.trim(), if (cap.isBlank()) null else capValue, tsLink) },
            ) { Text("Create & share") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun CapDialog(person: Person, onDismiss: () -> Unit, onSave: (Double?) -> Unit) {
    var cap by remember { mutableStateOf(person.week.capPercent?.let { pct(it) } ?: "") }
    val value = cap.trim().replace(',', '.').toDoubleOrNull()
    val ok = cap.isBlank() || (value != null && value in 0.0..100.0)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("${person.name}'s weekly AI share") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = cap, onValueChange = { cap = it.take(5) },
                    label = { Text("Percent of the weekly limit (empty = no cap)") }, singleLine = true,
                    isError = !ok,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                    modifier = Modifier.fillMaxWidth(),
                )
                Text("0 = no AI for them. Takes effect for their next AI job.", style = MaterialTheme.typography.bodySmall)
            }
        },
        confirmButton = { TextButton(enabled = ok, onClick = { onSave(if (cap.isBlank()) null else value) }) { Text("Save") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
