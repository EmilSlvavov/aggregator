package app.aggregator.listener.ui

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import app.aggregator.listener.push.PushManager
import app.aggregator.listener.upload.Invite
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.Source
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

class MainActivity : ComponentActivity() {
    /** Source to open, set when a push notification is tapped. */
    private val deepLink = mutableStateOf<Long?>(null)
    /** Invite opened from a link (the server's /join page). */
    private val invite = mutableStateOf<Invite?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        handle(intent)
        setContent {
            MaterialTheme(colorScheme = if (isSystemInDarkTheme()) darkColorScheme() else lightColorScheme()) {
                Surface(Modifier.fillMaxSize()) { AppRoot(deepLink, invite) }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    private fun handle(intent: Intent?) {
        intent?.getStringExtra(PushManager.EXTRA_SOURCE_ID)?.toLongOrNull()?.let { deepLink.value = it }
        Invite.fromUri(intent?.data)?.let { invite.value = it }
    }
}

private enum class Tab(val label: String, val icon: String) { SOURCES("Sources", "📚"), SETTINGS("Settings", "⚙️") }

@Composable
private fun AppRoot(deepLink: MutableState<Long?>, invite: MutableState<Invite?>) {
    val context = LocalContext.current
    var tab by rememberSaveable { mutableStateOf(Tab.SOURCES) }
    var openSource by remember { mutableStateOf<Source?>(null) }
    var adding by rememberSaveable { mutableStateOf(false) }
    var capturing by remember { mutableStateOf<Source?>(null) }
    var settingsVersion by remember { mutableIntStateOf(0) }  // redraws Settings after joining a server

    invite.value?.let { inv ->
        JoinDialog(
            invite = inv,
            onDismiss = { invite.value = null },
            onJoined = {
                invite.value = null
                openSource = null
                adding = false
                capturing = null
                settingsVersion++
                tab = Tab.SETTINGS
            },
        )
    }

    val pendingId = deepLink.value
    LaunchedEffect(pendingId) {
        if (pendingId == null) return@LaunchedEffect
        val client = ServerClient.fromSettings(context) ?: return@LaunchedEffect
        val found = runCatching { withContext(Dispatchers.IO) { client.sources() } }.getOrNull()?.find { it.id == pendingId }
        if (found != null) {
            adding = false
            openSource = found
        }
        deepLink.value = null
    }

    val capture = capturing
    if (capture != null) {
        BackHandler { capturing = null }
        Box(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding()) {
            WebCaptureScreen(source = capture, onBack = { capturing = null })
        }
        return
    }
    val source = openSource
    if (source != null) {
        BackHandler { openSource = null }
        Box(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding()) {
            ChatDetailScreen(initial = source, onBack = { openSource = null }, onCapture = { capturing = it })
        }
        return
    }
    if (adding) {
        BackHandler { adding = false }
        Box(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding()) {
            AddSourcesScreen(onBack = { adding = false })
        }
        return
    }

    Column(Modifier.fillMaxSize().statusBarsPadding()) {
        Box(Modifier.weight(1f).fillMaxWidth()) {
            when (tab) {
                Tab.SOURCES -> ChatsScreen(onOpen = { openSource = it }, onAdd = { adding = true })
                Tab.SETTINGS -> key(settingsVersion) { DeviceScreen(onInvite = { invite.value = it }) }
            }
        }
        NavigationBar {
            Tab.entries.forEach { entry ->
                NavigationBarItem(
                    selected = tab == entry,
                    onClick = { tab = entry },
                    icon = { Text(entry.icon) },
                    label = { Text(entry.label) },
                )
            }
        }
    }
}
