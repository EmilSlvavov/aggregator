package app.aggregator.listener.upload

import android.content.Context
import app.aggregator.listener.data.CapturedMessage
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.time.Instant
import java.util.concurrent.TimeUnit

data class HttpResult(val code: Int, val body: String)

/** Non-2xx answer from the server; [code] 401 means the API token is wrong. */
class ServerException(val code: Int, message: String) : IOException(message)

// ---------- API models ----------

data class Source(
    val id: Long,
    val kind: String,
    val externalRef: String,
    val name: String,
    val enabled: Boolean,
    val interestProfile: String,
    val lastRunAt: String?,
    val lastStatus: String?,
    /** Websites: "server" (checked automatically) or "phone" (checked from the app's browser). */
    val mode: String? = null,
    val captureUrl: String? = null,
) {
    val checkedFromPhone: Boolean get() = kind == "website" && mode == "phone"
}

/** AI usage over the last N days (API-equivalent dollars: how heavily calls count, not a bill). */
data class UsageRow(val label: String, val calls: Int, val costUsd: Double)
data class UsageSummary(
    val days: Int,
    val calls: Int,
    val costUsd: Double,
    val inputTokens: Long,
    val outputTokens: Long,
    val bySource: List<UsageRow>,
    val byPurpose: List<UsageRow>,
    val byDay: List<UsageRow>,
    /** This week's AI use against the person's weekly share (null for an older server). */
    val week: WeekShare? = null,
    /** Owner only: everyone's week. */
    val users: List<UserWeek> = emptyList(),
)

/** A person's AI use this week. [capUsd] null = no cap; [paused] = share used up until [resetsLabel]. */
data class WeekShare(
    val spentUsd: Double,
    val capPercent: Double?,
    val capUsd: Double?,
    val paused: Boolean,
    val resetsLabel: String,
)
data class UserWeek(val name: String, val isAdmin: Boolean, val week: WeekShare)

/** Who the token belongs to. */
data class Me(val name: String, val isAdmin: Boolean, val week: WeekShare?)

/** Someone using the server (owner's People card). */
data class Person(
    val id: Long,
    val name: String,
    val isOwner: Boolean,
    val sources: Int,
    val phones: Int,
    val week: WeekShare,
)

/** A fresh token for a person: shown only once, so it goes straight into an invite. */
data class PersonToken(val id: Long, val name: String, val token: String)

/** Answer to the news page the phone sent: which posts to open next. */
data class CaptureList(val ready: Boolean, val reason: String?, val listed: Int, val skipped: Int, val fetch: List<JSONObject>)

data class Triage(val relevant: Boolean, val confidence: Double, val category: String, val reason: String)

data class Link(val url: String, val description: String)

data class Extraction(
    val title: String,
    val category: String,
    val summary: String,
    val postedBy: String?,
    val deadline: String?,
    val keyPoints: List<String>,
    val links: List<Link>,
    val actionRequired: Boolean,
)

data class ExploredLink(
    val url: String,
    val depth: Int,
    val status: String,
    val title: String?,
    val summary: String?,
    val keyPoints: List<String>,
    val relevant: Boolean,
    val parentUrl: String?,
)

data class RelatedItem(
    val itemId: Long,
    val sourceId: Long,
    val sourceName: String,
    val relation: String,     // same | update | related
    val explanation: String?,
    val direction: String,    // newer = this item is the newer one
    val title: String?,
)

/** Where a search word was found when the card doesn't show it (e.g. inside an explored page). */
data class Snippet(val where: String, val text: String)

data class Item(
    val id: Long,
    val author: String?,
    val body: String,
    val url: String?,
    val publishedAt: String?,
    val collectedAt: String?,
    val triage: Triage?,
    val extraction: Extraction?,
    val links: List<ExploredLink> = emptyList(),
    val related: List<RelatedItem> = emptyList(),
    val snippets: List<Snippet> = emptyList(),
)

data class FirebaseConfig(val projectId: String, val senderId: String, val appId: String, val apiKey: String)

data class AppConfig(
    val firebase: FirebaseConfig?,
    val googleWebClientId: String?,
    val googleScopes: List<String>,
)

