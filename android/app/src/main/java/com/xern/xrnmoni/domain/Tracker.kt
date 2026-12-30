package com.xern.xrnmoni.domain

import java.time.Instant
import java.time.ZoneId
import kotlin.math.abs
import kotlinx.serialization.Serializable

/** One record of the phone's usage history (UsageEvents.Event), with no android.* in it. */
data class Usage(val time: Long, val type: Int, val pkg: String, val cls: String? = null)

/** The UsageEvents.Event types the tracker reads. */
object UsageType {
    const val ACTIVITY_RESUMED = 1
    const val ACTIVITY_PAUSED = 2
    const val SCREEN_INTERACTIVE = 15
    const val SCREEN_NON_INTERACTIVE = 16
    const val KEYGUARD_SHOWN = 17
    const val KEYGUARD_HIDDEN = 18
    const val ACTIVITY_STOPPED = 23
    const val DEVICE_SHUTDOWN = 26
    const val DEVICE_STARTUP = 27

    val read = setOf(
        ACTIVITY_RESUMED, ACTIVITY_PAUSED, SCREEN_INTERACTIVE, SCREEN_NON_INTERACTIVE, KEYGUARD_SHOWN,
        KEYGUARD_HIDDEN, ACTIVITY_STOPPED, DEVICE_SHUTDOWN, DEVICE_STARTUP,
    )
}

/** The interval the phone is in: what, since when, and where its unsent part begins ([sent]). Times in ms. */
@Serializable
data class Open(val type: String, val pkg: String? = null, val label: String? = null, val start: Long, val sent: Long)

/** An activity, by its app and class: which of two of the same class it is, the history doesn't say. */
@Serializable
data class Act(val pkg: String, val cls: String? = null)

/**
 * Everything the tracker carries from one run to the next. [cursor]: the usage history before it
 * has been read. [alive]: the last moment the phone is known to have been on (an event, or a run).
 * These and [open] are in the phone's own clock, as its usage history is.
 *
 * [resumed]: the activities in front, the newest last; more than one side by side or with a window
 * floating over another. [paused]: those that left, their stop still to come, the newest last.
 * [slept]: the screen went off since the last activity came to the front.
 *
 * [boot], [wall] and [elapsed]: the boot, the clock (System.currentTimeMillis) and the time since
 * boot (SystemClock.elapsedRealtime) at the last run, for [Tracker.clock]. [offset]: how far the
 * phone's clock is ahead of the time (ms), from the changes seen; every time sent has it taken off.
 * [anchored]: the boot in which this state was last checked against the hub's clock
 * ([Tracker.rebase]); the history is read only in that boot. [began]: when that boot began, in the
 * phone's clock, until the history is read past it. [wokeAt]: the last `wake` point's time, in the
 * phone's clock.
 */
@Serializable
data class TrackState(
    val cursor: Long,
    val alive: Long = cursor,
    val screenOn: Boolean = true,
    val locked: Boolean = false,
    val resumed: List<Act> = emptyList(),
    val paused: List<Act> = emptyList(),
    val slept: Boolean = false,
    val open: Open? = null,
    val boot: String? = null,
    val wall: Long? = null,
    val elapsed: Long? = null,
    val offset: Long = 0,
    val anchored: String? = null,
    val began: Long? = null,
    val wokeAt: Long? = null,
) {
    /**
     * The activity in front: the newest still resumed, or the one just paused, until the next one
     * resumes. After the screen was off, only a resume brings a paused one back.
     */
    val front: Act? get() = resumed.lastOrNull() ?: paused.lastOrNull().takeIf { !slept }
}

/** A run's outcome: the state for the next run and the events to send. */
data class Step(val state: TrackState, val events: List<Event>)

/**
 * Turns the phone's usage history into the desktop agent's intervals: `app` while an app is in
 * front, `locked` while the lock screen shows with the screen on, `sleep` while the screen is off
 * (or the phone is off). Sleep beats locked beats the app, as on the desktop.
 *
 * Every interval is cut into pieces of at most [CHUNK_MS] and at each local midnight, counted from
 * its start, and each piece's id comes from the install, the interval and the piece's start: the
 * same history read again, or read in two runs instead of one, gives the same events. An interval
 * still open at the end of a run sends its whole pieces; the last, partial one waits for the next.
 * A sleep's first [WORD_MS] is a piece of its own, so the first run after the screen goes off has it
 * to send: the hub's newest word from a phone put down is then a sleep.
 *
 * [install]: this install's own random id, so two phones never make the same event id (the hub's
 * ids are unique across devices).
 */
