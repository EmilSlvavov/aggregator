package app.aggregator.listener.capture

import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import app.aggregator.listener.ListenerApp
import app.aggregator.listener.data.CapturedMessage
import app.aggregator.listener.upload.Settings
import app.aggregator.listener.upload.UploadWorker
import kotlinx.coroutines.launch

/**
 * Bound by Android once you grant "Notification access". Android itself keeps it running and
 * calls [onNotificationPosted] for every new notification: this is the event-driven trigger.
 */
class MessageListenerService : NotificationListenerService() {

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val kind = WatchedApps.kinds[sbn.packageName] ?: return
        val parsed = try {
            NotificationParser.parse(sbn)
        } catch (e: RuntimeException) {
            Log.w(TAG, "could not parse notification from ${sbn.packageName}", e)
            return
        }
        if (parsed.isEmpty()) return
        rememberChat(kind, sbn, parsed)

        val app = applicationContext as ListenerApp
        app.appScope.launch {
            val dao = app.database.messages()
            var newCount = 0
            for (message in parsed) {
                val id = dao.insert(
                    CapturedMessage(
                        dedupKey = message.dedupKey(sbn.packageName),
                        packageName = sbn.packageName,
                        sourceKind = kind,
                        conversation = message.conversation,
                        isGroup = message.isGroup,
                        sender = message.sender,
                        text = message.text,
                        postedAt = message.postedAt,
                        capturedAt = System.currentTimeMillis(),
                    ),
                )
                if (id != -1L) newCount++
            }
            if (newCount > 0 && Settings(app).isUploadConfigured) {
                UploadWorker.enqueue(app)
            }
        }
    }

    /** Chats whose notifications are still on screen can be opened from the app right away. */
    override fun onListenerConnected() {
        val active = try {
            activeNotifications ?: return
        } catch (e: RuntimeException) {
            return
        }
        for (sbn in active) {
            val kind = WatchedApps.kinds[sbn.packageName] ?: continue
            val parsed = runCatching { NotificationParser.parse(sbn) }.getOrNull() ?: continue
            rememberChat(kind, sbn, parsed)
        }
    }

    private fun rememberChat(kind: String, sbn: StatusBarNotification, parsed: List<ParsedMessage>) {
        parsed.map { it.conversation }.distinct().filter { it != "Me" }.forEach { ChatLinks.remember(kind, it, sbn.notification.contentIntent) }
    }

    private companion object {
        const val TAG = "MessageListener"
    }
}
