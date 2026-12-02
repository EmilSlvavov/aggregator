package app.aggregator.listener.push

import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage

/** Receives data messages from the server and shows them as notifications. */
class PushService : FirebaseMessagingService() {

    override fun onNewToken(token: String) {
        PushManager.onNewToken(this, token)
    }

    override fun onMessageReceived(message: RemoteMessage) {
        val data = message.data
        val title = data["title"] ?: message.notification?.title ?: "New valuable information"
        val body = data["body"] ?: message.notification?.body ?: ""
        PushManager.show(this, title, body, data["source_id"])
    }
}
