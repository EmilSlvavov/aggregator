package app.aggregator.listener.ui

import android.app.Activity
import androidx.activity.compose.LocalActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.IntentSenderRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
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
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aggregator.listener.upload.AppConfig
import app.aggregator.listener.upload.Course
import app.aggregator.listener.upload.GoogleAccount
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.describe
import com.google.android.gms.auth.api.identity.AuthorizationRequest
import com.google.android.gms.auth.api.identity.AuthorizationResult
import com.google.android.gms.auth.api.identity.Identity
import com.google.android.gms.common.api.Scope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Connect Google and pick Classroom courses with checkboxes. Chats need no setup here. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AddSourcesScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val activity = LocalActivity.current
    val scope = rememberCoroutineScope()
    var reloadKey by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var config by remember { mutableStateOf<AppConfig?>(null) }
    var accounts by remember { mutableStateOf<List<GoogleAccount>>(emptyList()) }
    var courses by remember { mutableStateOf<List<Course>>(emptyList()) }
    var selected by remember { mutableStateOf(setOf<String>()) }

    LaunchedEffect(reloadKey) {
        val client = ServerClient.fromSettings(context) ?: run { message = "Set the server in Settings first."; return@LaunchedEffect }
        loading = true
        try {
            withContext(Dispatchers.IO) {
                config = client.appConfig()
                if (config?.googleWebClientId != null) {
                    accounts = client.googleAccounts()
                    courses = if (accounts.isNotEmpty()) client.courses() else emptyList()
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            message = e.describe()
        } finally {
            loading = false
        }
    }

    fun sendCode(result: AuthorizationResult) {
        val code = result.serverAuthCode
        if (code == null) {
            message = "Google did not return an authorization code. Try again."
            return
        }
        val client = ServerClient.fromSettings(context) ?: return
        scope.launch {
            message = try {
                val email = withContext(Dispatchers.IO) { client.googleConnect(code) }
                reloadKey++
                "✅ Connected $email"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                "❌ ${e.describe()}"
            }
        }
    }

    val consent = rememberLauncherForActivityResult(ActivityResultContracts.StartIntentSenderForResult()) { res ->
        if (res.resultCode == Activity.RESULT_OK && activity != null) {
            runCatching { Identity.getAuthorizationClient(activity).getAuthorizationResultFromIntent(res.data) }
                .onSuccess { sendCode(it) }
                .onFailure { message = "❌ Google sign-in failed: ${it.message}" }
        } else {
            message = "Google sign-in was cancelled."
        }
    }

    fun connectGoogle() {
        val cfg = config ?: return
        val clientId = cfg.googleWebClientId ?: return
        if (activity == null) return
        val request = AuthorizationRequest.builder()
            .setRequestedScopes(cfg.googleScopes.map { Scope(it) })
            .requestOfflineAccess(clientId, true)
            .build()
        Identity.getAuthorizationClient(activity).authorize(request)
            .addOnSuccessListener { result ->
                val pending = result.pendingIntent
                if (result.hasResolution() && pending != null) {
                    consent.launch(IntentSenderRequest.Builder(pending.intentSender).build())
                } else {
                    sendCode(result)
                }
            }
            .addOnFailureListener { message = "❌ Google sign-in failed: ${it.message}" }
    }

    fun addSelected() {
        val client = ServerClient.fromSettings(context) ?: return
        val chosen = courses.filter { it.id in selected && it.sourceId == null }
        scope.launch {
            message = try {
                withContext(Dispatchers.IO) { chosen.forEach { client.addCourse(it) } }
                selected = emptySet()
                reloadKey++
                "✅ Added ${chosen.size} course(s). Recent posts are being fetched and analysed."
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                "❌ ${e.describe()}"
            }
        }
    }

    Scaffold(
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = { Text("Add sources") },
                navigationIcon = { TextButton(onClick = onBack) { Text("← Back") } },
            )
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
            LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                item {
                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text("Chats (Messenger, WhatsApp, Telegram, Viber)", style = MaterialTheme.typography.titleMedium)
                            Text(
                                "Nothing to set up: a chat appears in the Chats list after its first message arrives. " +
                                    "Turn it on there.",
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                }
                item { WebsiteCard() }
                item {
                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("Google Classroom", style = MaterialTheme.typography.titleMedium)
                            val cfg = config
                            when {
                                cfg == null -> Text(if (loading) "Loading…" else "Unavailable", style = MaterialTheme.typography.bodySmall)
                                cfg.googleWebClientId == null -> Text(
                                    "Google is not set up on the server yet (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET, see README).",
                                    style = MaterialTheme.typography.bodySmall,
                                )
                                else -> {
                                    accounts.forEach { acc ->
                                        Row(verticalAlignment = Alignment.CenterVertically) {
                                            Column(Modifier.weight(1f)) {
                                                Text(acc.email, fontWeight = FontWeight.SemiBold)
                                                Text(acc.status, style = MaterialTheme.typography.bodySmall)
                                            }
                                            TextButton(onClick = {
                                                val client = ServerClient.fromSettings(context) ?: return@TextButton
                                                scope.launch {
                                                    runCatching { withContext(Dispatchers.IO) { client.googleDisconnect(acc.id) } }
                                                    reloadKey++
                                                }
                                            }) { Text("Disconnect", color = MaterialTheme.colorScheme.error) }
                                        }
                                    }
                                    Button(onClick = { connectGoogle() }) {
                                        Text(if (accounts.isEmpty()) "Connect Google account" else "Connect another account")
                                    }
                                    Text(
                                        "Read-only access: courses, posts, assignments, materials, and the sender " +
                                            "of emails (to spot Classroom notifications fast). Google will warn that " +
                                            "the app is unverified: it's your own app, choose Advanced → Continue.",
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                }
                            }
                        }
                    }
                }
                message?.let { m -> item { Text(m) } }
                if (courses.isNotEmpty()) {
                    item { Text("Your courses", style = MaterialTheme.typography.titleMedium) }
                    items(courses, key = { it.id }) { course ->
                        val added = course.sourceId != null
                        Card(
                            Modifier.fillMaxWidth().clickable(enabled = !added) {
                                selected = if (course.id in selected) selected - course.id else selected + course.id
                            },
                        ) {
                            Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                                Checkbox(
                                    checked = added || course.id in selected,
                                    enabled = !added,
                                    onCheckedChange = {
                                        selected = if (it) selected + course.id else selected - course.id
                                    },
                                )
                                Column(Modifier.weight(1f)) {
                                    Text(course.name, fontWeight = FontWeight.SemiBold)
                                    Text(
                                        listOfNotNull(course.section, if (added) "already added" else null, course.accountEmail)
                                            .joinToString(" · "),
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                }
                            }
                        }
                    }
                    item {
                        OutlinedButton(onClick = { addSelected() }, enabled = selected.isNotEmpty()) {
                            Text("Add ${selected.size} selected course(s)")
                        }
                    }
                }
            }
        }
    }
}
