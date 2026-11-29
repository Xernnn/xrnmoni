package com.xern.xrnmoni.data

import android.app.ActivityManager
import android.app.NotificationManager
import android.content.Context
import android.os.PowerManager
import androidx.core.app.NotificationManagerCompat
import com.xern.xrnmoni.MoniApp
import com.xern.xrnmoni.domain.Health

/** What the phone lets xrnmoni do, asked the same way for the setup screen and the status points. */
object Checks {
    fun notificationsOn(context: Context): Boolean = NotificationManagerCompat.from(context).areNotificationsEnabled()

    fun channelBlocked(context: Context): Boolean =
        context.getSystemService(NotificationManager::class.java)?.getNotificationChannel(MoniApp.CHANNEL)?.importance ==
            NotificationManager.IMPORTANCE_NONE

    fun notifications(context: Context): Boolean = Health.notificationsOk(
        notificationsOn(context),
        context.getSystemService(NotificationManager::class.java)?.getNotificationChannel(MoniApp.CHANNEL)?.importance,
    )

    fun ignoringOptimizations(context: Context): Boolean =
        context.getSystemService(PowerManager::class.java)?.isIgnoringBatteryOptimizations(context.packageName) == true

    fun backgroundRestricted(context: Context): Boolean =
        context.getSystemService(ActivityManager::class.java)?.isBackgroundRestricted == true

    fun battery(context: Context): Boolean = Health.batteryOk(ignoringOptimizations(context), backgroundRestricted(context))
}
