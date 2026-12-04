package app.aggregator.listener.ui

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.provider.Settings as AndroidSettings
import android.service.notification.NotificationListenerService
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.app.NotificationManagerCompat
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aggregator.listener.ListenerApp
import app.aggregator.listener.capture.MessageListenerService
import app.aggregator.listener.capture.WatchedApps
import app.aggregator.listener.data.CapturedMessage
import app.aggregator.listener.data.UploadState
import app.aggregator.listener.upload.Invite
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.ServerException
import app.aggregator.listener.upload.Settings
import app.aggregator.listener.upload.UploadWorker
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException
import java.text.DateFormat
import java.util.Date

private fun hasNotificationAccess(context: Context): Boolean =
    NotificationManagerCompat.getEnabledListenerPackages(context).contains(context.packageName)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DeviceScreen(onInvite: (Invite) -> Unit = {}) {
    val context = LocalContext.current
    val app = context.applicationContext as ListenerApp
    val dao = remember { app.database.messages() }
    val messagesFlow = remember { dao.observeRecent(300) }
    val pendingFlow = remember { dao.observePendingCount() }
    val messages by messagesFlow.collectAsStateWithLifecycle(initialValue = emptyList())
    val pendingCount by pendingFlow.collectAsStateWithLifecycle(initialValue = 0)

    var accessGranted by remember { mutableStateOf(hasNotificationAccess(context)) }
    LifecycleResumeEffect(Unit) {
        accessGranted = hasNotificationAccess(context)
        if (accessGranted) {
            // Ask Android to reconnect the listener in case a battery saver disconnected it.
            NotificationListenerService.requestRebind(ComponentName(context, MessageListenerService::class.java))
        }
        onPauseOrDispose { }
    }

    Scaffold(
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = { TopAppBar(title = { Text("Settings") }) },
    ) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item { PermissionsCard(accessGranted) }
            item { ServerCard(pendingCount, onInvite) }
            item { PushCard() }
            item { PeopleCard() }
            item { AgentSettingsCard() }
            item { UsageCard() }
            item { StoredDataCard() }
            item {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "Captured messages (${messages.size})",
                        style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.weight(1f),
                    )
                    val scope = rememberCoroutineScope()
                    TextButton(onClick = { scope.launch(Dispatchers.IO) { dao.clear() } }) { Text("Clear") }
                }
            }
            if (messages.isEmpty()) {
                item {
                    Text(
                        "Nothing captured yet. Grant notification access, then wait for a message " +
                            "in Messenger, WhatsApp, Telegram or Viber.",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
            items(messages, key = { it.id }) { MessageRow(it) }
        }
    }
}

@Composable
private fun PermissionsCard(accessGranted: Boolean) {
    val context = LocalContext.current
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Setup", style = MaterialTheme.typography.titleMedium)
            Text(
                if (accessGranted) "✅ Notification access granted. Capturing is active."
                else "❌ Notification access is off. Nothing is captured.",
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = {
                    context.startActivity(Intent(AndroidSettings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                }) { Text(if (accessGranted) "Manage access" else "Grant access") }
                OutlinedButton(onClick = {
                    context.startActivity(Intent(AndroidSettings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                }) { Text("Battery settings") }
            }
            Text(
                "Tip: set this app to \"Unrestricted\" battery use, and keep the chats you want " +
                    "captured unmuted in Messenger (silence them with Android notification settings instead).",
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}

@Composable
private fun ServerCard(pendingCount: Int, onInvite: (Invite) -> Unit) {
    val context = LocalContext.current
    val clipboard = LocalClipboardManager.current
    val settings = remember { Settings(context) }
    val scope = rememberCoroutineScope()
    var url by remember { mutableStateOf(settings.serverUrl) }
    var token by remember { mutableStateOf(settings.apiToken) }
    var uploadEnabled by remember { mutableStateOf(settings.uploadEnabled) }
    var status by remember { mutableStateOf<String?>(null) }

    fun save() {
        settings.serverUrl = url
        settings.apiToken = token
        settings.uploadEnabled = uploadEnabled
    }

    Card(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Server", style = MaterialTheme.typography.titleMedium)
            OutlinedTextField(
                value = url,
                onValueChange = { url = it },
                label = { Text("Server URL") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = token,
                onValueChange = { token = it },
                label = { Text("API token (your personal token)") },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                modifier = Modifier.fillMaxWidth(),
            )
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Upload to server", modifier = Modifier.weight(1f))
                Switch(checked = uploadEnabled, onCheckedChange = {
                    uploadEnabled = it
                    save()
                    if (it) UploadWorker.enqueue(context)
                })
            }
            Text("Waiting to upload: $pendingCount", style = MaterialTheme.typography.bodySmall)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = {
                    save()
                    status = "Testing…"
                    scope.launch {
                        status = withContext(Dispatchers.IO) {
                            try {
                                val client = ServerClient(settings.serverUrl, settings.apiToken)
                                val result = client.health()
                                if (result.code != 200) {
                                    "⚠️ HTTP ${result.code}"
                                } else {
                                    try {
                                        "✅ Connected as ${client.me().name}"
                                    } catch (e: ServerException) {
                                        if (e.code == 401) "❌ Server reachable, but the API token is wrong"
                                        else "✅ Server reachable (${e.message})"
                                    }
                                }
                            } catch (e: IOException) {
                                "❌ ${e.message ?: "unreachable"} (is Tailscale on?)"
                            }
                        }
                    }
                }) { Text("Save & test") }
                OutlinedButton(onClick = {
                    save()
                    UploadWorker.enqueue(context)
                    status = if (settings.isUploadConfigured) "Upload started" else "Turn on upload first"
                }) { Text("Upload now") }
            }
            OutlinedButton(onClick = {
                val invite = Invite.parse(clipboard.getText()?.text)
                if (invite != null) onInvite(invite)
                else status = "No invite in the clipboard. Copy the whole invite message (or link) first."
            }) { Text("Paste invite") }
            status?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        }
    }
}

@Composable
private fun MessageRow(message: CapturedMessage) {
    val stateColor = when (message.uploadState) {
        UploadState.SENT -> MaterialTheme.colorScheme.primary
        UploadState.ERROR -> MaterialTheme.colorScheme.error
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                "${WatchedApps.label(message.sourceKind)} · ${message.conversation}" +
                    if (message.isGroup) " (group)" else "",
                style = MaterialTheme.typography.labelMedium,
            )
            message.sender?.let { Text(it, fontWeight = FontWeight.SemiBold) }
            Text(message.text, style = MaterialTheme.typography.bodyMedium)
            Row {
                Text(
                    DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date(message.postedAt)),
                    style = MaterialTheme.typography.bodySmall,
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    message.uploadState + (message.serverStatus?.let { " · $it" } ?: ""),
                    style = MaterialTheme.typography.bodySmall,
                    color = stateColor,
                )
            }
        }
    }
}
