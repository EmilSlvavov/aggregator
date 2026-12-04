package app.aggregator.listener.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.UsageRow
import app.aggregator.listener.upload.UsageSummary
import app.aggregator.listener.upload.WeekShare
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.Locale

private fun money(x: Double) = String.format(Locale.US, if (x < 1) "$%.3f" else "$%.2f", x)
private fun tokens(n: Long) = when {
    n >= 1_000_000 -> String.format(Locale.US, "%.1fM", n / 1_000_000.0)
    n >= 1_000 -> String.format(Locale.US, "%.0fk", n / 1_000.0)
    else -> n.toString()
}

/** Settings card: what the AI used, by source and by kind of work. */
@Composable
fun UsageCard() {
    val context = LocalContext.current
    var days by remember { mutableIntStateOf(7) }
    var reload by remember { mutableIntStateOf(0) }
    var summary by remember { mutableStateOf<UsageSummary?>(null) }
    var error by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(days, reload) {
        val client = ServerClient.fromSettings(context) ?: return@LaunchedEffect
        try {
            summary = withContext(Dispatchers.IO) { client.usage(days) }
            error = null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = e.describe()
        }
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("AI usage", style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
                TextButton(onClick = { reload++ }) { Text("Refresh") }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf(1 to "Today", 7 to "7 days", 30 to "30 days").forEach { (d, label) ->
                    FilterChip(selected = days == d, onClick = { days = d }, label = { Text(label) })
                }
            }
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            val s = summary
            if (s == null && error == null) Text("Loading…", style = MaterialTheme.typography.bodySmall)
            if (s != null) {
                s.week?.let { WeekLine(it) }
                if (s.users.size > 1) {
                    Text("Everyone this week", style = MaterialTheme.typography.labelMedium)
                    s.users.forEach { u ->
                        val cap = u.week.capUsd?.let { " of ${money(it)}" } ?: " · no cap"
                        Text(
                            "${u.name}: ${money(u.week.spentUsd)}$cap" + if (u.week.paused) " · paused" else "",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
                Text(
                    "${money(s.costUsd)} · ${s.calls} AI calls · ${tokens(s.inputTokens)} tokens in, ${tokens(s.outputTokens)} out",
                    fontWeight = FontWeight.SemiBold,
                )
                if (s.calls == 0) {
                    Text("No AI calls in this period yet.", style = MaterialTheme.typography.bodySmall)
                } else {
                    Section("By source", s.bySource, s.costUsd)
                    Section("By kind of work", s.byPurpose, s.costUsd)
                }
            }
            Text(
                "Dollars are API-equivalent cost: how heavily the calls count against the Claude plan's limit, not a bill. " +
                    "Anthropic doesn't publish how big the weekly limit is, so compare with Claude's usage page. " +
                    "Grades and duplicates use no AI.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** This week's AI use against the person's weekly share. */
@Composable
private fun WeekLine(w: WeekShare) {
    val cap = w.capUsd
    if (cap == null) {
        Text("This week: ${money(w.spentUsd)} (no weekly cap) · week resets ${w.resetsLabel}",
            style = MaterialTheme.typography.bodySmall)
        return
    }
    val pct = if (cap > 0) (w.spentUsd / cap).coerceIn(0.0, 1.0) else 1.0
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            if (w.paused) "AI paused until ${w.resetsLabel}: this week's share is used up"
            else "Your weekly AI share: ${money(w.spentUsd)} of ${money(cap)} (${(pct * 100).toInt()}%)",
            fontWeight = FontWeight.SemiBold,
            color = if (w.paused) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
        )
        LinearProgressIndicator(progress = { pct.toFloat() }, modifier = Modifier.fillMaxWidth(), drawStopIndicator = {})
        Text(
            if (w.paused) "Messages, posts and grades are still collected and readable; summaries and alerts resume then."
            else "${w.capPercent?.let { String.format(Locale.US, "%.0f", it) }}% of the shared Claude plan (estimated). " +
                "Resets ${w.resetsLabel}.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun Section(title: String, rows: List<UsageRow>, total: Double) {
    Text(title, style = MaterialTheme.typography.labelMedium)
    rows.forEach { row ->
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row {
                Text(row.label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, maxLines = 1)
                Text("${money(row.costUsd)} · ${row.calls}", style = MaterialTheme.typography.bodySmall)
            }
            LinearProgressIndicator(
                progress = { if (total > 0) (row.costUsd / total).toFloat() else 0f },
                modifier = Modifier.fillMaxWidth(),
                drawStopIndicator = {},
            )
        }
    }
}
