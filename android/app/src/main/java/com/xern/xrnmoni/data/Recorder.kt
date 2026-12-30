package com.xern.xrnmoni.data

import android.content.Context
import android.os.Build
import android.os.SystemClock
import android.provider.Settings
import com.xern.xrnmoni.domain.Tracker
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/**
 * One round of the agent: read the usage history since the last round into the outbox, then send
 * what the outbox holds. Every caller (the service's minute, the periodic work, the screen coming
 * on, the setup screen) goes through [tick], one at a time.
 */
class Recorder(
    private val context: Context,
    private val prefs: Prefs,
    private val outbox: Outbox,
    private val track: TrackFile,
    private val usage: UsageSource,
) {
    private val mutex = Mutex()
    private val collector = Collector(prefs, outbox, track, usage::label)
    @Volatile private var failures = 0
    @Volatile private var nextTry = 0L

    /** The last send failed for want of a network: the work that waits for one should try. */
    @Volatile var needsNetwork = false
        private set

    /**
     * Reads and sends; [force] sends even while backing off (the network just came back, Send).
     * [wake]: the screen just came on or the phone was unlocked; a `wake` point is queued and sent at
     * once, backing off or not.
     */
    suspend fun tick(force: Boolean = false, wake: Boolean = false) = mutex.withLock {
        withContext(Dispatchers.IO) {
            val now = System.currentTimeMillis()
            runCatching { collect(now, force || wake, wake) }
            runCatching { send(now, force || wake) }
            prefs.publish()
        }
    }

    /**
     * A round right after Save that always asks the hub: with nothing to send it posts an empty
     * batch, which the hub answers 200 for a token it knows and 401 for one it doesn't, so the setup
     * screen can say "Token accepted" or "Token refused" at once.
     */
    suspend fun check() = mutex.withLock {
        withContext(Dispatchers.IO) {
            val now = System.currentTimeMillis()
            runCatching { collect(now, force = true) }
            runCatching { send(now, force = true, check = true) }
            prefs.publish()
        }
    }

    private fun collect(now: Long, force: Boolean, wake: Boolean = false) {
        val elapsed = SystemClock.elapsedRealtime()
        val count = Settings.Global.getInt(context.contentResolver, Settings.Global.BOOT_COUNT, -1)
        // Without a boot count, the boot time to the nearest 10 s stands for the boot, as on the desktop.
        val key = if (count >= 0) "count $count" else "time ${(now - elapsed) / 10_000}"
        val canAsk = prefs.token != null && hubAddress(prefs.hub, local = com.xern.xrnmoni.BuildConfig.DEBUG) != null &&
            !prefs.tokenHeld(now)
        val allowed = usage.allowed()
        collector.collect(
            Round(
                now = now,
                elapsed = elapsed,
                boot = key,
                allowed = allowed,
                health = { health(allowed) },
                read = usage::read,
                ask = { probe(now, force) },
                canAsk = canAsk,
                wake = wake,
            ),
        )
    }

    /**
     * Asks the hub for its clock with an empty batch (the token check the hub answers 200 or 401):
     * how far the phone's clock is ahead of it (unknown where the answer had no Date), or that it
     * didn't answer or refused the token. It backs off as [send] does, so a phone with no network
     * doesn't ask every minute.
     */
    private fun probe(now: Long, force: Boolean): HubAnswer {
        val gen = prefs.tokenGen
        val token = prefs.token ?: return HubAnswer.None
        val hub = hubAddress(prefs.hub, local = com.xern.xrnmoni.BuildConfig.DEBUG) ?: return HubAnswer.None
        if (prefs.tokenHeld(now)) return HubAnswer.Refused
        if (!force && now < nextTry) return HubAnswer.None
        val sender = sender(hub, token)
        val post = sender.post(emptyList())
        prefs.posted(System.currentTimeMillis(), post)
        return when (post) {
            is Post.Ok -> {
                failures = 0
                needsNetwork = false
                HubAnswer.Clock(sender.skewMs)
            }
            Post.Unauthorized -> {
                prefs.refuse(gen, now)
                HubAnswer.Refused
            }
            is Post.Keep -> {
                backOff(post, now)
                HubAnswer.None
            }
            is Post.Refused -> HubAnswer.None
        }
    }

    private fun sender(hub: String, token: String) = Sender(
        hub, token, Build.MODEL?.takeIf { it.isNotBlank() } ?: "phone", outbox,
        version = com.xern.xrnmoni.BuildConfig.VERSION_NAME,
    )

    private fun backOff(post: Post, now: Long) {
        failures++
        val backoff = minOf(RETRY_MS shl minOf(failures - 1, 10), MAX_RETRY_MS)
        val asked = ((post as? Post.Keep)?.retryAfterS ?: 0) * 1000
        nextTry = now + maxOf(backoff, minOf(asked, MAX_RETRY_MS))
        needsNetwork = post.status == 0
    }

    /** Each part of what the phone lets xrnmoni do: "ok" or what's wrong ([Health]). */
    private fun health(usageAllowed: Boolean): Map<String, String> {
        val parts = linkedMapOf<String, String>()
        parts["usage access"] = if (usageAllowed) "ok" else "off"
        parts["notifications"] = if (Checks.notifications(context)) "ok" else "off"
        parts["battery"] = if (Checks.battery(context)) "ok" else "restricted"
        // Only where the phone says (Xiaomi's HyperOS and MIUI); elsewhere it isn't sent at all.
        OemAutostart.enabled(context)?.let { parts["autostart"] = if (it) "ok" else "off" }
        return parts
    }

    private fun send(now: Long, force: Boolean, check: Boolean = false) {
        val gen = prefs.tokenGen
        val token = prefs.token ?: return
        val hub = hubAddress(prefs.hub, local = com.xern.xrnmoni.BuildConfig.DEBUG) ?: return
        if (prefs.tokenHeld(now) || (!force && now < nextTry)) return
        val sender = sender(hub, token)
        try {
            repeat(MAX_BATCHES) {
                when (val sent = sender.sendOnce()) {
                    Sent.Empty -> {
                        // A refused token is asked about with nothing to send too, or it would stay refused.
                        if ((check || prefs.tokenRefused) && sender.last == null) {
                            when (val post = sender.post(emptyList())) {
                                Post.Unauthorized -> prefs.refuse(gen, now)
                                is Post.Keep -> {
                                    backOff(post, now)
                                    return
                                }
                                else -> {}
                            }
                        }
                        failures = 0
                        needsNetwork = false
                        return
                    }
                    Sent.Some -> failures = 0
                    is Sent.Retry -> {
                        backOff(sent.post, now)
                        return
                    }
                    Sent.Stopped -> {
                        prefs.refuse(gen, now)
                        return
                    }
                }
            }
        } finally {
            sender.last?.let { prefs.posted(System.currentTimeMillis(), it) }
            sender.skewMs?.let { skew ->
                track.read()?.let { state ->
                    val anchored = Tracker.anchor(state, skew)
                    if (anchored != state) track.write(anchored)
                }
            }
        }
    }

    /**
     * Whether the round after the screen went off left the hub without the word that the phone sleeps,
     * and one at [at] (System.currentTimeMillis) may send it: the send failed and backs off no longer
     * than to then, or the history didn't have the screen off yet.
     */
    fun sleepUnsent(at: Long): Boolean =
        if (failures > 0) nextTry <= at else prefs.usageAccess && track.read()?.screenOn == true

    /** A new token or hub: try at once. */
    fun reset() {
        failures = 0
        nextTry = 0
    }

    companion object {
        const val LAG_MS = Collector.LAG_MS
        const val RETRY_MS = 60_000L
        const val MAX_RETRY_MS = 30 * 60_000L
        const val MAX_BATCHES = 40
    }
}
