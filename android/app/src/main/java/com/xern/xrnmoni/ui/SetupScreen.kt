package com.xern.xrnmoni.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.xern.xrnmoni.BuildConfig
import com.xern.xrnmoni.R
import com.xern.xrnmoni.data.SetupLink
import com.xern.xrnmoni.data.Status
import com.xern.xrnmoni.data.newer
import com.xern.xrnmoni.domain.Health
import java.text.DateFormat
import java.util.Date

/**
 * What the phone allows, read again whenever the app comes back to the front. null: not asked on this phone.
 * [restricted]: Usage access may be held back until it is let in on the app's own page ([Health.restricted]).
 * [autostartPage]: the phone's maker has an autostart list of its own.
 */
data class Access(
    val usage: Boolean,
    val restricted: Boolean,
    val notifications: Boolean?,
    val battery: Boolean,
    val autostart: Boolean?,
    val autostartPage: Boolean,
)

/** What the setup screen can do. */
interface SetupActions {
    /** Saves the hub and a pasted token (blank: keep the saved one); the label to show, or null when saved. */
    fun save(hub: String, token: String): String?
    fun openUsageAccess()
    fun openAppInfo()
    fun askNotifications()
    fun askBattery()
    fun openAutostart()
    fun sendNow()
    fun update()
}

