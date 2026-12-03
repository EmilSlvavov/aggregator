package app.aggregator.listener.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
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
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.rememberSwipeToDismissBoxState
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
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.AnnotatedString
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
    var confirmClear by remember { mutableStateOf(false) }
    var selected by remember { mutableStateOf<Set<Long>>(emptySet()) }
    val selecting = selected.isNotEmpty()
    val snackbar = remember { SnackbarHostState() }
    val clipboard = LocalClipboardManager.current
    val visible = if (mode == ViewMode.SUMMARY) items.filter { it.extraction != null } else items

    BackHandler(enabled = selecting) { selected = emptySet() }
    LaunchedEffect(mode) { selected = emptySet() }

    /** Removes the items from the list at once, deletes them on the server, and offers Undo for a few seconds. */
    fun deleteWithUndo(ids: Set<Long>, call: (ServerClient) -> List<Long>) {
        val client = ServerClient.fromSettings(context) ?: return
        items = items.filterNot { it.id in ids }
        selected = emptySet()
        scope.launch {
            val deleted = try {
                withContext(Dispatchers.IO) { call(client) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = "Could not delete: ${e.describe()}"
                reloadKey++
                return@launch
            }
            snackbar.currentSnackbarData?.dismiss()
            val answer = snackbar.showSnackbar(
                if (deleted.size == 1) "Deleted" else "Deleted ${deleted.size} items",
                actionLabel = "Undo",
                duration = SnackbarDuration.Short,
            )
            if (answer == SnackbarResult.ActionPerformed) {
                try {
                    withContext(Dispatchers.IO) { client.restoreItems(deleted) }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    error = "Could not undo: ${e.describe()}"
                }
                reloadKey++
            }
        }
    }

    fun toggle(id: Long) {
        selected = if (id in selected) selected - id else selected + id
    }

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
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = {
            if (selecting) {
                TopAppBar(
                    title = { Text("${selected.size} selected", maxLines = 1) },
                    navigationIcon = { TextButton(onClick = { selected = emptySet() }) { Text("✕") } },
                    actions = {
                        TextButton(onClick = {
                            selected = if (selected.size == visible.size) emptySet() else visible.map { it.id }.toSet()
                        }) { Text(if (selected.size == visible.size) "None" else "All") }
                        TextButton(onClick = {
                            val text = visible.filter { it.id in selected }.joinToString("\n\n") { item ->
                                item.extraction?.let { "${it.title}\n${it.summary}" } ?: item.body
                            }
                            clipboard.setText(AnnotatedString(text))
                            selected = emptySet()
                        }) { Text("Copy") }
                        TextButton(onClick = { val ids = selected; deleteWithUndo(ids) { it.deleteItems(ids) } }) {
                            Text("Delete", color = MaterialTheme.colorScheme.error)
                        }
                    },
                )
            } else {
                TopAppBar(
                    title = { Text(source.name, maxLines = 1) },
                    navigationIcon = { TextButton(onClick = onBack) { Text("← Back") } },
                    actions = {
                        TextButton(onClick = { reloadKey++ }) { Text("Refresh") }
                        TextButton(onClick = { confirmClear = true }, enabled = items.isNotEmpty()) { Text("Clear all") }
                    },
                )
            }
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
                if (visible.isNotEmpty() && !selecting) {
                    item {
                        Text(
                            "Swipe an item sideways to delete it. Hold one to select several.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }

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
                        items(summaries, key = { it.id }) { item ->
                            DeletableItem(
                                selecting = selecting,
                                selected = item.id in selected,
                                onToggle = { toggle(item.id) },
                                onDelete = { deleteWithUndo(setOf(item.id)) { it.deleteItems(listOf(item.id)) } },
                            ) { SummaryCard(item, selecting, item.id in selected) }
                        }
                    }
                    ViewMode.RAW -> {
                        if (items.isEmpty() && !loading) item { Text("No stored messages yet.") }
                        items(items, key = { it.id }) { item ->
                            DeletableItem(
                                selecting = selecting,
                                selected = item.id in selected,
                                onToggle = { toggle(item.id) },
                                onDelete = { deleteWithUndo(setOf(item.id)) { it.deleteItems(listOf(item.id)) } },
                            ) { RawCard(item, selecting, item.id in selected) }
                        }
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
    if (confirmClear) {
        AlertDialog(
            onDismissRequest = { confirmClear = false },
            title = { Text("Delete everything from ${source.name}?") },
            text = {
                Text(
                    "Deletes all collected items of this ${kindLabel(source.kind).lowercase()}: summaries, raw messages and " +
                        "explored links. The source and its settings stay, and new items keep arriving. " +
                        "Deleted items are not collected again. You can undo for a few seconds.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmClear = false
                    deleteWithUndo(items.map { it.id }.toSet()) { it.clearItems(source.id) }
                }) { Text("Delete all", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { confirmClear = false }) { Text("Cancel") } },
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

/**
 * Wraps an item card: swipe it left or right to delete, hold it to start selecting,
 * and while selecting, a tap toggles it.
 */
@Composable
private fun DeletableItem(
    selecting: Boolean,
    selected: Boolean,
    onToggle: () -> Unit,
    onDelete: () -> Unit,
    content: @Composable () -> Unit,
) {
    val haptics = LocalHapticFeedback.current
    val state = rememberSwipeToDismissBoxState()
    LaunchedEffect(state.currentValue) {
        if (state.currentValue != SwipeToDismissBoxValue.Settled) onDelete()
    }
    SwipeToDismissBox(
        state = state,
        gesturesEnabled = !selecting,
        backgroundContent = {
            val toRight = state.dismissDirection == SwipeToDismissBoxValue.StartToEnd
            Box(
                Modifier.fillMaxSize().background(MaterialTheme.colorScheme.errorContainer, CardDefaults.shape)
                    .padding(horizontal = 20.dp),
                contentAlignment = if (toRight) Alignment.CenterStart else Alignment.CenterEnd,
            ) {
                Text("Delete", color = MaterialTheme.colorScheme.onErrorContainer, fontWeight = FontWeight.SemiBold)
            }
        },
    ) {
        Box(
            Modifier.combinedClickable(
                onClick = { if (selecting) onToggle() },
                onLongClick = {
                    haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                    onToggle()
                },
            ),
        ) { content() }
    }
}

@Composable
private fun SelectBox(selecting: Boolean, selected: Boolean) {
    if (selecting) Checkbox(checked = selected, onCheckedChange = null)
}

@Composable
private fun selectedColors(selected: Boolean, normal: Color) =
    CardDefaults.cardColors(containerColor = if (selected) MaterialTheme.colorScheme.primaryContainer else normal)

@Composable
private fun SummaryCard(item: Item, selecting: Boolean = false, selected: Boolean = false) {
    val e = item.extraction ?: return
    val uriHandler = LocalUriHandler.current
    Card(Modifier.fillMaxWidth(), colors = selectedColors(selected, MaterialTheme.colorScheme.surfaceContainerHighest)) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SelectBox(selecting, selected)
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
private fun RawCard(item: Item, selecting: Boolean = false, selected: Boolean = false) {
    val t = item.triage
    val (verdict, color) = when {
        t == null -> "Waiting for AI analysis…" to MaterialTheme.colorScheme.onSurfaceVariant
        t.relevant -> "Kept · ${categoryLabel(t.category)} · ${(t.confidence * 100).toInt()}% — ${t.reason}" to
            MaterialTheme.colorScheme.primary
        else -> "Skipped — ${t.reason}" to MaterialTheme.colorScheme.onSurfaceVariant
    }
    Card(Modifier.fillMaxWidth(), colors = selectedColors(selected, MaterialTheme.colorScheme.surfaceVariant)) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                SelectBox(selecting, selected)
                Text(item.author ?: "unknown", fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                Text(
                    formatServerTime(item.publishedAt ?: item.collectedAt).orEmpty(),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            Text(item.body, style = MaterialTheme.typography.bodyMedium)
            Text(verdict, style = MaterialTheme.typography.bodySmall, color = if (color == Color.Unspecified) Color.Gray else color)
        }
    }
}
