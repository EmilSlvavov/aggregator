package app.aggregator.listener.ui

import app.aggregator.listener.capture.WatchedApps
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle

private val shortDateTime = DateTimeFormatter.ofLocalizedDateTime(FormatStyle.SHORT)

/** Server ISO timestamp → local short date/time; returns the input unchanged if it can't be parsed. */
fun formatServerTime(iso: String?): String? = iso?.let {
    runCatching { OffsetDateTime.parse(it).atZoneSameInstant(ZoneId.systemDefault()).format(shortDateTime) }
        .getOrDefault(it)
}

fun kindLabel(kind: String): String = when (kind) {
    "classroom" -> "Google Classroom"
    "website" -> "Website"
    else -> WatchedApps.label(kind)
}

private val dateOnly = DateTimeFormatter.ofLocalizedDate(FormatStyle.MEDIUM)
private val dateTime = DateTimeFormatter.ofLocalizedDateTime(FormatStyle.MEDIUM, FormatStyle.SHORT)

/** "2026-12-03T09:00:00" / "2026-12-17" / offset forms → localized text; anything else unchanged. */
fun formatDeadline(raw: String): String {
    val value = raw.trim()
    runCatching { return OffsetDateTime.parse(value).atZoneSameInstant(ZoneId.systemDefault()).format(dateTime) }
    runCatching { return java.time.LocalDateTime.parse(value).format(dateTime) }
    runCatching { return java.time.LocalDate.parse(value).format(dateOnly) }
    return value
}

fun categoryLabel(category: String): String = when (category) {
    "assignment" -> "Assignment"
    "exam" -> "Exam"
    "schedule_change" -> "Schedule change"
    "announcement" -> "Announcement"
    "resource" -> "Resource"
    "deadline" -> "Deadline"
    else -> "Other"
}

const val DEFAULT_INTERESTS =
    "University-related information: announcements, assignments, exams, schedule changes, " +
        "deadlines, learning resources and important links."