data class GoogleAccount(val id: Long, val email: String, val status: String)

data class Course(
    val id: String,
    val name: String,
    val section: String?,
    val accountId: Long,
    val accountEmail: String,
    val sourceId: Long?,
)

data class AgentSettings(
    val notifications: Boolean,
    val linkExploration: Boolean,
    val maxLinkDepth: Int,
    val maxLinksPerItem: Int,
    val allowedDomains: List<String>,
    val matching: Boolean,
    val classroomPollMinutes: Int,
    val classroomBackfillDays: Int,
)

/** Blocking client for the aggregator server. Call from a background thread. */
class ServerClient(private val baseUrl: String, private val token: String) {

    // ---------- used by the uploader ----------

    @Throws(IOException::class)
    fun health(): HttpResult = request("GET", "/health", null)

    @Throws(IOException::class)
    fun ingest(message: CapturedMessage): HttpResult = request("POST", "/ingest", message.toIngestJson())

    // ---------- used by the Chats screens ----------

    fun sources(): List<Source> = JSONArray(ok("GET", "/sources")).objects().map { it.toSource() }

    fun setEnabled(id: Long, enabled: Boolean): Source =
        JSONObject(ok("PATCH", "/sources/$id", JSONObject().put("enabled", enabled))).toSource()

    fun setInterestProfile(id: Long, profile: String): Source =
        JSONObject(ok("PATCH", "/sources/$id", JSONObject().put("interest_profile", profile))).toSource()

    fun deleteSource(id: Long) {
        ok("DELETE", "/sources/$id")
    }

    /** query: words that must all appear ("quoted phrases" stay together); blank = everything. */
    fun items(sourceId: Long, relevantOnly: Boolean, query: String = "", limit: Int = 200): List<Item> {
        val q = if (query.isBlank()) "" else "&q=" + URLEncoder.encode(query.trim(), "UTF-8")
        return JSONArray(ok("GET", "/sources/$sourceId/items?relevant_only=$relevantOnly&limit=$limit$q"))
            .objects().map { it.toItem() }
    }

    /** Deletes items (summary, raw message, explored links). They can be restored for about a minute. */
    fun deleteItems(ids: Collection<Long>): List<Long> =
        JSONObject(ok("POST", "/items/delete", JSONObject().put("ids", JSONArray(ids.toList())))).longs("ids")

    fun restoreItems(ids: Collection<Long>): Int =
        JSONObject(ok("POST", "/items/restore", JSONObject().put("ids", JSONArray(ids.toList())))).optInt("restored")

    /** Deletes every item of one source, or of all sources when [sourceId] is null. Returns the ids (for undo). */
    fun clearItems(sourceId: Long?): List<Long> =
        JSONObject(ok("POST", "/items/clear" + (sourceId?.let { "?source_id=$it" } ?: ""), JSONObject())).longs("ids")

    /** Job counts by status, e.g. {"queued": 2, "done": 40}. */
    fun jobStats(): Map<String, Int> =
        JSONArray(ok("GET", "/jobs/stats")).objects().associate { it.getString("status") to it.getInt("n") }

    /** Manual "check now" (Classroom courses). Returns the server's status text. */
    fun syncSource(id: Long, full: Boolean = false): String =
        JSONObject(ok("POST", "/sources/$id/sync?full=$full", JSONObject())).optString("status")

    /** Runs the AI again over the source's items from the last [hours]. Returns how many were queued. */
    fun reanalyze(id: Long, hours: Int = 24): Int =
        JSONObject(ok("POST", "/sources/$id/reanalyze?hours=$hours", JSONObject())).optInt("items")

    fun usage(days: Int = 7): UsageSummary {
        val json = JSONObject(ok("GET", "/usage?days=$days"))
        fun rows(key: String, label: String) = json.optJSONArray(key)?.objects().orEmpty().map {
            UsageRow(it.optString(label).ifBlank { "Other" }, it.optInt("calls"), it.optDouble("cost_usd", 0.0))
        }
        return UsageSummary(
            days = json.optInt("days", days),
            calls = json.optInt("calls"),
            costUsd = json.optDouble("cost_usd", 0.0),
            inputTokens = json.optLong("input_tokens"),
            outputTokens = json.optLong("output_tokens"),
            bySource = rows("by_source", "name"),
            byPurpose = rows("by_purpose", "label"),
            byDay = rows("by_day", "day"),
            week = json.optJSONObject("week")?.toWeek(),
            users = json.optJSONArray("users")?.objects().orEmpty().map {
                UserWeek(it.optString("name"), it.optBoolean("is_admin"), it.toWeek())
            },
        )
    }

