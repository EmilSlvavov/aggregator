package app.aggregator.listener.capture

import android.app.Notification
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import java.security.MessageDigest

/** Messaging apps whose notifications are captured, mapped to the server's source kind. */
object WatchedApps {
    val kinds: Map<String, String> = mapOf(
        "com.facebook.orca" to "messenger",
        "com.facebook.mlite" to "messenger",
        "com.whatsapp" to "whatsapp",
        "org.telegram.messenger" to "telegram",
        "com.viber.voip" to "viber",
    )

    fun label(kind: String): String = when (kind) {
        "messenger" -> "Messenger"
        "whatsapp" -> "WhatsApp"
        "telegram" -> "Telegram"
        "viber" -> "Viber"
        else -> kind
    }
}

data class ParsedMessage(
    val conversation: String,
    val isGroup: Boolean,
    val sender: String?,
    val text: String,
    val postedAt: Long,
) {
    fun dedupKey(packageName: String): String {
        val raw = "$packageName|$conversation|$sender|$postedAt|$text"
        return MessageDigest.getInstance("SHA-256").digest(raw.toByteArray())
            .joinToString("") { "%02x".format(it) }
    }
}

object NotificationParser {

    /**
     * Extracts chat messages from a notification.
     *
     * Messaging apps use MessagingStyle, which carries the conversation title, group flag and
     * the recent messages with sender and timestamp. Each update repeats earlier messages, so
     * callers dedupe by [ParsedMessage.dedupKey]. Falls back to title/text for other styles.
     */
    fun parse(sbn: StatusBarNotification): List<ParsedMessage> {
        val notification = sbn.notification
        if (notification.flags and Notification.FLAG_GROUP_SUMMARY != 0) return emptyList()
        if (notification.flags and Notification.FLAG_ONGOING_EVENT != 0) return emptyList()

        val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(notification)
        if (style != null && style.messages.isNotEmpty()) {
            val title = style.conversationTitle?.toString()?.takeIf { it.isNotBlank() }
            return style.messages.mapNotNull { message ->
                val text = message.text?.toString()?.trim().orEmpty()
                if (text.isEmpty()) return@mapNotNull null
                // A null person means the message was sent by you.
                val sender = message.person?.name?.toString() ?: "Me"
                ParsedMessage(
                    conversation = title ?: sender,
                    isGroup = style.isGroupConversation,
                    sender = sender,
                    text = text,
                    postedAt = message.timestamp.takeIf { it > 0 } ?: sbn.postTime,
                )
            }
        }

        val extras = notification.extras
        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()?.takeIf { it.isNotBlank() }
            ?: return emptyList()
        val text = (extras.getCharSequence(Notification.EXTRA_BIG_TEXT)
            ?: extras.getCharSequence(Notification.EXTRA_TEXT))?.toString()?.trim().orEmpty()
        if (text.isEmpty()) return emptyList()
        val subText = extras.getCharSequence(Notification.EXTRA_SUB_TEXT)?.toString()?.takeIf { it.isNotBlank() }
        return listOf(
            ParsedMessage(
                conversation = subText ?: title,
                isGroup = subText != null,
                sender = title,
                text = text,
                postedAt = sbn.postTime,
            ),
        )
    }
}
