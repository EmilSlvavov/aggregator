package app.aggregator.listener.upload

import android.net.Uri
import java.net.URLDecoder
import java.net.URLEncoder

/**
 * An invite to someone's server: its address and a personal token.
 *
 * The link is `http://100.x.y.z:8000/join#t=TOKEN&n=NAME`. It only opens with Tailscale on (the
 * server isn't on the internet), and the token is after `#`, which browsers never send anywhere.
 * The page it opens hands the invite to the app as `aggregator://join?server=…&token=…&name=…`.
 */
data class Invite(val server: String, val token: String, val name: String?) {
    companion object {
        private val TOKEN = Regex("^[0-9a-f]{64}$")
        private val LINK = Regex("""(https?://[^\s/#?]+)/join#t=([0-9a-f]{64})(?:&n=([^\s&#]*))?""")

        fun link(server: String, token: String, name: String): String =
            "${server.trimEnd('/')}/join#t=$token&n=" + URLEncoder.encode(name, "UTF-8")

        /** Finds an invite link anywhere in a text (e.g. a whole pasted chat message). */
        fun parse(text: String?): Invite? {
            if (text.isNullOrBlank()) return null
            LINK.find(text)?.let { m ->
                val name = m.groupValues[3].takeIf { it.isNotEmpty() }?.let { runCatching { URLDecoder.decode(it, "UTF-8") }.getOrNull() }
                return Invite(m.groupValues[1], m.groupValues[2], name)
            }
            return runCatching { fromUri(Uri.parse(text.trim())) }.getOrNull()
        }

        /** aggregator://join?server=…&token=…&name=… (opened from the invite page). */
        fun fromUri(uri: Uri?): Invite? {
            if (uri == null || uri.scheme != "aggregator" || uri.host != "join") return null
            val server = uri.getQueryParameter("server")?.trim()?.trimEnd('/') ?: return null
            val token = uri.getQueryParameter("token")?.trim() ?: return null
            if (!(server.startsWith("http://") || server.startsWith("https://")) || !TOKEN.matches(token)) return null
            return Invite(server, token, uri.getQueryParameter("name")?.takeIf { it.isNotBlank() })
        }

        /** The chat message the owner sends: every step, in order. */
        fun message(name: String, link: String, tailscaleLink: String?): String = buildString {
            appendLine("Hi $name! Here's your invite to my Aggregator server.")
            appendLine()
            appendLine("1. Install Tailscale from the Play Store and sign in (a Google account works).")
            if (tailscaleLink.isNullOrBlank()) {
                appendLine("2. Accept the Tailscale invite I'm sending you (it adds my server to your Tailscale).")
            } else {
                appendLine("2. Accept my Tailscale invite: ${tailscaleLink.trim()}")
            }
            appendLine("3. Install the Aggregator app (the APK I'm sending you).")
            appendLine("4. With Tailscale on, open this link and tap \"Open in the Aggregator app\":")
            appendLine(link)
            appendLine()
            append("If the link doesn't open the app: copy this whole message, then in the app go to ")
            append("Settings → Server → Paste invite.")
        }

        /** Shared users can't use the owner's Tailscale names, only the 100.x address. */
        fun usesTailscaleIp(server: String): Boolean =
            Regex("""^https?://100\.\d{1,3}\.\d{1,3}\.\d{1,3}(:\d+)?/?$""").matches(server.trim())
    }
}
