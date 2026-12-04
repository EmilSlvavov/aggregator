package app.aggregator.listener.capture

import android.app.ActivityOptions
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import java.util.concurrent.ConcurrentHashMap

/**
 * Opens a chat in its own app (Messenger, WhatsApp, Telegram, Viber).
 *
 * These apps don't offer a link to a conversation, but every chat notification carries the
 * action the app itself runs when you tap it, which opens exactly that chat. The listener
 * remembers the latest one per chat; tapping an item replays it. Android keeps these only in
 * memory, so after a phone restart a chat opens again once it has shown a notification (the
 * notifications still on screen are picked up at once). Without one, the app opens at its chat list.
 */
object ChatLinks {
    private const val TAG = "ChatLinks"

    private val actions = ConcurrentHashMap<String, PendingIntent>()

    private val packages: Map<String, List<String>> =
        WatchedApps.kinds.entries.groupBy({ it.value }, { it.key })

    private fun key(kind: String, conversation: String) = "$kind|${conversation.trim().lowercase()}"

    fun remember(kind: String, conversation: String, action: PendingIntent?) {
        if (action != null && conversation.isNotBlank()) actions[key(kind, conversation)] = action
    }

    fun isChat(kind: String): Boolean = kind in packages

    enum class Opened { CHAT, APP, NOT_INSTALLED }

    fun open(context: Context, kind: String, conversation: String): Opened {
        val k = key(kind, conversation)
        actions[k]?.let { action ->
            try {
                action.send(context, 0, null, null, null, null, startOptions())
                return Opened.CHAT
            } catch (e: PendingIntent.CanceledException) {
                actions.remove(k, action)   // the app withdrew it; fall back to opening the app
            } catch (e: RuntimeException) {
                Log.w(TAG, "could not open the chat", e)
            }
        }
        for (pkg in packages[kind].orEmpty()) {
            val launch = context.packageManager.getLaunchIntentForPackage(pkg) ?: continue
            val started = runCatching { context.startActivity(launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            if (started.isSuccess) return Opened.APP
        }
        return Opened.NOT_INSTALLED
    }

    /** Android 14+ only lets another app's notification action open a screen when the sender allows it. */
    @Suppress("DEPRECATION")
    private fun startOptions() = when {
        Build.VERSION.SDK_INT >= 36 -> ActivityOptions.makeBasic()
            .setPendingIntentBackgroundActivityStartMode(ActivityOptions.MODE_BACKGROUND_ACTIVITY_START_ALLOW_IF_VISIBLE)
            .toBundle()
        Build.VERSION.SDK_INT >= 34 -> ActivityOptions.makeBasic()
            .setPendingIntentBackgroundActivityStartMode(ActivityOptions.MODE_BACKGROUND_ACTIVITY_START_ALLOWED)
            .toBundle()
        else -> null
    }
}
