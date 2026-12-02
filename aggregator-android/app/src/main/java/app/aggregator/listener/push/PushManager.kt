package app.aggregator.listener.push

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import app.aggregator.listener.ListenerApp
import app.aggregator.listener.ui.MainActivity
import app.aggregator.listener.upload.FirebaseConfig
import app.aggregator.listener.upload.ServerClient
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import org.json.JSONObject
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * Push notifications without a google-services.json in the app: the Firebase client config
 * comes from your server (/app-config) and is cached, so Firebase starts on every app launch.
 */
object PushManager {
    const val CHANNEL_ID = "findings"
    const val EXTRA_SOURCE_ID = "source_id"
    private const val PREFS = "push"
    private const val KEY_CONFIG = "firebase_config"

    fun initFromCache(context: Context) {
        createChannel(context)
        cachedConfig(context)?.let { start(context, it) }
    }

    fun isStarted(context: Context): Boolean = FirebaseApp.getApps(context).isNotEmpty()

    /** Fetches config from the server, starts Firebase and registers this phone. */
    suspend fun enable(context: Context, client: ServerClient, config: FirebaseConfig) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_CONFIG, config.toJson().toString()).apply()
        start(context, config)
        val token = currentToken()
        client.registerDevice(token)
    }

    private fun start(context: Context, config: FirebaseConfig) {
        if (FirebaseApp.getApps(context).isNotEmpty()) return
        val options = FirebaseOptions.Builder()
            .setProjectId(config.projectId)
            .setGcmSenderId(config.senderId)
            .setApplicationId(config.appId)
            .setApiKey(config.apiKey)
            .build()
        FirebaseApp.initializeApp(context.applicationContext, options)
    }

    private suspend fun currentToken(): String = suspendCancellableCoroutine { cont ->
        FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
            if (task.isSuccessful && task.result != null) cont.resume(task.result)
            else cont.resumeWithException(task.exception ?: IllegalStateException("no FCM token"))
        }
    }

    /** Called by [PushService] when Firebase rotates the token. */
    fun onNewToken(context: Context, token: String) {
        val app = context.applicationContext as ListenerApp
        app.appScope.launch {
            runCatching { ServerClient.fromSettings(app)?.registerDevice(token) }
        }
    }

    fun show(context: Context, title: String, body: String, sourceId: String?) {
        createChannel(context)
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            if (!sourceId.isNullOrBlank()) putExtra(EXTRA_SOURCE_ID, sourceId)
        }
        val pending = PendingIntent.getActivity(
            context, (sourceId ?: "0").hashCode(), intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.sym_action_chat)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(pending)
            .build()
        NotificationManagerCompat.from(context).notify(System.currentTimeMillis().toInt(), notification)
    }

    private fun createChannel(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        if (manager.getNotificationChannel(CHANNEL_ID) == null) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "New valuable information", NotificationManager.IMPORTANCE_HIGH),
            )
        }
    }

    private fun cachedConfig(context: Context): FirebaseConfig? {
        val raw = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_CONFIG, null) ?: return null
        return runCatching {
            val j = JSONObject(raw)
            FirebaseConfig(j.getString("project_id"), j.getString("sender_id"), j.getString("app_id"), j.getString("api_key"))
        }.getOrNull()
    }

    private fun FirebaseConfig.toJson() = JSONObject()
        .put("project_id", projectId).put("sender_id", senderId).put("app_id", appId).put("api_key", apiKey)
}
