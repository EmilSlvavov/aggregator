package app.aggregator.listener.upload

import android.content.Context
import android.util.Log
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import app.aggregator.listener.ListenerApp
import app.aggregator.listener.data.UploadState
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Sends pending captured messages to the server. Runs only with network; when the server is
 * unreachable (server off, no Tailscale) WorkManager retries with backoff, so nothing is lost.
 */
class UploadWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {

    override suspend fun doWork(): Result {
        val settings = Settings(applicationContext)
        if (!settings.isUploadConfigured) return Result.success()

        val dao = (applicationContext as ListenerApp).database.messages()
        val client = ServerClient(settings.serverUrl, settings.apiToken)

        while (true) {
            val batch = dao.pending(BATCH_SIZE)
            if (batch.isEmpty()) return Result.success()
            for (message in batch) {
                val response = try {
                    client.ingest(message)
                } catch (e: IOException) {
                    Log.w(TAG, "server unreachable, will retry: ${e.message}")
                    return Result.retry()
                }
                when (response.code) {
                    in 200..299 -> {
                        val (status, reason) = parseStatus(response.body)
                        val state = if (status == "queued") UploadState.SENT else UploadState.SKIPPED
                        dao.setUploadState(message.id, state, listOfNotNull(status, reason).joinToString(": "))
                    }
                    401 -> {
                        Log.w(TAG, "server rejected the API token")
                        return Result.failure()
                    }
                    in 400..499 -> dao.setUploadState(
                        message.id,
                        UploadState.ERROR,
                        "HTTP ${response.code}: ${response.body.take(200)}",
                    )
                    else -> return Result.retry()
                }
            }
        }
    }

    private fun parseStatus(body: String): Pair<String?, String?> = try {
        val json = JSONObject(body)
        json.optString("status").ifBlank { null } to json.optString("reason").ifBlank { null }
    } catch (e: JSONException) {
        null to null
    }

    companion object {
        private const val TAG = "UploadWorker"
        private const val BATCH_SIZE = 25
        private const val WORK_NAME = "upload"

        fun enqueue(context: Context) {
            val request = OneTimeWorkRequestBuilder<UploadWorker>()
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(context)
                .enqueueUniqueWork(WORK_NAME, ExistingWorkPolicy.APPEND_OR_REPLACE, request)
        }
    }
}
