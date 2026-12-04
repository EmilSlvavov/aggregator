package app.aggregator.listener.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import app.aggregator.listener.push.PushManager
import app.aggregator.listener.upload.Invite
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.ServerException
import app.aggregator.listener.upload.Settings
import app.aggregator.listener.upload.UploadWorker
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException

private const val TAILSCALE_PACKAGE = "com.tailscale.ipn"

private fun openTailscale(context: Context) {
    val launch = context.packageManager.getLaunchIntentForPackage(TAILSCALE_PACKAGE)
    val intent = launch ?: Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=$TAILSCALE_PACKAGE"))
    runCatching { context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
        .onFailure {
            runCatching {
                context.startActivity(
                    Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=$TAILSCALE_PACKAGE"))
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                )
            }
        }
}

private enum class JoinStep { CONFIRM, WORKING, UNREACHABLE, DONE, FAILED }

/**
 * Connects this phone with an invite: saves the server and token, checks them, and turns on
 * uploads and push notifications. Nothing changes until "Join" is tapped.
 */
@Composable
fun JoinDialog(invite: Invite, onDismiss: () -> Unit, onJoined: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var step by remember { mutableStateOf(JoinStep.CONFIRM) }
    var lines by remember { mutableStateOf(listOf<String>()) }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    val current = remember { Settings(context) }
    val replacing = current.apiToken.isNotBlank() && current.apiToken != invite.token

    fun join() {
        step = JoinStep.WORKING
        lines = listOf("Connecting…")
        scope.launch {
            val client = ServerClient(invite.server, invite.token)
            val me = try {
                withContext(Dispatchers.IO) { client.me() }
            } catch (e: CancellationException) {
                throw e
            } catch (e: ServerException) {
                lines = listOf(
                    if (e.code == 401) "❌ The server doesn't accept this invite. Ask for a new one (it may have been replaced)."
                    else "❌ ${e.describe()}",
                )
                step = JoinStep.FAILED
                return@launch
            } catch (e: IOException) {
                step = JoinStep.UNREACHABLE
                return@launch
            }
            val settings = Settings(context)
            settings.serverUrl = invite.server
            settings.apiToken = invite.token
            settings.uploadEnabled = true
            UploadWorker.enqueue(context)
            lines = listOf("✅ Connected as ${me.name}", "Setting up notifications…")
            if (Build.VERSION.SDK_INT >= 33) permission.launch(Manifest.permission.POST_NOTIFICATIONS)
            val push = try {
                withContext(Dispatchers.IO) {
                    val config = client.appConfig().firebase
                        ?: return@withContext "⚠️ Push notifications aren't set up on the server."
                    PushManager.enable(context, client, config)
                    "✅ Notifications on" + if (client.testPush() > 0) " (a test notification is on its way)" else ""
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                "⚠️ Notifications: ${e.describe()}. Try Settings → Push notifications → Enable & test."
            }
            lines = listOf("✅ Connected as ${me.name}", push)
            step = JoinStep.DONE
        }
    }

    AlertDialog(
        onDismissRequest = { if (step != JoinStep.WORKING) onDismiss() },
        title = {
            Text(
                when (step) {
                    JoinStep.CONFIRM -> "Join this server?"
                    JoinStep.UNREACHABLE -> "Can't reach the server"
                    JoinStep.DONE -> "You're in"
                    JoinStep.FAILED -> "Couldn't join"
                    JoinStep.WORKING -> "Joining…"
                },
            )
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                when (step) {
                    JoinStep.CONFIRM -> {
                        Text((invite.name?.let { "Invite for $it to " } ?: "Invite to ") + invite.server)
                        if (replacing) {
                            Text(
                                "This phone is connected to a server already. Joining replaces that connection " +
                                    "(nothing is deleted on either server).",
                                color = MaterialTheme.colorScheme.error,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                        Text("Only join with an invite from someone you know.", style = MaterialTheme.typography.bodySmall)
                    }
                    JoinStep.UNREACHABLE -> Text(
                        "The server is only reachable through Tailscale. Open Tailscale, make sure it's on and " +
                            "signed in, and that you accepted the invite to the server (it should be listed as " +
                            "\"aggregator\"). Then tap Try again.",
                    )
                    JoinStep.DONE -> {
                        lines.forEach { Text(it) }
                        Text(
                            "Next: Settings → Setup → Grant access so chat messages are captured, then add your " +
                                "chats, courses or websites in Sources.",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                    else -> lines.forEach { Text(it) }
                }
            }
        },
        confirmButton = {
            when (step) {
                JoinStep.CONFIRM -> TextButton(onClick = { join() }) { Text("Join") }
                JoinStep.UNREACHABLE -> TextButton(onClick = { join() }) { Text("Try again") }
                JoinStep.DONE -> TextButton(onClick = onJoined) { Text("Done") }
                JoinStep.FAILED -> TextButton(onClick = onDismiss) { Text("Close") }
                JoinStep.WORKING -> {}
            }
        },
        dismissButton = {
            when (step) {
                JoinStep.CONFIRM -> TextButton(onClick = onDismiss) { Text("Cancel") }
                JoinStep.UNREACHABLE -> TextButton(onClick = { openTailscale(context) }) { Text("Open Tailscale") }
                else -> {}
            }
        },
    )
}
