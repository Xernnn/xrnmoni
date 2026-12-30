package com.xern.xrnmoni.domain

/**
 * What the phone lets xrnmoni do, sent as `status` points the hub shows the parents: the part in
 * `app`, "ok" or the problem in `title`. "usage access" off: nothing is recorded. "notifications"
 * off: the phone no longer shows that xrnmoni records. "battery" restricted, "autostart" off: the
 * phone may stop it. Every part goes when the app starts, when any changes, and at least every
 * [EVERY_MS], so the hub always has a picture of each part, even from a phone that records nothing.
 */
object Health {
    const val EVERY_MS = 6 * 3_600_000L

    /** Whether [parts] go now: a fresh start of the app, a change since [last], or [EVERY_MS] since [lastAt] (ms). */
    fun due(parts: Map<String, String>, last: Map<String, String>?, lastAt: Long, now: Long, fresh: Boolean): Boolean =
        fresh || parts != last || now - lastAt >= EVERY_MS || now < lastAt

    /** One point per part at [at] (ms, the time as it is, the clock's offset taken off). */
    fun points(install: String, parts: Map<String, String>, at: Long): List<Event> = parts.map { (part, state) ->
        Event(
            id = Ids.derived("android", install, "status", part, at),
            type = "status",
            app = part,
            title = state,
            start = at / 1000.0,
            end = at / 1000.0,
            duration = 0.0,
        )
    }

    /**
     * Notifications show that xrnmoni records only while the app's notifications are on and its
     * Recording channel isn't blocked ([channelImportance] 0, NotificationManager.IMPORTANCE_NONE):
     * either off hides it. The setup screen's row and the status point both ask this.
     */
    fun notificationsOk(appEnabled: Boolean, channelImportance: Int?): Boolean = appEnabled && channelImportance != 0

    /**
     * The phone leaves xrnmoni alone only while it is exempt from battery optimisation and not
     * restricted in the background (Settings › Apps › Battery, "Restricted"): either can stop it.
     */
    fun batteryOk(ignoringOptimizations: Boolean, backgroundRestricted: Boolean): Boolean =
        ignoringOptimizations && !backgroundRestricted

    /**
     * Android 15 and later refuse Usage access to an app installed from a file or a browser until
     * "Allow restricted settings" is chosen in its App info, a choice that is only there once Usage
     * access has been tried ([opened]) and refused. So the way there is shown then and not before.
     */
    fun restricted(sdk: Int, opened: Boolean, allowed: Boolean): Boolean = sdk >= 35 && opened && !allowed

    /** [parts] as kept between runs, one "part=state" a line. */
    fun encode(parts: Map<String, String>): String = parts.entries.joinToString("\n") { "${it.key}=${it.value}" }

    fun decode(text: String?): Map<String, String>? =
        text?.lines()?.filter { '=' in it }?.associate { it.substringBefore('=') to it.substringAfter('=') }
}
