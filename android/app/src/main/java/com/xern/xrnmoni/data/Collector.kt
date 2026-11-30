package com.xern.xrnmoni.data

import com.xern.xrnmoni.domain.Health
import com.xern.xrnmoni.domain.TrackState
import com.xern.xrnmoni.domain.Tracker
import com.xern.xrnmoni.domain.Usage
import java.time.ZoneId

/** What the reading keeps in the app's preferences between rounds ([Prefs]). */
interface CollectMemo {
    val installId: String
    var bootKey: String?
    var usageAccess: Boolean
    var statusLast: String?
    var statusAt: Long
    fun noteRead(at: Long)
}

/** What asking the hub for its clock got ([Round.ask]). */
sealed interface HubAnswer {
    /** No answer: no network, the hub down or busy, or the phone backing off. */
    data object None : HubAnswer

    /** The token was refused: as with no token, nothing is read that could land in the wrong time. */
    data object Refused : HubAnswer

    /** The hub answered: the phone's clock is [skewMs] ahead of the hub's, null where it sent no Date. */
    data class Clock(val skewMs: Long?) : HubAnswer
}

/** What the phone is like this round, read by the [Recorder] (none of it reachable off a phone). */
class Round(
    /** The clock (System.currentTimeMillis). */
    val now: Long,
    /** The time since boot (SystemClock.elapsedRealtime). */
    val elapsed: Long,
    /** Names this boot. */
    val boot: String,
    /** Whether Usage access is on. */
    val allowed: Boolean,
    /** Each part of what the phone lets xrnmoni do ([Health]). */
    val health: () -> Map<String, String>,
    /** The usage history from begin to end (ms). */
    val read: (Long, Long) -> List<Usage>,
    /** Asks the hub how far the phone's clock is ahead of its own ([HubAnswer]). */
    val ask: () -> HubAnswer,
    /** Whether the hub can be asked at all (a hub and a token it hasn't refused). */
    val canAsk: Boolean,
    /** Whether this is the round of the screen coming on or the phone unlocked: a `wake` point goes first. */
    val wake: Boolean = false,
)

/**
 * The reading half of a round: the clock check, the hub's clock in a new boot, the screen coming on
 * or the phone unlocked, the parts' statuses, the boot, and the usage history since the last round,
 * into the outbox. Every time it queues is the time as it happened (the offset taken off), and so
 * is the time it queues them at.
 */
class Collector(
    private val memo: CollectMemo,
    private val outbox: Outbox,
    private val track: TrackFile,
    private val label: (String) -> String,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    private var statusSent = false // this start of the app hasn't sent the parts' statuses yet

    fun collect(r: Round) {
        val now = r.now
        val bootMs = now - r.elapsed
        val tracker = Tracker(memo.installId, zone(), label, currentBoot = bootMs)
        // The clock first, with or without usage access: a change moves the state with the history.
        val clock = tracker.clock(track.read() ?: TrackState(cursor = now - FIRST_MS), now, r.elapsed, r.boot)
        var state = clock.state
        outbox.add(clock.events, now - state.offset)
        track.write(state)
        memo.usageAccess = r.allowed
        if (state.anchored != r.boot) {
            // A new boot, or the first run: the clock may have been set where no run saw it, and the
            // history moved with it. The hub's clock says by how much; until it answers, the history
            // waits (the phone keeps a week of it), except where the hub can't answer for a long while.
            // An answer without a Date is the hub there with its clock unknown: no use waiting for
            // one, so it is read at once, as after the long wait. Without a token, or with one the hub
            // refused, nothing is read.
            if (!r.canAsk) return
            val skew = when (val answer = r.ask()) {
                is HubAnswer.Clock -> answer.skewMs
                HubAnswer.Refused -> return
                HubAnswer.None -> if (r.elapsed < WAIT_MS) return else null
            }
            val step = tracker.rebase(state, skew, now, r.boot)
            state = step.state
            outbox.add(step.events, now - state.offset)
            track.write(state)
        }
        val woke = state.wokeAt
        if (r.wake && (woke == null || now > woke)) {
            // The screen came on, or the phone was unlocked. The history of it is read a round or
            // two later, and what it opens goes only once a whole minute of it is over: until then
            // the hub's newest word would be the sleep, or the lock screen's stretch, both of which
            // excuse a phone's quiet, and recording stopped right after the phone is unlocked would
            // pass for the phone still put down. This point says at once that it isn't.
            outbox.add(listOf(tracker.wakeEvent(now, "${r.boot} ${r.elapsed}", state.offset)), now - state.offset)
            state = state.copy(wokeAt = now)
            track.write(state)
        }
        // What the phone allows goes to the parents even when it allows nothing to be recorded.
        val parts = r.health()
        if (Health.due(parts, Health.decode(memo.statusLast), memo.statusAt, now, fresh = !statusSent)) {
            outbox.add(Health.points(memo.installId, parts, now - state.offset), now - state.offset)
            memo.statusLast = Health.encode(parts)
            memo.statusAt = now
            statusSent = true
        }
        if (!r.allowed) return // the history stays on the phone; it is read once access is on
        if (memo.bootKey != r.boot) {
            outbox.add(listOf(tracker.bootEvent(bootMs, r.boot, state.offset)), now - state.offset)
            memo.bootKey = r.boot
        }
        val begin = maxOf(state.cursor, now - KEPT_MS)
        val end = now - LAG_MS
        if (end > begin) {
            val step = tracker.run(state, r.read(begin, end), begin, end)
            outbox.add(step.events, now - state.offset)
            track.write(step.state)
        }
        memo.noteRead(now)
        // The outbox's age cap counts in the time as it is: a clock set a month ahead drops nothing.
        outbox.trim(now - state.offset)
    }

    companion object {
        /** The broadcasts whose round is a [Round.wake]: the screen coming on, and the phone unlocked. */
        val WAKE_ACTIONS = setOf("android.intent.action.SCREEN_ON", "android.intent.action.USER_PRESENT")

        const val FIRST_MS = 3_600_000L // the first round reads the last hour
        const val KEPT_MS = 7 * 86_400_000L // never further back than the phone keeps
        const val LAG_MS = 2_000L // events that land a moment late are still read

        /** A new boot whose hub hasn't answered for this long reads its history without the hub's clock. */
        const val WAIT_MS = 12 * 3_600_000L
    }
}
