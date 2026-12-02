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

    private companion object {
        const val TAG = "MessageListener"
    }
}
