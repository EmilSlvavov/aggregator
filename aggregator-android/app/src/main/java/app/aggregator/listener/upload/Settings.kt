package app.aggregator.listener.upload

import android.content.Context

/** Server connection settings, kept in app-private storage. */
class Settings(context: Context) {
    private val prefs = context.getSharedPreferences("settings", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = prefs.getString(KEY_URL, DEFAULT_URL).orEmpty()
        set(value) = prefs.edit().putString(KEY_URL, value.trim().trimEnd('/')).apply()

    var apiToken: String
        get() = prefs.getString(KEY_TOKEN, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_TOKEN, value.trim()).apply()

    var uploadEnabled: Boolean
        get() = prefs.getBoolean(KEY_UPLOAD, false)
        set(value) = prefs.edit().putBoolean(KEY_UPLOAD, value).apply()

    /** Owner: the Tailscale share link put into invites (optional). */
    var tailscaleInvite: String
        get() = prefs.getString(KEY_TS_INVITE, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_TS_INVITE, value.trim()).apply()

    val isUploadConfigured: Boolean
        get() = uploadEnabled && serverUrl.isNotBlank() && apiToken.isNotBlank()

    private companion object {
        const val KEY_URL = "server_url"
        const val KEY_TOKEN = "api_token"
        const val KEY_UPLOAD = "upload_enabled"
        const val KEY_TS_INVITE = "tailscale_invite"
        const val DEFAULT_URL = "http://aggregator:8000"
    }
}
