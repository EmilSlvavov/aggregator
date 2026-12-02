package app.aggregator.listener.data

import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

object UploadState {
    /** Waiting to be sent (or upload is turned off). */
    const val PENDING = "PENDING"

    /** Server stored it and queued AI analysis. */
    const val SENT = "SENT"

    /** Server accepted the request but dropped the content (source disabled, new source, duplicate). */
    const val SKIPPED = "SKIPPED"

    /** Server rejected it permanently (bad request). */
    const val ERROR = "ERROR"
}

@Entity(
    tableName = "captured",
    indices = [Index(value = ["dedupKey"], unique = true), Index(value = ["capturedAt"])],
)
data class CapturedMessage(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val dedupKey: String,
    val packageName: String,
    val sourceKind: String,
    val conversation: String,
    val isGroup: Boolean,
    val sender: String?,
    val text: String,
    val postedAt: Long,
    val capturedAt: Long,
    val uploadState: String = UploadState.PENDING,
    val serverStatus: String? = null,
)
