package app.aggregator.listener.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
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
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import app.aggregator.listener.upload.Item
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.Source
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private enum class ViewMode(val label: String) { SUMMARY("AI summary"), RAW("Raw messages") }

/** One chat's repository: settings, plus the AI summary view and the raw view. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatDetailScreen(initial: Source, onBack: () -> Unit, onCapture: (Source) -> Unit = {}) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var source by remember { mutableStateOf(initial) }
    var mode by rememberSaveable { mutableStateOf(ViewMode.SUMMARY) }
    var reloadKey by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var items by remember { mutableStateOf<List<Item>>(emptyList()) }
    var editingInterests by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }

    LaunchedEffect(reloadKey, mode) {
        val client = ServerClient.fromSettings(context) ?: return@LaunchedEffect
        loading = true
        error = null
        try {
            items = withContext(Dispatchers.IO) { client.items(source.id, relevantOnly = mode == ViewMode.SUMMARY) }
        } catch (e: CancellationException) {
            throw e // superseded by a newer refresh or tab switch; not an error
        } catch (e: Exception) {
            error = e.describe()
        } finally {
            loading = false
        }
    }

    fun update(action: (ServerClient) -> Source) {
        val client = ServerClient.fromSettings(context) ?: return
        scope.launch {
            try {
                source = withContext(Dispatchers.IO) { action(client) }
            } catch (e: Exception) {
                error = e.describe()
            }
        }
    }

    Scaffold(
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = { Text(source.name, maxLines = 1) },
                navigationIcon = { TextButton(onClick = onBack) { Text("← Back") } },
                actions = { TextButton(onClick = { reloadKey++ }) { Text("Refresh") } },
            )
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
            LazyColumn(
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                item {
                    SettingsCard(
                        source = source,
                        onToggle = { enabled -> update { it.setEnabled(source.id, enabled) } },
                        onEditInterests = { editingInterests = true },
                        onDelete = { confirmDelete = true },
                        onCapture = if (source.checkedFromPhone) ({ onCapture(source) }) else null,
                        onSync = if (source.kind == "classroom" || (source.kind == "website" && !source.checkedFromPhone)) {
                            { full ->
                                val client = ServerClient.fromSettings(context)
                                if (client != null) {
                                    scope.launch {
                                        error = try {
                                            withContext(Dispatchers.IO) { client.syncSource(source.id, full) }
                                            if (source.kind == "website") "Checking the site now. New posts appear as the AI " +
                                                "reads them (tap Refresh in a few minutes)."
                                            else if (full) "Importing all posts of this course. New items appear as the AI " +
                                                "analyses them (tap Refresh)."
                                            else "Checking the course now. Tap Refresh in a minute."
                                        } catch (e: CancellationException) {
                                            throw e
                                        } catch (e: Exception) {
                                            e.describe()
                                        }
                                    }
                                }
                            }
                        } else {
                            null
                        },
                        onRecheck = {
                            val client = ServerClient.fromSettings(context)
                            if (client != null) {
                                scope.launch {
                                    error = try {
                                        val n = withContext(Dispatchers.IO) { client.reanalyze(source.id, 24) }
                                        if (n == 0) "Nothing from the last 24 hours to re-check."
                                        else "Re-checking $n item(s) from the last 24 hours. Tap Refresh in a few minutes."
                                    } catch (e: CancellationException) {
                                        throw e
                                    } catch (e: Exception) {
                                        e.describe()
                                    }
                                }
                            }
                        },
                    )
                }
                item {
                    SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                        ViewMode.entries.forEachIndexed { index, entry ->
                            SegmentedButton(
                                selected = mode == entry,
                                onClick = { mode = entry },
                                shape = SegmentedButtonDefaults.itemShape(index, ViewMode.entries.size),
                            ) { Text(entry.label) }
                        }
                    }
                }
                error?.let { message -> item { Text(message, color = MaterialTheme.colorScheme.error) } }

                when (mode) {
                    ViewMode.SUMMARY -> {
                        val summaries = items.filter { it.extraction != null }
                        if (summaries.isEmpty() && !loading) {
                            item {
                                Text(
                                    if (source.enabled) "No relevant information found yet. The Raw tab shows " +
                                        "every stored message and why the AI skipped it."
                                    else "This chat is off. Turn it on to start collecting.",
                                )
                            }
                        }
                        items(summaries, key = { it.id }) { SummaryCard(it) }
                    }
                    ViewMode.RAW -> {
                        if (items.isEmpty() && !loading) item { Text("No stored messages yet.") }
                        items(items, key = { it.id }) { RawCard(it) }
                    }
                }
            }
        }
    }

    if (editingInterests) {
        InterestsDialog(
            current = source.interestProfile,
            onDismiss = { editingInterests = false },
            onSave = { text ->
                editingInterests = false
                update { it.setInterestProfile(source.id, text) }
            },
        )
    }
    if (confirmDelete) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("Remove ${source.name}?") },
            text = {
                Text(
                    "This permanently deletes the chat and everything collected from it on the server. " +
                        "If a new message arrives later it will show up again as waiting for opt-in.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmDelete = false
                    val client = ServerClient.fromSettings(context) ?: return@TextButton
                    scope.launch {
                        try {
                            withContext(Dispatchers.IO) { client.deleteSource(source.id) }
                            onBack()
                        } catch (e: Exception) {
                            error = e.describe()
                        }
                    }
                }) { Text("Delete", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun SettingsCard(
    source: Source,
    onToggle: (Boolean) -> Unit,
    onEditInterests: () -> Unit,
    onDelete: () -> Unit,
    onSync: ((full: Boolean) -> Unit)?,
    onRecheck: () -> Unit,
    onCapture: (() -> Unit)? = null,
) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(kindLabel(source.kind), style = MaterialTheme.typography.labelMedium)
                    Text(if (source.enabled) "Monitoring" else "Off (not collected)", fontWeight = FontWeight.SemiBold)
                }
                Switch(checked = source.enabled, onCheckedChange = onToggle)
            }
            Text("What the AI looks for", style = MaterialTheme.typography.labelMedium)
            Text(
                source.interestProfile.ifBlank { "Default: $DEFAULT_INTERESTS" },
                style = MaterialTheme.typography.bodyMedium,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = onEditInterests) { Text("Edit interests") }
                if (onSync != null) OutlinedButton(onClick = { onSync(false) }) { Text("Check now") }
                if (onCapture != null) Button(onClick = onCapture) { Text("Check (opens site)") }
            }
            if (onCapture != null) {
                Text(
                    "This site blocks automated visitors, so it is checked from your phone: the page opens in the " +
                        "app and new posts are read while you watch.",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (onSync != null && source.kind == "classroom") OutlinedButton(onClick = { onSync(true) }) { Text("Import everything") }
                if (source.enabled) OutlinedButton(onClick = onRecheck) { Text("Re-check 24 h") }
            }
            source.lastStatus?.let {
                Text(
                    "Last run: ${formatServerTime(source.lastRunAt).orEmpty()} · $it",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            TextButton(onClick = onDelete) {
                Text(
                    when (source.kind) {
                        "classroom" -> "Remove course"
                        "website" -> "Remove website"
                        else -> "Remove chat"
                    },
                    color = MaterialTheme.colorScheme.error,
                )
            }
        }
    }
}

@Composable
private fun InterestsDialog(current: String, onDismiss: () -> Unit, onSave: (String) -> Unit) {
    var text by remember { mutableStateOf(current.ifBlank { DEFAULT_INTERESTS }) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("What should the AI look for?") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "Describe it in plain words. The AI judges meaning, not keywords. Applies to new messages.",
                    style = MaterialTheme.typography.bodySmall,
                )
                OutlinedTextField(
                    value = text,
                    onValueChange = { text = it },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 140.dp),
                )
            }
        },
        confirmButton = { TextButton(onClick = { onSave(text.trim()) }) { Text("Save") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun SummaryCard(item: Item) {
    val e = item.extraction ?: return
    val uriHandler = LocalUriHandler.current
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                AssistChip(onClick = {}, label = { Text(categoryLabel(e.category)) })
                if (e.actionRequired) {
                    Text("Action required", color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.labelMedium)
                }
            }
            Text(e.title, style = MaterialTheme.typography.titleMedium)
            LabeledLine("Posted by", e.postedBy ?: item.author ?: "unknown")
            e.deadline?.let { LabeledLine("Deadline", formatDeadline(it)) }
            Text(e.summary, style = MaterialTheme.typography.bodyMedium)
            e.keyPoints.forEach { Text("• $it", style = MaterialTheme.typography.bodyMedium) }
            e.links.forEach { link ->
                Text(
                    "🔗 ${link.description.ifBlank { link.url }}",
                    color = MaterialTheme.colorScheme.primary,
                    textDecoration = TextDecoration.Underline,
                    modifier = Modifier.clickable { runCatching { uriHandler.openUri(link.url) } },
                )
            }
            item.related.forEach { r ->
                val label = when {
                    r.relation == "same" -> "Also reported in ${r.sourceName}"
                    r.relation == "update" && r.direction == "newer" -> "Updates earlier info from ${r.sourceName}"
                    r.relation == "update" -> "Updated later in ${r.sourceName}"
                    else -> "Related: ${r.sourceName}"
                }
                Text(
                    "🔁 $label" + (r.explanation?.let { " — $it" } ?: ""),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.tertiary,
                )
            }
            val explored = item.links.filter { it.status == "ok" && it.relevant }
            val skipped = item.links.filter { it.status != "ok" && it.status != "pending" }
            if (explored.isNotEmpty() || item.links.any { it.status == "pending" }) {
                Text("Explored links", style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(top = 4.dp))
            }
            explored.forEach { link ->
                Card(
                    Modifier.fillMaxWidth(),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                ) {
                    Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Text(
                            link.title ?: link.url,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.clickable { runCatching { uriHandler.openUri(link.url) } },
                        )
                        link.summary?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                        link.keyPoints.take(5).forEach { Text("• $it", style = MaterialTheme.typography.bodySmall) }
                        Text(
                            if (link.parentUrl != null) "Found on ${link.parentUrl}" else "Linked in the original post",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            if (item.links.any { it.status == "pending" }) {
                Text("Exploring links…", style = MaterialTheme.typography.bodySmall)
            }
            if (skipped.isNotEmpty()) {
                Text(
                    "Not followed: " + skipped.joinToString("; ") { "${it.url.take(40)} (${it.status})" },
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Text(
                "Source: message from ${item.author ?: "unknown"}" +
                    (formatServerTime(item.publishedAt)?.let { ", sent $it" } ?: "") +
                    (formatServerTime(item.collectedAt)?.let { ", collected $it" } ?: ""),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun LabeledLine(label: String, value: String) {
    Row {
        Text("$label: ", fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodyMedium)
        Text(value, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun RawCard(item: Item) {
    val t = item.triage
    val (verdict, color) = when {
        t == null -> "Waiting for AI analysis…" to MaterialTheme.colorScheme.onSurfaceVariant
        t.relevant -> "Kept · ${categoryLabel(t.category)} · ${(t.confidence * 100).toInt()}% — ${t.reason}" to
            MaterialTheme.colorScheme.primary
        else -> "Skipped — ${t.reason}" to MaterialTheme.colorScheme.onSurfaceVariant
    }
    Card(
        Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row {
                Text(item.author ?: "unknown", fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                Text(
                    formatServerTime(item.publishedAt ?: item.collectedAt).orEmpty(),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            SelectionContainer { Text(item.body, style = MaterialTheme.typography.bodyMedium) }
            Text(verdict, style = MaterialTheme.typography.bodySmall, color = if (color == Color.Unspecified) Color.Gray else color)
        }
    }
}
