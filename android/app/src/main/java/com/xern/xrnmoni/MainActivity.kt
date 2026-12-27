package com.xern.xrnmoni

import android.Manifest
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.net.toUri
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.xern.xrnmoni.data.Checks
import com.xern.xrnmoni.data.OemAutostart
import com.xern.xrnmoni.data.SetupLink
import com.xern.xrnmoni.data.Updates
import com.xern.xrnmoni.data.hubAddress
import com.xern.xrnmoni.data.isDeviceToken
import com.xern.xrnmoni.data.setupLink
import com.xern.xrnmoni.domain.Health
import com.xern.xrnmoni.ui.Access
import com.xern.xrnmoni.ui.MoniTheme
import com.xern.xrnmoni.ui.SetupActions
import com.xern.xrnmoni.ui.SetupScreen
import com.xern.xrnmoni.work.CollectWorker
import com.xern.xrnmoni.work.RecorderService
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity(), SetupActions {
    private val app get() = application as MoniApp
    private var access by mutableStateOf(Access(usage = false, restricted = false, notifications = null, battery = false, autostart = null, autostartOpened = false))
    private var recording by mutableStateOf(false)
    private var given by mutableStateOf<SetupLink?>(null)
    private var updateFailed by mutableStateOf(false)
    private val notifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        refresh()
        // Refused for good, Android asks no more: its settings are where it is turned on.
        if (!granted) openNotificationSettings()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        // Not again when the screen is turned: what was typed over it since would go.
        if (savedInstanceState == null) take(intent)
        CollectWorker.schedule(this)
        RecorderService.start(this)
        setContent {
            MoniTheme {
                val status by app.prefs.status.collectAsStateWithLifecycle()
                SetupScreen(status, access, recording, this, given, updateFailed)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        take(intent)
    }

    private fun take(intent: Intent) {
        if (intent.action == Intent.ACTION_VIEW) setupLink(intent.dataString, local = BuildConfig.DEBUG)?.let { given = it }
    }

    override fun onResume() {
        super.onResume()
        refresh()
        // Running or not: its notification is posted again where the permission for it was only just given.
        RecorderService.start(this)
        updateFailed = false
        app.scope.launch {
            app.recorder.tick()
            runOnUiThread { refresh() }
            app.updates.ask(every = Updates.SCREEN_MS)
        }
    }

    private fun refresh() {
        // The same checks as the status points the hub shows, so the two never disagree.
        val usage = app.usage.allowed()
        if (usage) app.prefs.usageOpened = false
        access = Access(
            usage = usage,
            restricted = Health.restricted(Build.VERSION.SDK_INT, app.prefs.usageOpened, usage),
            notifications = Checks.notifications(this),
            battery = Checks.battery(this),
            autostart = OemAutostart.enabled(this),
            autostartOpened = OemAutostart.isKnownOem() && app.prefs.autostartOpened,
        )
        recording = RecorderService.running
    }

    override fun save(hub: String, token: String): String? {
        val address = hubAddress(hub, local = BuildConfig.DEBUG)
            ?: return if (hub.isBlank()) "No hub" else if (hub.trim().startsWith("http://", ignoreCase = true)) "https only" else "Not an address"
        if (token.isNotEmpty() && !isDeviceToken(token)) return "Not a token"
        if (token.isEmpty() && !app.prefs.status.value.hasToken) return "No token"
        app.prefs.save(address, token.ifEmpty { null })
        given = null
        app.recorder.reset()
        app.scope.launch {
            app.recorder.check()
            app.updates.ask()
        }
        return null
    }

    override fun openUsageAccess() {
        app.prefs.usageOpened = true
        open(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS), Intent(Settings.ACTION_SETTINGS))
    }

    override fun openAppInfo() = open(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:$packageName".toUri()))

    override fun askNotifications() {
        val asked = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        if (asked) notifications.launch(Manifest.permission.POST_NOTIFICATIONS) else openNotificationSettings()
    }

    /** The Recording channel's settings where it is blocked, else the app's notification settings. */
    private fun openNotificationSettings() {
        val appPage = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
        if (Checks.notificationsOn(this) && Checks.channelBlocked(this)) {
            open(Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
                .putExtra(Settings.EXTRA_CHANNEL_ID, MoniApp.CHANNEL), appPage)
        } else {
            open(appPage, Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:$packageName".toUri()))
        }
    }

    /**
     * Android's own question, "let xrnmoni always run in the background?", so its work is never held
     * back (xrnimg's Battery row). The list of apps and their battery use if the question can't be asked.
     */
    @SuppressLint("BatteryLife") // installed by hand, never through Play, whose policy this check is
    override fun askBattery() {
        // Exempt already but restricted in the background: that is set on the app's own page.
        if (Checks.ignoringOptimizations(this) && Checks.backgroundRestricted(this)) {
            openAppInfo()
            return
        }
        open(
            Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, "package:$packageName".toUri()),
            Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS),
        )
    }

    override fun openAutostart() {
        app.prefs.autostartOpened = true
        OemAutostart.open(this)
    }

    override fun sendNow() {
        app.prefs.tryToken()
        app.recorder.reset()
        app.scope.launch { app.recorder.tick(force = true) }
    }

    /** The browser downloads it and Android asks to install it, as the first time. The link is made afresh: it works for an hour. */
    override fun update() {
        updateFailed = false
        app.scope.launch {
            val offer = app.updates.ask()
            runOnUiThread { if (offer != null) open(Intent(Intent.ACTION_VIEW, offer.link.toUri())) else updateFailed = true }
        }
    }

    private fun open(vararg intents: Intent) {
        for (intent in intents) {
            try {
                startActivity(intent)
                return
            } catch (_: ActivityNotFoundException) {
            } catch (_: SecurityException) {
            }
        }
    }
}