class Tracker(
    private val install: String,
    private val zone: ZoneId,
    private val label: (String) -> String = { it },
) {
    /** Reads [usage] from [begin] up to [end] (ms, end excluded) on from [state]. */
    fun run(state: TrackState, usage: List<Usage>, begin: Long, end: Long): Step {
        val out = mutableListOf<Event>()
        var s = state
        if (begin > s.cursor) {
            // History was skipped (more than the phone keeps): what was open ends where the phone was
            // last seen, and nothing is known about what came between. The clock is as it was.
            s = close(s, maxOf(s.alive, s.open?.sent ?: 0), out)
            s = TrackState(cursor = begin, offset = s.offset, boot = s.boot, wall = s.wall, elapsed = s.elapsed, anchored = s.anchored, began = s.began)
        }
        val records = usage.filter { it.time >= s.cursor && it.time < end }.sortedBy { it.time }
        unseenStart(s, records)?.let { s = started(s, it, out) }
        for (u in records) {
            if (s.began.let { it != null && it <= u.time }) s = thisBoot(s, out)
            s = apply(s, u, out)
            s = settle(s, u.time, out)
        }
        if (s.began.let { it != null && it < end }) s = thisBoot(s, out)
        s = s.copy(cursor = maxOf(s.cursor, end), alive = maxOf(s.alive, end))
        return Step(flushWhole(s, end, out), out)
    }

    /**
     * When a boot no run saw began, if the power was lost before it: Android then writes a shutdown at
     * its last save, which was read long before, so a startup comes with no shutdown first, and the
     * records before it (the lock screen's, kept until the first unlock) are that boot's already. Only
     * where this boot is a later one ([TrackState.began]); a startup of its own is no such thing.
     */
    private fun unseenStart(s: TrackState, records: List<Usage>): Long? {
        val began = s.began ?: return null
        val first = records.firstOrNull { it.type == UsageType.DEVICE_SHUTDOWN || it.type == UsageType.DEVICE_STARTUP }
        return records.firstOrNull()?.time?.takeIf { first?.type == UsageType.DEVICE_STARTUP && it < began }
    }

    private fun thisBoot(s: TrackState, out: MutableList<Event>) = started(s, maxOf(s.began ?: 0, s.cursor), out).copy(began = null)

    /**
     * The phone started at [t]. With no shutdown before it (the power lost, a crash, Android 9, which
     * records none) it was off from when it was last seen, not in the app that was in front then. What
     * shows after it, the lock screen too, the history says: a phone may have none.
     */
    private fun started(s: TrackState, t: Long, out: MutableList<Event>): TrackState {
        val off = if (s.screenOn) settle(s.copy(screenOn = false), maxOf(s.alive, s.open?.sent ?: 0), out) else s
        return settle(off.copy(screenOn = true, locked = false, resumed = emptyList(), paused = emptyList()), t, out)
    }

    /**
     * Checks the phone's clock before a run: [wall] is System.currentTimeMillis, [elapsed]
     * SystemClock.elapsedRealtime, [boot] names this boot. Within one boot the two move together,
     * so a difference since the last run is the clock being set. Android's usage history moves with
     * the clock once it moves more than [SHIFT_SLACK_MS] (UsageStatsService shifts the days it has
     * kept by the change, as network time stepping it does too), so the state moves by the same
     * amount: nothing is read twice or skipped, and what was in front isn't stretched over the jump.
     * A change of more than [CLOCK_SLACK_MS] is a person setting it (a child moving it on a day for
     * a game, and back): [TrackState.offset] adds those up and is taken off every time sent, so the
     * hub gets the times as they happened, and each goes as a `clock` point titled with it ("+2d 3h",
     * "-45m"). A smaller one is network time putting the clock right, which the offset leaves alone.
     * A change in a boot no run saw is [rebase]'s.
     */
    fun clock(state: TrackState, wall: Long, elapsed: Long, boot: String): Step {
        val out = mutableListOf<Event>()
        var s = state
        val lastWall = s.wall
        val lastElapsed = s.elapsed
        if (s.boot == boot && lastWall != null && lastElapsed != null && elapsed >= lastElapsed) {
            val jump = (wall - lastWall) - (elapsed - lastElapsed)
            if (abs(jump) > SHIFT_SLACK_MS) {
                s = shift(s, jump)
                if (abs(jump) > CLOCK_SLACK_MS) {
                    s = s.copy(offset = s.offset + jump)
                    out += clockPoint(jump, wall - s.offset, boot, lastElapsed)
                }
            }
        }
        return Step(s.copy(boot = boot, wall = wall, elapsed = elapsed), out)
    }

    /**
     * Checks [state] against the hub's clock in a boot before its history is read: [skew] is how far
     * the phone's clock is ahead of the hub's (ms), null when the hub couldn't be asked for long.
     *
     * The clock can be set in a boot before xrnmoni runs in it (Autostart off, the app stopped), and
     * Android moves the history with it, but [clock] sees only changes between two of its runs in one
     * boot. A state from an earlier boot that the hub vouched for then is out by how far the phone's
     * clock has moved against the hub since: it moves by that, a `clock` point says so, and the offset
     * becomes the hub's. Nearer than [ANCHOR_SLACK_MS] it stands, the hub's answer being the rougher.
     * A state with no such boot (the first run, or a phone just updated) is in this boot's clock
     * already: only its offset is taken from the hub, so a phone whose clock is wrong from the start
     * still sends the time as it is.
     *
     * A cursor still ahead of the clock, which no change explains, would read nothing until the clock
     * caught up: reading starts again from now, and the offset moves by that much where the hub
     * couldn't say.
     *
     * It runs once a boot, so this is also where the boot is noted: [began], when it began in the
     * phone's clock as it is now, for [run] to end what came before it there, once. (The clock less the
     * time since boot, it comes out a little different each time.)
     */
    fun rebase(state: TrackState, skew: Long?, wall: Long, boot: String, began: Long? = null): Step {
        val out = mutableListOf<Event>()
        var s = state
        if (skew != null) {
            val moved = skew - s.offset
            if (s.anchored != null && s.anchored != boot && abs(moved) > ANCHOR_SLACK_MS) {
                s = shift(s, moved).copy(offset = skew)
                out += clockPoint(moved, wall - skew, boot, "rebase")
            }
            s = anchor(s, skew)
        }
        if (s.cursor > wall + SHIFT_SLACK_MS) {
            val back = wall - s.cursor
            s = close(s, maxOf(s.alive, s.open?.sent ?: 0), out)
            val offset = if (skew == null) s.offset + back else s.offset
            out += clockPoint(back, wall - offset, boot, "reset")
            s = TrackState(cursor = wall, offset = offset, boot = s.boot, wall = s.wall, elapsed = s.elapsed)
        }
        return Step(s.copy(anchored = boot, began = began), out)
    }

    /** [s] with its times in the phone's clock moved by [by] ms, as Android moves the history. */
    private fun shift(s: TrackState, by: Long) = s.copy(
        cursor = s.cursor + by,
        alive = s.alive + by,
        open = s.open?.let { it.copy(start = it.start + by, sent = it.sent + by) },
        began = s.began?.plus(by),
        wokeAt = s.wokeAt?.plus(by),
    )

    private fun clockPoint(jump: Long, at: Long, boot: String, key: Any) = Event(
        id = Ids.derived("android", install, "clock", boot, key),
        type = "clock",
        title = jumpLabel(jump),
        start = at / 1000.0,
        end = at / 1000.0,
        duration = 0.0,
    )

    /** The boot this phone runs in, once per boot: its id comes from the boot count. */
    fun bootEvent(bootMs: Long, bootKey: Any, offset: Long = 0): Event = point("boot", bootMs, bootKey, offset)

    /**
     * The screen coming on or the phone unlocked, as a point at [ms]: the hub takes it as the
     * phone's newest word, so a sleep or a lock screen sent before it no longer explains a silence
     * after it. [key] tells one from the next (the boot and the time since boot).
     */
    fun wakeEvent(ms: Long, key: Any, offset: Long = 0): Event = point("wake", ms, key, offset)

    private fun apply(s: TrackState, u: Usage, out: MutableList<Event>): TrackState = when (u.type) {
        UsageType.SCREEN_INTERACTIVE -> s.copy(screenOn = true)
        UsageType.SCREEN_NON_INTERACTIVE -> s.copy(screenOn = false, slept = true)
        UsageType.KEYGUARD_SHOWN -> s.copy(locked = true)
        UsageType.KEYGUARD_HIDDEN -> unlock(s, u.time, out)
        UsageType.ACTIVITY_RESUMED -> {
            val act = Act(u.pkg, u.cls)
            // Android pauses everything with the screen off, so what is in front after it says so again.
            if (s.slept) {
                s.copy(resumed = listOf(act), paused = emptyList(), slept = false)
            } else {
                s.copy(resumed = (s.resumed + act).takeLast(ACTS))
            }
        }
        // With two apps on the screen, the one left is still resumed, and no record says so again.
        UsageType.ACTIVITY_PAUSED -> {
            val act = Act(u.pkg, u.cls)
            val newest = s.resumed.lastIndexOf(act)
            // One never seen in front (it opened another and was gone) was paused behind the last.
            val paused = if (newest >= 0) s.paused + act else listOf(act) + s.paused
            s.copy(resumed = s.resumed.filterIndexed { i, _ -> i != newest }, paused = paused.takeLast(ACTS))
        }
        // Android 10 and later stop an activity some time after the next one resumes, and that may be
        // another of the same class (a product opened from a product): a stop is the paused one's. With
        // none paused, the one in front is gone: its app crashed.
        UsageType.ACTIVITY_STOPPED -> {
            val act = Act(u.pkg, u.cls)
            if (act in s.paused) s.copy(paused = s.paused - act) else s.copy(resumed = s.resumed - act)
        }
        UsageType.DEVICE_SHUTDOWN -> {
            out += point("shutdown", u.time, u.time, s.offset)
            s.copy(screenOn = false, locked = false, resumed = emptyList(), paused = emptyList())
        }
        UsageType.DEVICE_STARTUP -> {
            // Written at the first unlock, somewhere among the records of it. An earlier boot's says that
            // it was; this boot's is left to [bootEvent], which reports it once.
            if (s.began != null) out += point("boot", u.time, u.time, s.offset)
            s.copy(screenOn = true)
        }
        else -> s
    }

    /**
     * The lock screen gone at [t]. The unlock's round sent a `wake` at once, but its broadcast can
     * come before the history has the lock screen gone: the locked stretch then ends after that
     * wake, and a locked phone's quiet is excused. Where a wake went during the stretch and before
     * its end, the stretch ends here and a wake at the same moment follows it, which the hub takes
     * as the later word. A stretch no wake went in (history read late) gets none.
     */
    private fun unlock(s: TrackState, t: Long, out: MutableList<Event>): TrackState {
        val unlocked = s.copy(locked = false)
        val open = s.open
        val woke = s.wokeAt
        if (open?.type != "locked" || woke == null || woke < open.start || woke >= t) return unlocked
        val ended = settle(unlocked, t, out)
        out += point("wake", t, "unlock $t", s.offset)
        return ended.copy(wokeAt = t)
    }

    private fun want(s: TrackState): Pair<String, String?>? = when {
        !s.screenOn -> "sleep" to null
        s.locked -> "locked" to null
        else -> s.front?.let { "app" to it.pkg }
    }

    /** At [t]: ends what is open if it's no longer what the phone is doing, and opens that. */
    private fun settle(s: TrackState, t: Long, out: MutableList<Event>): TrackState {
        val w = want(s)
        val open = s.open
        val alive = maxOf(s.alive, t)
        if (open != null && w != null && open.type == w.first && open.pkg == w.second) return s.copy(alive = alive)
        val closed = close(s, t, out)
        val next = w?.let { (type, pkg) ->
            Open(type, pkg, pkg?.let(label), start = t, sent = t)
        }
        return closed.copy(open = next, alive = alive)
    }

    private fun close(s: TrackState, t: Long, out: MutableList<Event>): TrackState {
        val open = s.open ?: return s
        for ((a, b) in pieces(open, maxOf(t, open.sent))) {
            if (a >= open.sent) out += piece(open, a, b, s.offset)
        }
        return s.copy(open = null)
    }

    /** Sends the open interval's whole pieces up to [end]; the partial last one waits. */
    private fun flushWhole(s: TrackState, end: Long, out: MutableList<Event>): TrackState {
        val open = s.open ?: return s
        var sent = open.sent
        for ((a, b) in pieces(open, end + 1)) { // a piece that [end] would cut short reaches past it here
            if (b > end) break
            if (a >= open.sent) {
                out += piece(open, a, b, s.offset)
                sent = b
            }
        }
        return s.copy(open = open.copy(sent = sent))
    }

    /** [open] up to [stop] in pieces, a sleep's first [WORD_MS] apart from the rest of its first. */
    private fun pieces(open: Open, stop: Long): List<Pair<Long, Long>> {
        val all = pieces(open.start, stop)
        val (a, b) = all.firstOrNull() ?: return all
        if (open.type != "sleep" || b - a <= WORD_MS) return all
        return listOf(a to a + WORD_MS, a + WORD_MS to b) + all.drop(1)
    }

    /** [start, stop) cut into pieces of at most [CHUNK_MS] and at every local midnight (agent.py's pieces). */
    fun pieces(start: Long, stop: Long): List<Pair<Long, Long>> {
        val out = mutableListOf<Pair<Long, Long>>()
        var a = start
        while (a < stop) {
            val b = minOf(stop, a + CHUNK_MS, nextMidnight(a))
            out += a to b
            a = b
        }
        return out
    }

    private fun nextMidnight(ms: Long): Long =
        Instant.ofEpochMilli(ms).atZone(zone).toLocalDate().plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli()

    /** A piece as sent: in the time it happened, [offset] taken off the phone's clock. */
    private fun piece(open: Open, a: Long, b: Long, offset: Long) = Event(
        id = Ids.derived("android", install, open.type, open.pkg ?: "", open.start, a),
        type = open.type,
        app = if (open.type == "app") open.label ?: open.pkg else null,
        title = open.pkg,
        start = (a - offset) / 1000.0,
        end = (b - offset) / 1000.0,
        duration = (b - a) / 1000.0,
    )

    private fun point(type: String, ms: Long, key: Any, offset: Long) = Event(
        id = Ids.derived("android", install, type, key),
        type = type,
        start = (ms - offset) / 1000.0,
        end = (ms - offset) / 1000.0,
        duration = 0.0,
    )

    companion object {
        /** The most activities kept each way: no phone shows more at once, and a record can go missing. */
        const val ACTS = 8

        /**
         * How long the first piece of a sleep is: over, with the read lag, by the first of
         * [SCREEN_OFF_ROUNDS_MS], so that round can send it.
         */
        const val WORD_MS = 1_000L

        /**
         * When to run after the screen goes off (ms after it): the first reads the screen going off,
         * ends what was in front and sends that and the sleep's first second. So within seconds the
         * hub's newest event from a phone put down is a sleep, and its silence overnight isn't taken
         * for xrnmoni stopping. The second is only for when that didn't go ([afterScreenOff]).
         */
        val SCREEN_OFF_ROUNDS_MS = longArrayOf(5_000, 67_000)

        /**
         * Runs [round] at the first of [SCREEN_OFF_ROUNDS_MS], and at the next only where [again] says
         * the hub hasn't had the sleep and may be sent it then. [wait] waits until so long (ms) after
         * the screen went off.
         */
        suspend fun afterScreenOff(wait: suspend (Long) -> Unit, round: suspend () -> Unit, again: (Long) -> Boolean) {
            for ((i, at) in SCREEN_OFF_ROUNDS_MS.withIndex()) {
                if (i > 0 && !again(at)) return
                wait(at)
                round()
            }
        }

        /** A change of the clock this big moves Android's usage history (UsageStatsService's TIME_CHANGE_THRESHOLD_MILLIS). */
        const val SHIFT_SLACK_MS = 2_000L

        /** A clock that moves this much against the time since boot was set by a person; less is network time. */
        const val CLOCK_SLACK_MS = 60_000L

        /**
         * The hub's clock is believed over [TrackState.offset] once they disagree by more than this: its
         * Date is to the second and late by at most the post's 45 s of timeouts, so more is the offset
         * being wrong (network time putting right a clock that was minutes out looks like a person
         * setting it).
         */
        const val ANCHOR_SLACK_MS = 90_000L

        /**
         * The hub's clock says the phone's is [skew] ms ahead. Far from [TrackState.offset] (a change no
         * run saw, such as one across a reboot, or a clock wrong from the start), it becomes the offset,
         * or 0 where the phone is about right (the hub's answer is to the second, and late by the trip);
         * nearer, the offset from the changes seen stands, being exact where the hub's answer isn't.
         */
        fun anchor(state: TrackState, skew: Long): TrackState = when {
            abs(skew - state.offset) <= ANCHOR_SLACK_MS -> state
            abs(skew) <= ANCHOR_SLACK_MS -> state.copy(offset = 0)
            else -> state.copy(offset = skew)
        }

        /** A clock change as a short label: its sign and its two largest units, "+2d 3h", "-45m". */
        fun jumpLabel(ms: Long): String {
            var m = (abs(ms) + 30_000) / 60_000
            val d = m / 1440
            m %= 1440
            val h = m / 60
            m %= 60
            val parts = listOfNotNull(d.takeIf { it > 0 }?.let { "${it}d" }, h.takeIf { it > 0 }?.let { "${it}h" }, m.takeIf { it > 0 }?.let { "${it}m" })
            return (if (ms < 0) "-" else "+") + parts.take(2).ifEmpty { listOf("1m") }.joinToString(" ")
        }
    }
}
