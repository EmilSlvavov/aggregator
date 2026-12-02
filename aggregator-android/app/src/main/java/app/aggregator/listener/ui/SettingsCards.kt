package app.aggregator.listener.ui

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import app.aggregator.listener.push.PushManager
import app.aggregator.listener.upload.AgentSettings
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.roundToInt

@Composable
fun PushCard() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var status by remember {
        mutableStateOf(if (PushManager.isStarted(context)) "✅ Push notifications are set up on this phone." else null)
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Push notifications", style = MaterialTheme.typography.titleMedium)
            Text(
                "Get an alert when the AI finds new relevant information. Needs Firebase set up on the server.",
                style = MaterialTheme.typography.bodySmall,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = {
                    if (Build.VERSION.SDK_INT >= 33) permission.launch(Manifest.permission.POST_NOTIFICATIONS)
                    val client = ServerClient.fromSettings(context)
                    if (client == null) {
                        status = "Set the server URL and token first."
                        return@Button
                    }
                    status = "Setting up…"
                    scope.launch {
                        status = try {
                            withContext(Dispatchers.IO) {
                                val config = client.appConfig().firebase
                                    ?: return@withContext "❌ Firebase is not set up on the server yet (see README)."
                                PushManager.enable(context, client, config)
                                val delivered = client.testPush()
                                if (delivered > 0) "✅ Registered. A test notification is on its way."
                                else "⚠️ Registered, but the test push was not delivered."
                            }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            "❌ ${e.describe()}"
                        }
                    }
                }) { Text("Enable & test") }
            }
            status?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        }
    }
}

@Composable
fun AgentSettingsCard() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var settings by remember { mutableStateOf<AgentSettings?>(null) }
    var domains by remember { mutableStateOf("") }
    var message by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(Unit) {
        val client = ServerClient.fromSettings(context) ?: return@LaunchedEffect
        try {
            val loaded = withContext(Dispatchers.IO) { client.settings() }
            settings = loaded
            domains = loaded.allowedDomains.joinToString(", ")
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            message = e.describe()
        }
    }

    fun save(updated: AgentSettings) {
        settings = updated
        val client = ServerClient.fromSettings(context) ?: return
        scope.launch {
            message = try {
                settings = withContext(Dispatchers.IO) { client.saveSettings(updated) }
                "Saved"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                e.describe()
            }
        }
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("AI agent", style = MaterialTheme.typography.titleMedium)
            val s = settings
            if (s == null) {
                Text(message ?: "Loading from server…", style = MaterialTheme.typography.bodySmall)
                return@Column
            }
            ToggleRow("Notify me about new findings", s.notifications) { save(s.copy(notifications = it)) }
            ToggleRow("Detect the same info across sources", s.matching) { save(s.copy(matching = it)) }
            ToggleRow("Follow links (GitHub, web pages)", s.linkExploration) { save(s.copy(linkExploration = it)) }
            if (s.linkExploration) {
                SliderRow("Link depth", s.maxLinkDepth, 1, 3, "1 = links in the message, 2-3 = also links on those pages") {
                    save(s.copy(maxLinkDepth = it))
                }
                SliderRow("Links per item", s.maxLinksPerItem, 1, 10, "Each followed link uses some of your Claude usage") {
                    save(s.copy(maxLinksPerItem = it))
                }
                OutlinedTextField(
                    value = domains,
                    onValueChange = { domains = it },
                    label = { Text("Only these sites (empty = any public site)") },
                    placeholder = { Text("github.com, docs.python.org") },
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedButton(onClick = {
                    save(s.copy(allowedDomains = domains.split(",", " ", "\n").map { it.trim() }.filter { it.isNotEmpty() }))
                }) { Text("Save sites") }
            }
            SliderRow("Check Classroom every (min)", s.classroomPollMinutes, 5, 60, "New posts are also caught within ~2 min via Gmail") {
                save(s.copy(classroomPollMinutes = it))
            }
            SliderRow(
                "Import Classroom history (days)", s.classroomBackfillDays, 7, 365,
                "How far back posts are imported for a course. Older posts: \"Import everything\" on the course.",
                steps = 0,
            ) { save(s.copy(classroomBackfillDays = it)) }
            message?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
        }
    }
}

@Composable
private fun ToggleRow(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, modifier = Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = onChange)
    }
}

@Composable
private fun SliderRow(
    label: String,
    value: Int,
    min: Int,
    max: Int,
    hint: String,
    steps: Int = (max - min - 1).coerceAtLeast(0),
    onChange: (Int) -> Unit,
) {
    var current by remember(value) { mutableStateOf(value.toFloat()) }
    Column {
        Text("$label: ${current.roundToInt()}")
        Slider(
            value = current,
            onValueChange = { current = it },
            onValueChangeFinished = { onChange(current.roundToInt()) },
            valueRange = min.toFloat()..max.toFloat(),
            steps = steps,
        )
        Text(hint, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
