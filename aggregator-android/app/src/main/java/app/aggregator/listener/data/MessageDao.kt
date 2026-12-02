package app.aggregator.listener.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface MessageDao {
    /** Returns -1 when the message was already captured (same dedup key). */
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insert(message: CapturedMessage): Long

    @Query("SELECT * FROM captured ORDER BY capturedAt DESC, id DESC LIMIT :limit")
    fun observeRecent(limit: Int): Flow<List<CapturedMessage>>

    @Query("SELECT COUNT(*) FROM captured WHERE uploadState = 'PENDING'")
    fun observePendingCount(): Flow<Int>

    @Query("SELECT * FROM captured WHERE uploadState = 'PENDING' ORDER BY id LIMIT :limit")
    suspend fun pending(limit: Int): List<CapturedMessage>

    @Query("UPDATE captured SET uploadState = :state, serverStatus = :status WHERE id = :id")
    suspend fun setUploadState(id: Long, state: String, status: String?)

    @Query("DELETE FROM captured")
    suspend fun clear()
}