    /** Who this token belongs to (throws ServerException 401 for a wrong token). */
    fun me(): Me {
        val json = JSONObject(ok("GET", "/me"))
        return Me(json.optString("name"), json.optBoolean("is_admin"), json.optJSONObject("week")?.toWeek())
    }

    // ---------- people (owner only) ----------

    fun people(): List<Person> = JSONArray(ok("GET", "/people")).objects().map { it.toPerson() }

    /** capPercent null = no weekly cap. */
    fun invitePerson(name: String, capPercent: Double?): PersonToken =
        JSONObject(ok("POST", "/people", JSONObject().put("name", name).put("cap_percent", capPercent ?: JSONObject.NULL)))
            .toPersonToken()

    fun setCap(id: Long, capPercent: Double?): Person =
        JSONObject(ok("PATCH", "/people/$id", JSONObject().put("cap_percent", capPercent ?: JSONObject.NULL))).toPerson()

    /** New token (for a new invite); the person's old token stops working. */
    fun renewToken(id: Long): PersonToken = JSONObject(ok("POST", "/people/$id/token", JSONObject())).toPersonToken()

    fun removePerson(id: Long) {
        ok("DELETE", "/people/$id")
    }

    // ---------- websites ----------

    /** Adds a website to watch. Returns the source and a note (e.g. why it must be checked from the phone). */
    fun addWebsite(url: String, interests: String): Pair<Source, String?> {
        val json = JSONObject(ok("POST", "/websites", JSONObject().put("url", url).put("interest_profile", interests)))
        return json.toSource() to json.str("note")
    }

    fun captureList(id: Long, url: String, html: String): CaptureList {
        val json = JSONObject(slow("POST", "/sources/$id/capture/list", JSONObject().put("url", url).put("html", html)))
        return CaptureList(
            ready = json.optBoolean("ready"),
            reason = json.str("reason"),
            listed = json.optInt("listed"),
            skipped = json.optInt("skipped"),
            fetch = json.optJSONArray("fetch")?.objects().orEmpty(),
        )
    }

    fun capturePage(id: Long, post: JSONObject, html: String): String =
        JSONObject(slow("POST", "/sources/$id/capture/page", JSONObject().put("post", post).put("html", html)))
            .optString("status")

    // ---------- optional features ----------

    fun appConfig(): AppConfig {
        val json = JSONObject(ok("GET", "/app-config"))
        val fb = json.optJSONObject("firebase")?.let {
            FirebaseConfig(it.getString("project_id"), it.getString("sender_id"), it.getString("app_id"), it.getString("api_key"))
        }
        val scopes = json.optJSONArray("google_scopes")?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty()
        return AppConfig(fb, json.str("google_web_client_id"), scopes)
    }

    fun registerDevice(token: String) {
        ok("POST", "/devices", JSONObject().put("token", token))
    }

    fun testPush(): Int = JSONObject(ok("POST", "/devices/test", JSONObject())).optInt("delivered")

    fun settings(): AgentSettings = JSONObject(ok("GET", "/settings")).toSettings()

    fun saveSettings(s: AgentSettings): AgentSettings = JSONObject(
        ok(
            "PUT", "/settings",
            JSONObject()
                .put("notifications", s.notifications)
                .put("link_exploration", s.linkExploration)
                .put("max_link_depth", s.maxLinkDepth)
                .put("max_links_per_item", s.maxLinksPerItem)
                .put("allowed_domains", JSONArray(s.allowedDomains))
                .put("matching", s.matching)
                .put("classroom_poll_minutes", s.classroomPollMinutes)
                .put("classroom_backfill_days", s.classroomBackfillDays),
        ),
    ).toSettings()

