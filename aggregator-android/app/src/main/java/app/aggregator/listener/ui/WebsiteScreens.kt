package app.aggregator.listener.ui

import android.annotation.SuppressLint
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import app.aggregator.listener.upload.ServerClient
import app.aggregator.listener.upload.Source
import app.aggregator.listener.upload.describe
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** "Add sources" card: watch a website's news. */
@Composable
fun WebsiteCard() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var url by remember { mutableStateOf("") }
    var interests by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Website", style = MaterialTheme.typography.titleMedium)
            Text(
                "Watches a site's news (e.g. your university or faculty). New posts and the PDFs they link to are " +
                    "read and filtered by the AI. On the first check, older posts are pre-filtered by headline.",
                style = MaterialTheme.typography.bodySmall,
            )
            OutlinedTextField(
                value = url, onValueChange = { url = it }, singleLine = true,
                label = { Text("Address, e.g. uni-plovdiv.bg") }, modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = interests, onValueChange = { interests = it },
                label = { Text("What to look for (optional)") },
                placeholder = { Text("scholarships, internships, news for my major…") },
                modifier = Modifier.fillMaxWidth(), minLines = 2,
            )
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            Button(
                enabled = url.isNotBlank() && !busy,
                onClick = {
                    val client = ServerClient.fromSettings(context) ?: return@Button
                    busy = true
                    scope.launch {
                        message = try {
                            val (source, note) = withContext(Dispatchers.IO) { client.addWebsite(url.trim(), interests.trim()) }
                            url = ""
                            if (source.checkedFromPhone) {
                                "✅ Added ${source.name}. ${note?.replaceFirstChar { it.uppercase() } ?: "This site"}: " +
                                    "open it in Sources and tap Check to read it from the phone."
                            } else {
                                "✅ Added ${source.name}. The first check is running; posts appear as the AI reads them."
                            }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            "❌ ${e.describe()}"
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text("Add website") }
            message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        }
    }
}

private val CHALLENGE = Regex("just a moment|performing security verification|checking your browser|verify you are human", RegexOption.IGNORE_CASE)

/**
 * Checks a site that blocks automated visitors: the page opens here, in front of you, like in a browser.
 * Once you are past the site's check, the app sends the news page and then each new post you see
 * flipping by to the server. If the site asks you to tick a box, you do it yourself.
 */
@OptIn(ExperimentalMaterial3Api::class)
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun WebCaptureScreen(source: Source, onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val client = remember { ServerClient.fromSettings(context) }
    var status by remember { mutableStateOf("Opening ${source.captureUrl ?: "the site"}…") }
    var working by remember { mutableStateOf(true) }
    var finished by remember { mutableStateOf(false) }

    // Capture state lives outside composition: WebViewClient callbacks drive it.
    val state = remember {
        object {
            var queue: List<JSONObject> = emptyList()
            var index = -1          // -1 = waiting for the news list
            var busy = false
            var saved = 0
            var lastHandledUrl: String? = null
        }
    }

    fun readHtml(view: WebView, then: (String) -> Unit) {
        view.evaluateJavascript("document.documentElement.outerHTML") { raw ->
            val html = runCatching { JSONArray("[$raw]").getString(0) }.getOrDefault("")
            then(html)
        }
    }

    fun openNext(view: WebView) {
        state.index += 1
        if (state.index >= state.queue.size) {
            working = false
            finished = true
            status = if (state.saved == 0) "Done: nothing new to read." else
                "Done: saved ${state.saved} new post(s). The AI is reading them now; they appear in the source."
            return
        }
        val post = state.queue[state.index]
        status = "Reading ${state.index + 1} of ${state.queue.size}: ${post.optString("title")}"
        view.loadUrl(post.getString("url"))
    }

    fun onPage(view: WebView, url: String) {
        if (client == null || state.busy || finished) return
        if (url == state.lastHandledUrl) return
        state.busy = true
        readHtml(view) { html ->
            val title = view.title.orEmpty()
            if (CHALLENGE.containsMatchIn(title) || CHALLENGE.containsMatchIn(html.take(5000))) {
                status = "Waiting for the site's check… If it shows a box, tap it."
                state.busy = false
                return@readHtml
            }
            scope.launch {
                try {
                    if (state.index < 0) {
                        status = "Looking for new posts…"
                        val answer = withContext(Dispatchers.IO) { client.captureList(source.id, url, html) }
                        if (!answer.ready) {
                            status = answer.reason ?: "Waiting for the news page…"
                            return@launch
                        }
                        state.lastHandledUrl = url
                        state.queue = answer.fetch
                        if (answer.skipped > 0) status = "${answer.skipped} older post(s) skipped by headline."
                        delay(600)
                        openNext(view)
                    } else {
                        val post = state.queue[state.index]
                        state.lastHandledUrl = url
                        val result = withContext(Dispatchers.IO) { client.capturePage(source.id, post, html) }
                        if (result == "queued") state.saved += 1
                        delay(1200)  // gentle pace, like a person clicking through
                        openNext(view)
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    working = false
                    status = "❌ ${e.describe()}"
                } finally {
                    state.busy = false
                }
            }
        }
    }

    val webView = remember {
        WebView(context).apply {
            settings.javaScriptEnabled = true      // the site's own check needs JavaScript
            settings.domStorageEnabled = true
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView, url: String) {
                    view.postDelayed({ onPage(view, url) }, 800)
                }
            }
        }
    }
    DisposableEffect(Unit) {
        webView.loadUrl(source.captureUrl ?: "about:blank")
        onDispose { webView.destroy() }
    }

    Scaffold(
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = { Text("Check ${source.name}", maxLines = 1) },
                navigationIcon = { TextButton(onClick = onBack) { Text(if (finished) "Done" else "← Back") } },
            )
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            if (working) LinearProgressIndicator(Modifier.fillMaxWidth())
            Text(status, Modifier.padding(12.dp), style = MaterialTheme.typography.bodyMedium)
            if (client == null) Text("Set the server address and token in Settings first.", Modifier.padding(12.dp))
            AndroidView(factory = { webView }, modifier = Modifier.fillMaxWidth().weight(1f))
        }
    }
}
