package app.aggregator.listener.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Settings card: delete everything the server has collected (all sources), with a short Undo. */
@Composable
fun StoredDataCard() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var confirm by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var undoIds by remember { mutableStateOf<List<Long>>(emptyList()) }

    // Undo is offered for a few seconds; the server purges for good about a minute after the delete.
    LaunchedEffect(undoIds) {
        if (undoIds.isNotEmpty()) {
            delay(6000)
            undoIds = emptyList()
        }
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Collected data", style = MaterialTheme.typography.titleMedium)
            Text(
                "Delete single items by swiping them in a source, or hold one to select several. " +
                    "This button deletes everything collected from all sources at once.",
                style = MaterialTheme.typography.bodySmall,
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { confirm = true }) {
                    Text("Delete all collected items", color = MaterialTheme.colorScheme.error)
                }
                if (undoIds.isNotEmpty()) {
                    TextButton(onClick = {
                        val client = ServerClient.fromSettings(context) ?: return@TextButton
                        val ids = undoIds
                        undoIds = emptyList()
                        scope.launch {
                            message = try {
                                val n = withContext(Dispatchers.IO) { client.restoreItems(ids) }
                                "Restored $n item(s)."
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                "❌ ${e.describe()}"
                            }
                        }
                    }) { Text("Undo") }
                }
            }
            message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        }
    }

    if (confirm) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            title = { Text("Delete all collected items?") },
            text = {
                Text(
                    "Deletes every summary, raw message and explored link from all chats, courses and websites on " +
                        "the server. Your sources, settings and Google account stay, and new items keep arriving. " +
                        "Deleted items are not collected again. You can undo for a few seconds.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirm = false
                    val client = ServerClient.fromSettings(context) ?: return@TextButton
                    scope.launch {
                        try {
                            val ids = withContext(Dispatchers.IO) { client.clearItems(null) }
                            message = if (ids.isEmpty()) "Nothing to delete." else "Deleted ${ids.size} item(s)."
                            undoIds = ids
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            message = "❌ ${e.describe()}"
                        }
                    }
                }) { Text("Delete all", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { confirm = false }) { Text("Cancel") } },
        )
    }
}
