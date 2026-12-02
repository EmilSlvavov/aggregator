package app.aggregator.listener

import android.app.Application
import app.aggregator.listener.data.AppDatabase
import app.aggregator.listener.push.PushManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

class ListenerApp : Application() {
    /** App-wide scope so database writes are not cancelled when the listener service rebinds. */
    val appScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    val database: AppDatabase by lazy { AppDatabase.create(this) }

    override fun onCreate() {
        super.onCreate()
        runCatching { PushManager.initFromCache(this) }
    }
}