    fun googleAccounts(): List<GoogleAccount> = JSONArray(ok("GET", "/google/accounts")).objects().map {
        GoogleAccount(it.getLong("id"), it.getString("email"), it.optString("status"))
    }

    fun googleConnect(serverAuthCode: String): String =
        JSONObject(ok("POST", "/google/connect", JSONObject().put("server_auth_code", serverAuthCode))).getString("email")

    fun googleDisconnect(id: Long) {
        ok("DELETE", "/google/accounts/$id")
    }

    fun courses(): List<Course> = JSONArray(ok("GET", "/google/courses")).objects().map {
        Course(
            id = it.getString("id"),
            name = it.getString("name"),
            section = it.str("section"),
            accountId = it.getLong("account_id"),
            accountEmail = it.getString("account_email"),
            sourceId = if (it.isNull("source_id")) null else it.getLong("source_id"),
        )
    }

    fun addCourse(course: Course): Source = JSONObject(
        ok(
            "POST", "/classroom/courses",
            JSONObject().put("course_id", course.id).put("account_id", course.accountId).put("name", course.name),
        ),
    ).toSource()

    // ---------- plumbing ----------

    private fun ok(method: String, path: String, body: JSONObject? = null): String {
        val result = request(method, path, body)
        if (result.code !in 200..299) {
            val detail = runCatching { JSONObject(result.body).optString("detail") }.getOrNull()
            throw ServerException(result.code, detail?.ifBlank { null } ?: "HTTP ${result.code}")
        }
        return result.body
    }

    /** Like ok() but allows a long wait (the server may read PDFs or ask the AI first). */
    private fun slow(method: String, path: String, body: JSONObject): String {
        val request = Request.Builder()
            .url(baseUrl + path)
            .header("X-API-Key", token)
            .method(method, body.toString().toRequestBody(JSON))
            .build()
        slowHttp.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (response.code !in 200..299) {
                val detail = runCatching { JSONObject(text).optString("detail") }.getOrNull()
                throw ServerException(response.code, detail?.ifBlank { null } ?: "HTTP ${response.code}")
            }
            return text
        }
    }

    private fun request(method: String, path: String, body: JSONObject?): HttpResult {
        val requestBody = body?.toString()?.toRequestBody(JSON)
        val request = Request.Builder()
            .url(baseUrl + path)
            .header("X-API-Key", token)
            .header("Accept", "application/json")
            .method(method, requestBody)
            .build()
        http.newCall(request).execute().use { response ->
            return HttpResult(response.code, response.body?.string().orEmpty())
        }
    }

    companion object {
        private val JSON = "application/json; charset=utf-8".toMediaType()
        private val http = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .build()
        private val slowHttp = http.newBuilder().readTimeout(180, TimeUnit.SECONDS).build()

        /** Null when the server URL or token is not set yet. */
        fun fromSettings(context: Context): ServerClient? {
            val settings = Settings(context)
            if (settings.serverUrl.isBlank() || settings.apiToken.isBlank()) return null
            return ServerClient(settings.serverUrl, settings.apiToken)
        }
    }
}

/** Human-readable error for the UI. */
fun Throwable.describe(): String = when (this) {
    is ServerException -> when (code) {
        401 -> "Server rejected the API token (check Settings)"
        404 -> "Not available on the server yet: update it with ./update.sh"
        else -> "Server error: $message"
    }
    is IOException -> "Server unreachable: ${message ?: "no connection"} (is Tailscale on?)"
    else -> message ?: toString()
}

// ---------- JSON helpers ----------

private fun JSONArray.objects(): List<JSONObject> = (0 until length()).map { getJSONObject(it) }

private fun JSONObject.longs(key: String): List<Long> =
    optJSONArray(key)?.let { a -> (0 until a.length()).map { a.getLong(it) } }.orEmpty()

private fun JSONObject.str(key: String): String? = if (isNull(key)) null else optString(key).ifBlank { null }

private fun JSONObject.dbl(key: String): Double? = if (!has(key) || isNull(key)) null else optDouble(key)

private fun JSONObject.toWeek() = WeekShare(
    spentUsd = optDouble("spent_usd", 0.0),
    capPercent = dbl("cap_percent"),
    capUsd = dbl("cap_usd"),
    paused = optBoolean("paused"),
    resetsLabel = optString("resets_label"),
)

