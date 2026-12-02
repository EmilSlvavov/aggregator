package app.aggregator.listener.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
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
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.Source
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** All chats the server knows about: monitored ones and ones waiting for your opt-in. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatsScreen(onOpen: (Source) -> Unit, onAdd: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var reloadKey by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var sources by remember { mutableStateOf<List<Source>>(emptyList()) }
    var queued by remember { mutableIntStateOf(0) }
    var configured by remember { mutableStateOf(true) }

    LifecycleResumeEffect(Unit) {
        reloadKey++
        onPauseOrDispose { }
    }
    LaunchedEffect(reloadKey) {
        val client = ServerClient.fromSettings(context)
        configured = client != null
        if (client == null) return@LaunchedEffect
        loading = true
        error = null
        try {
            withContext(Dispatchers.IO) {
                sources = client.sources()
                queued = client.jobStats()["queued"] ?: 0
            }
        } catch (e: CancellationException) {
            throw e // superseded by a newer refresh; not an error
        } catch (e: Exception) {
            error = e.describe()
        } finally {
            loading = false
        }
    }

    fun toggle(source: Source, enabled: Boolean) {
        val client = ServerClient.fromSettings(context) ?: return
        sources = sources.map { if (it.id == source.id) it.copy(enabled = enabled) else it }
        scope.launch {
            try {
                val updated = withContext(Dispatchers.IO) { client.setEnabled(source.id, enabled) }
                sources = sources.map { if (it.id == updated.id) updated else it }
            } catch (e: Exception) {
                error = e.describe()
                reloadKey++
            }
        }
    }

    Scaffold(
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = { Text("Sources") },
                actions = {
                    TextButton(onClick = onAdd) { Text("+ Add") }
                    TextButton(onClick = { reloadKey++ }) { Text("Refresh") }
                },
            )
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
            LazyColumn(
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                if (!configured) {
                    item { Text("Set the server URL and API token in the Device tab first.") }
                }
                error?.let { message ->
                    item { Text(message, color = MaterialTheme.colorScheme.error) }
                }
                if (configured && queued > 0) {
                    item {
                        Text(
                            "AI is still analysing $queued message${if (queued == 1) "" else "s"}…",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }

                val monitored = sources.filter { it.enabled }
                val waiting = sources.filterNot { it.enabled }

                item { SectionTitle("Monitored (${monitored.size})") }
                if (monitored.isEmpty() && configured) {
                    item { Hint("Nothing is monitored yet. Turn a chat on below, or tap + Add for Classroom courses.") }
                }
                items(monitored, key = { it.id }) { ChatRow(it, onOpen, ::toggle) }

                item { SectionTitle("Waiting for your opt-in (${waiting.size})") }
                item {
                    Hint(
                        "A chat appears here after the phone captures its first message. Nothing from it " +
                            "is stored or analysed until you turn it on.",
                    )
                }
                items(waiting, key = { it.id }) { ChatRow(it, onOpen, ::toggle) }
            }
        }
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(text, style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 8.dp))
}

@Composable
private fun Hint(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
private fun ChatRow(source: Source, onOpen: (Source) -> Unit, onToggle: (Source, Boolean) -> Unit) {
    Card(modifier = Modifier.fillMaxWidth().clickable { onOpen(source) }) {
        Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(source.name, fontWeight = FontWeight.SemiBold)
                Text(kindLabel(source.kind), style = MaterialTheme.typography.labelMedium)
                val lastRun = formatServerTime(source.lastRunAt)
                if (lastRun != null) {
                    Text(
                        "Last analysed $lastRun · ${source.lastStatus ?: ""}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            Switch(checked = source.enabled, onCheckedChange = { onToggle(source, it) })
        }
    }
}