/** The one screen: the hub and the token, each step of access, and how recording is going. Labels and figures only. */
@Composable
fun SetupScreen(
    status: Status,
    access: Access,
    recording: Boolean,
    actions: SetupActions,
    given: SetupLink? = null,
    updateFailed: Boolean = false,
    version: String = BuildConfig.VERSION_NAME,
) {
    var hub by remember(status.hub, given) { mutableStateOf(given?.hub ?: status.hub) }
    var token by remember(given) { mutableStateOf(given?.token.orEmpty()) }
    var note by remember(given) { mutableStateOf<String?>(null) }
    var savedAt by remember { mutableLongStateOf(0L) }
    val c = MaterialTheme.colorScheme
    Column(
        Modifier.fillMaxSize().background(c.background).safeDrawingPadding().verticalScroll(rememberScrollState())
            .padding(horizontal = 20.dp, vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Image(painterResource(R.drawable.tile), contentDescription = "xrnmoni", modifier = Modifier.size(40.dp))
        Panel {
            OutlinedTextField(
                value = hub, onValueChange = { hub = it; note = null; savedAt = 0 }, label = { Text("Hub") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = token, onValueChange = { token = it.trim(); note = null; savedAt = 0 }, label = { Text("Token") }, singleLine = true,
                placeholder = { if (status.hasToken) Text("Saved") }, visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Button(onClick = {
                    val at = System.currentTimeMillis()
                    note = actions.save(hub, token)
                    if (note == null) {
                        token = ""
                        savedAt = at
                    }
                }) { Text("Save") }
                val shown = note ?: savedAt.takeIf { it > 0 }?.let { checkLabel(status, it) }
                shown?.let {
                    val fine = note == null && it in setOf("Saved", "Token accepted")
                    Text(it, style = MaterialTheme.typography.labelMedium, color = if (fine) c.onSurfaceVariant else c.error, modifier = Modifier.padding(start = 12.dp))
                }
            }
        }
        Panel {
            Step("Usage access", if (access.usage) "Allowed" else "Allow", access.usage, actions::openUsageAccess)
            if (access.restricted) {
                HorizontalDivider(color = c.outlineVariant)
                Step("Restricted setting", "App info", false, actions::openAppInfo)
            }
            access.notifications?.let {
                HorizontalDivider(color = c.outlineVariant)
                Step("Notifications", if (it) "Allowed" else "Allow", it, actions::askNotifications)
            }
            HorizontalDivider(color = c.outlineVariant)
            Step("Battery", if (access.battery) "Unrestricted" else "Allow", access.battery, actions::askBattery)
            autostartLabel(access.autostart, access.autostartPage)?.let {
                HorizontalDivider(color = c.outlineVariant)
                Step("Autostart", it, access.autostart == true, actions::openAutostart, always = true)
            }
        }
        Panel {
            Figure("Recording", recordingLabel(status, recording), warn = status.trouble != null || !recording)
            HorizontalDivider(color = c.outlineVariant)
            Figure("Last post", postLabel(status), warn = status.tokenRefused || status.lastPost == 0 || status.lastPost >= 400)
            HorizontalDivider(color = c.outlineVariant)
            Figure("Queued", status.queued.toString())
            HorizontalDivider(color = c.outlineVariant)
            Figure("Last read", if (!status.usageAccess) "No usage access" else time(status.lastReadAt), warn = !status.usageAccess)
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = actions::sendNow, enabled = status.hasToken) { Text("Send now") }
        }
        Panel {
            val update = updateLabel(status, version, updateFailed)
            if (update == null) Figure("Version", version) else Step("Version", update, false, actions::update, note = version)
        }
    }
}

/** Autostart as the phone says it is; "Open" where its maker has a list but it can't be read; null: no such thing. */
fun autostartLabel(on: Boolean?, page: Boolean): String? = when (on) {
    true -> "On"
    false -> "Off"
    null -> if (page) "Open" else null
}

/** Whether the phone is recorded: On only while nothing keeps it from it ([running]: the service). */
fun recordingLabel(s: Status, running: Boolean): String = s.trouble ?: if (running) "On" else "Off"

/** Beside the app's own [version]: "Update" where the hub has a newer one, null where it doesn't. */
fun updateLabel(s: Status, version: String, failed: Boolean): String? = when {
    s.tokenRefused || s.offered == null || !newer(s.offered, than = version) -> null
    failed -> "Hub not reachable"
    else -> "Update"
}

/** The last post as a short label: the time the hub last took one, or what went wrong. */
fun postLabel(s: Status): String = when {
    s.tokenRefused -> "Token refused"
    !s.hasToken -> "No token"
    s.lastPost < 0 -> "—"
    else -> answerLabel(s.lastPost) ?: time(s.lastOkAt)
}

/** Beside Save: "Saved" until the hub answers the check after [savedAt], then what it said. */
fun checkLabel(s: Status, savedAt: Long): String = when {
    s.tokenRefused -> "Token refused"
    s.lastPostAt < savedAt || s.lastPost < 0 -> "Saved"
    else -> answerLabel(s.lastPost) ?: "Token accepted"
}

/** What a post's status says when it isn't a 2xx; null for one the hub took. */
private fun answerLabel(status: Int): String? = when {
    status in 200..299 -> null
    status == 0 -> "Hub not reachable"
    status == 401 -> "Token refused"
    status == 429 -> "Locked out"
    else -> "Error $status"
}

internal fun time(ms: Long): String = if (ms <= 0) "—" else DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(ms))

@Composable
private fun Panel(content: @Composable () -> Unit) {
    Column(
        Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface, RoundedCornerShape(16.dp)).padding(16.dp),
    ) { content() }
}

@Composable
private fun Step(label: String, value: String, ok: Boolean, onClick: () -> Unit, always: Boolean = false, note: String? = null) {
    val c = MaterialTheme.colorScheme
    Row(
        Modifier.fillMaxWidth().clickable(enabled = !ok || always, onClick = onClick).padding(vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, style = MaterialTheme.typography.bodyLarge, color = c.onSurface, modifier = Modifier.weight(1f))
        note?.let { Text(it, style = MaterialTheme.typography.labelLarge, color = c.onSurfaceVariant, modifier = Modifier.padding(end = 12.dp)) }
        Text(value, style = MaterialTheme.typography.labelLarge, color = if (ok) c.onSurfaceVariant else c.primary)
    }
}

@Composable
private fun Figure(label: String, value: String, warn: Boolean = false) {
    val c = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth().padding(vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, style = MaterialTheme.typography.bodyLarge, color = c.onSurface, modifier = Modifier.weight(1f))
        Text(value, style = MaterialTheme.typography.labelLarge, color = if (warn) c.error else c.onSurfaceVariant)
    }
}