private fun JSONObject.toPerson() = Person(
    id = getLong("id"),
    name = optString("name"),
    isOwner = optBoolean("is_owner"),
    sources = optInt("sources"),
    phones = optInt("phones"),
    week = optJSONObject("week")?.toWeek() ?: WeekShare(0.0, null, null, false, ""),
)

private fun JSONObject.toPersonToken() = PersonToken(getLong("id"), optString("name"), getString("token"))

private fun JSONObject.toSource() = Source(
    id = getLong("id"),
    kind = getString("kind"),
    externalRef = getString("external_ref"),
    name = getString("name"),
    enabled = getBoolean("enabled"),
    interestProfile = optString("interest_profile"),
    lastRunAt = str("last_run_at"),
    lastStatus = str("last_status"),
    mode = optJSONObject("config")?.str("mode"),
    captureUrl = optJSONObject("config")?.str("capture_url"),
)

private fun JSONObject.toItem() = Item(
    id = getLong("id"),
    author = str("author"),
    body = getString("body"),
    url = str("url"),
    publishedAt = str("published_at"),
    collectedAt = str("collected_at"),
    triage = optJSONObject("triage")?.let {
        Triage(it.optBoolean("relevant"), it.optDouble("confidence", 0.0), it.optString("category"), it.optString("reason"))
    },
    extraction = optJSONObject("extraction")?.let { e ->
        Extraction(
            title = e.optString("title"),
            category = e.optString("category"),
            summary = e.optString("summary"),
            postedBy = e.str("posted_by"),
            deadline = e.str("deadline"),
            keyPoints = e.optJSONArray("key_points")?.let { arr -> (0 until arr.length()).map { arr.getString(it) } }.orEmpty(),
            links = e.optJSONArray("links")?.objects()?.map { Link(it.optString("url"), it.optString("description")) }.orEmpty(),
            actionRequired = e.optBoolean("action_required"),
        )
    },
    links = optJSONArray("links")?.objects()?.map { l ->
        val summary = l.optJSONObject("summary")
        ExploredLink(
            url = l.getString("url"),
            depth = l.optInt("depth", 1),
            status = l.optString("status"),
            title = l.str("title"),
            summary = summary?.str("summary"),
            keyPoints = summary?.optJSONArray("key_points")?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty(),
            relevant = summary?.optBoolean("relevant") ?: false,
            parentUrl = l.str("parent_url"),
        )
    }.orEmpty(),
    related = optJSONArray("related")?.objects()?.map { r ->
        RelatedItem(
            itemId = r.getLong("item_id"),
            sourceId = r.getLong("source_id"),
            sourceName = r.getString("source_name"),
            relation = r.getString("relation"),
            explanation = r.str("explanation"),
            direction = r.optString("direction"),
            title = r.str("title"),
        )
    }.orEmpty(),
    snippets = optJSONArray("snippets")?.objects()?.map { Snippet(it.optString("where"), it.optString("text")) }.orEmpty(),
)

private fun JSONObject.toSettings() = AgentSettings(
    notifications = optBoolean("notifications", true),
    linkExploration = optBoolean("link_exploration", true),
    maxLinkDepth = optInt("max_link_depth", 1),
    maxLinksPerItem = optInt("max_links_per_item", 3),
    allowedDomains = optJSONArray("allowed_domains")?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty(),
    matching = optBoolean("matching", true),
    classroomPollMinutes = optInt("classroom_poll_minutes", 15),
    classroomBackfillDays = optInt("classroom_backfill_days", 120),
)

private fun CapturedMessage.toIngestJson(): JSONObject = JSONObject().apply {
    put("source_kind", sourceKind)
    put("source_ref", conversation)
    put("source_name", conversation)
    put("external_id", dedupKey)
    put("author", sender ?: JSONObject.NULL)
    put("published_at", Instant.ofEpochMilli(postedAt).toString())
    put("body", text)
    put(
        "metadata",
        JSONObject().apply {
            put("package", packageName)
            put("is_group", isGroup)
            put("captured_via", "android_notification")
        },
    )
}
