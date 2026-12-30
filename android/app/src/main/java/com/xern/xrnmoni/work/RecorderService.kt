package com.xern.xrnmoni.work

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.content.ContextCompat
import com.xern.xrnmoni.MainActivity
import com.xern.xrnmoni.MoniApp
import com.xern.xrnmoni.R
import com.xern.xrnmoni.data.Checks
import com.xern.xrnmoni.data.Collector
import com.xern.xrnmoni.domain.Tracker
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Keeps xrnmoni running in the open: a foreground service with a notification that stays while it
 * runs and says whether the phone is recorded ([com.xern.xrnmoni.data.Status.trouble]). It reads and
 * sends every minute while the phone is awake, when the screen comes on and when the phone is
 * unlocked (each a `wake` point first, sent at once), and once just after the screen goes off
 * ([Tracker.afterScreenOff], with the CPU held awake for those seconds; for a minute only where the
 * sleep couldn't be sent), so the hub hears that the phone sleeps before it dozes, and that it woke before
 * anything could stop the recording.
 * Its type is specialUse: dataSync would be stopped after 6 hours a day on Android 15.
 */
class RecorderService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var loop: Job? = null
    private var screenOff: Job? = null
    private val app get() = application as MoniApp

    /** What the notification last said, and whether the phone showed it. */
    private var posted: Pair<String, Boolean>? = null
    private val wake = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                Intent.ACTION_SCREEN_OFF -> afterScreenOff()
                // Android 14 and later let even a running service's notification be swiped away.
                ACTION_SWIPED -> {
                    posted = null
                    update()
                }
                else -> {
                    val wake = intent.action in Collector.WAKE_ACTIONS
                    scope.launch { app.recorder.tick(wake = wake) }
                }
            }
        }
    }

    private fun afterScreenOff() {
        val lock = getSystemService(PowerManager::class.java)?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "xrnmoni:screen-off")
        lock?.setReferenceCounted(false)
        lock?.acquire(Tracker.SCREEN_OFF_ROUNDS_MS.last() + 30_000)
        screenOff?.cancel()
        screenOff = scope.launch {
            val off = SystemClock.elapsedRealtime()
            fun left(at: Long) = off + at - SystemClock.elapsedRealtime()
            try {
                Tracker.afterScreenOff(
                    wait = { at -> delay(left(at)) },
                    round = { runCatching { app.recorder.tick() } },
                    again = { at -> app.recorder.sleepUnsent(System.currentTimeMillis() + left(at)) },
                )
            } finally {
                if (lock?.isHeld == true) lock.release()
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        show()
        running = true
        val filter = IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_USER_PRESENT)
            addAction(ACTION_SWIPED)
        }
        ContextCompat.registerReceiver(this, wake, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        scope.launch(Dispatchers.Main) { app.prefs.status.collect { update() } }
        loop = scope.launch {
            while (isActive) {
                runCatching { app.recorder.tick() }
                // Notifications turned on again in Settings: no figure changes, and it is still to be shown.
                launch(Dispatchers.Main) { update() }
                delay(MINUTE_MS)
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        show()
        return START_STICKY
    }

    private fun title() = app.prefs.status.value.trouble ?: "Recording"

    private fun show() {
        val title = title()
        posted = title to Checks.notifications(this)
        val notice = notice(title)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(NOTICE_ID, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTICE_ID, notice)
        }
    }

    /**
     * Posts the notification again where it says something else by now, or can be seen again. Not by
     * another startForeground, which Android may refuse from the background.
     */
    private fun update() {
        val now = title() to Checks.notifications(this)
        if (now == posted) return
        posted = now
        getSystemService(NotificationManager::class.java).notify(NOTICE_ID, notice(now.first))
    }

    private fun notice(title: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val swiped = PendingIntent.getBroadcast(this, 0, Intent(ACTION_SWIPED).setPackage(packageName), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, MoniApp.CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentIntent(open)
            .setDeleteIntent(swiped)
            .setOngoing(true)
            .setShowWhen(false)
            .setCategory(Notification.CATEGORY_SERVICE)
            .build()
    }

    override fun onDestroy() {
        running = false
        runCatching { unregisterReceiver(wake) }
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        private const val NOTICE_ID = 1
        private const val ACTION_SWIPED = "com.xern.xrnmoni.NOTICE_SWIPED"
        private const val MINUTE_MS = 60_000L

        @Volatile var running = false
            private set

        /** Starts it; false where Android refuses a start from the background (the work tries again). */
        fun start(context: Context): Boolean = try {
            ContextCompat.startForegroundService(context, Intent(context, RecorderService::class.java))
            true
        } catch (_: IllegalStateException) {
            false // ForegroundServiceStartNotAllowedException on Android 12 and later
        } catch (_: SecurityException) {
            false
        }
    }
}
