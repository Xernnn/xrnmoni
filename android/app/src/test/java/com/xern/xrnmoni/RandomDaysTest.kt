package com.xern.xrnmoni

import com.xern.xrnmoni.domain.Event
import com.xern.xrnmoni.domain.TrackState
import com.xern.xrnmoni.domain.Tracker
import com.xern.xrnmoni.domain.Usage
import com.xern.xrnmoni.domain.UsageType.ACTIVITY_PAUSED
import com.xern.xrnmoni.domain.UsageType.ACTIVITY_RESUMED
import com.xern.xrnmoni.domain.UsageType.ACTIVITY_STOPPED
import com.xern.xrnmoni.domain.UsageType.DEVICE_SHUTDOWN
import com.xern.xrnmoni.domain.UsageType.DEVICE_STARTUP
import com.xern.xrnmoni.domain.UsageType.KEYGUARD_HIDDEN
import com.xern.xrnmoni.domain.UsageType.KEYGUARD_SHOWN
import com.xern.xrnmoni.domain.UsageType.SCREEN_INTERACTIVE
import com.xern.xrnmoni.domain.UsageType.SCREEN_NON_INTERACTIVE
import java.time.LocalDateTime
import java.time.ZoneId
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Random days on a made-up phone, read by the tracker in rounds of random length and held against what
 * was on its screen. The phone writes its history as Android 10 to 16 do (read from their source:
 * ActivityRecord.setState, UsageStatsService, UserUsageStatsService.init), which is where the order of
 * the records here comes from; it was not taken from a real phone.
 */
class RandomDaysTest {
    private val zone = ZoneId.of("Pacific/Auckland")
    private var putDown = 0 // rounds just after the screen went off that were looked at
    private val from = LocalDateTime.of(2026, 11, 20, 6, 0).atZone(zone).toInstant().toEpochMilli()

    @Test fun whatWasOnTheScreenIsWhatIsRecorded() {
        val kinds = mutableMapOf<String, Int>()
        for (seed in 1..DAYS) {
            val day = Day(Random(seed), from)
            day.live()
            val (events, boots) = read(day, Random(-seed))
            val spans = events.filter { it.end > it.start }.sortedBy { it.start }
            spans.zipWithNext().forEach { (a, b) -> assertTrue("day $seed: $a overlaps $b", a.end <= b.start + 1e-6) }
            assertEquals("day $seed", events.size, events.map { it.id }.toSet().size)
            // Only the boots whose startup no round of their own read, if it was saved: the Collector
            // reports the others.
            assertEquals("day $seed: boots", day.records.count { it.usage.type == DEVICE_STARTUP && it.kept && !day.boots[it.boot].known }, boots)
            differences(day.truth, spans).firstOrNull()?.let { (at, wrong) ->
                val near = day.records.filter { it.usage.time in at - 30_000..at + 10_000 }.sortedBy { it.usage.time }
                throw AssertionError("day $seed: $wrong; the records near it:\n" + near.joinToString("\n") { "+${(it.usage.time - from) / 1000.0} boot ${it.boot} ${it.usage}" })
            }
            day.did.forEach { (k, n) -> kinds.merge(k, n, Int::plus) }
        }
        // Every kind of thing happened often enough for the days to mean something.
        assertEquals(Day.KINDS.toSet(), kinds.filterValues { it >= DAYS / 4 }.keys)
        assertTrue("$putDown", putDown > DAYS * 5)
    }

    /** The day read as the Collector reads it, each round up to its time less the read lag. */
    private fun read(day: Day, r: Random): Pair<List<Event>, Int> {
        val tracker = Tracker("install-a", zone)
        val out = mutableListOf<Event>()
        var s = TrackState(cursor = from)
        for ((n, boot) in day.boots.withIndex()) {
            // What this boot's history holds: its own records, and what was saved of the earlier ones.
            val history = day.records.filter { it.boot == n || it.boot < n && it.kept }.map { it.usage }.sortedBy { it.time }
            var i = 0
            for (now in boot.rounds) {
                val elapsed = now - boot.at + r.nextLong(-SWAY, SWAY) // the boot time comes out a little different each time
                s = tracker.clock(s, now, elapsed, "count $n").also { out += it.events }.state
                if (s.anchored != "count $n") {
                    s = tracker.rebase(s, 0, now, "count $n", began = now - elapsed).also { out += it.events }.state
                }
                val end = now - LAG_MS
                if (end <= s.cursor) continue
                while (i < history.size && history[i].time < s.cursor) i++
                var j = i
                while (j < history.size && history[j].time < end) j++
                s = tracker.run(s, history.subList(i, j), s.cursor, end).also { out += it.events }.state
                val off = boot.putDown[now] ?: continue
                if (history.any { it.time in off until end && it.type == SCREEN_INTERACTIVE }) continue
                // The hub's pick of the phone's newest word, which its silence is held against.
                val newest = out.takeLast(50).maxWith(compareBy({ it.end }, { it.end <= it.start }))
                assertEquals("the word at +${(now - from) / 1000.0}, the screen off since +${(off - from) / 1000.0}", "sleep", newest.type)
                putDown++
            }
        }
        return out to out.count { it.type == "boot" }
    }

    /** When the events say anything but what was on the screen, and what they say. */
    private fun differences(truth: List<Span>, events: List<Event>): List<Pair<Long, String>> {
        val out = mutableListOf<Pair<Long, String>>()
        var i = 0
        for (t in truth) {
            if (t.what == null) continue
            var at = t.start
            while (at < t.end) {
                while (i < events.size && ms(events[i].end) <= at) i++
                val e = events.getOrNull(i)?.takeIf { ms(it.start) <= at }
                val until = minOf(t.end, if (e != null) ms(e.end) else events.getOrNull(i)?.let { ms(it.start) } ?: t.end)
                val said = e?.let { it.title ?: it.type }
                if (said != t.what) out += at to "$said for ${until - at} ms at +${(at - from) / 1000.0} s, where it was ${t.what}"
                at = until
            }
        }
        return out
    }

    private fun ms(s: Double) = Math.round(s * 1000)

    /** What was on the screen from [start] to [end]: an app, "locked", "sleep", or null where nobody can say. */
    private class Span(val start: Long, val end: Long, val what: String?)

    /** One record, the [boot] that wrote it, and whether it was saved before the power went. */
    private class Record(val usage: Usage, val boot: Int, val kept: Boolean = true)

    /**
     * One boot of the phone, and when xrnmoni read the history in it; never, where it wasn't started.
     * [putDown]: which of those rounds are the first after a screen-off, and when that was.
     */
    private class Boot(val at: Long, startup: Long, val rounds: List<Long>, val putDown: Map<Long, Long>) {
        /** A round of its own read its startup. */
        val known = rounds.any { it - LAG_MS > startup }
    }

    private class Page(val pkg: String, val cls: String)

    private class Day(private val r: Random, private val from: Long) {
        val records = mutableListOf<Record>()
        val truth = mutableListOf<Span>()
        val boots = mutableListOf<Boot>()
        val did = mutableMapOf<String, Int>()

        private var t = from
        private val home = Page("launcher", "Home")
        private val tasks = linkedMapOf<String, MutableList<Page>>()
        private val front = mutableListOf(home) // the pages on the screen, the one last opened last
        private val stops = mutableMapOf<Page, Record>() // stops still to come, dropped if the page is back first
        private var bootAt = from - 3_600_000
        private var unlockedAt = from
        private var startup = from
        private var saved = from
        private var seen = true
        private var lock = r.nextInt(4) > 0 // one phone in four has no lock screen
        private var locked = false

        private fun some(from: Int, until: Int) = r.nextLong(from.toLong(), until.toLong())

        /** Mostly short, now and then most of an hour. */
        private fun awhile() = 1_000 + (r.nextDouble().let { it * it * it * it } * 50 * 60_000).toLong()

        private fun record(type: Int, page: Page? = null, at: Long = t) =
            Record(Usage(at, type, page?.pkg ?: "android", page?.cls), boots.size).also { records += it }

        private fun pass(ms: Long, what: String?) {
            if (ms > 0) truth += Span(t, t + ms, what)
            t += ms
        }

        private fun use(ms: Long = awhile()) = pass(ms, front.last().pkg)

        private fun resume(page: Page) {
            stops.remove(page)?.let { if (it.usage.time >= t) records -= it }
            record(ACTIVITY_RESUMED, page)
        }

        /** The stop comes once the next page has settled, up to some seconds on. */
        private fun pause(page: Page, stopped: Boolean = true) {
            record(ACTIVITY_PAUSED, page)
            if (stopped) stops[page] = record(ACTIVITY_STOPPED, page, t + some(300, 9_000))
        }

        private fun swap(old: Page, new: Page, stopped: Boolean = true) {
            if (old === new) return
            pause(old, stopped)
            pass(some(5, 900), null)
            resume(new)
            front -= old
            front -= new
            front += new
        }

        private fun top(pkg: String) = tasks[pkg]?.lastOrNull() ?: home

        private fun newPage(): Page {
            val now = front.last()
            // Often another page of the very class that is open: a product from a product.
            if (now !== home && r.nextInt(3) == 0) return Page(now.pkg, now.cls)
            return Page("app${r.nextInt(6)}", "Page${r.nextInt(3)}")
        }

        private fun open(page: Page = newPage()) {
            val old = front.last()
            tasks.getOrPut(page.pkg) { mutableListOf() } += page
            swap(old, page)
        }

        private fun back() {
            val old = front.last()
            tasks[old.pkg]?.remove(old)
            swap(old, top(old.pkg))
        }

        private fun goHome() {
            while (front.size > 1) pause(front.removeAt(0))
            swap(front.last(), home)
        }

        fun live(until: Long = from + 24 * 3_600_000L) {
            resume(home)
            use()
            while (t < until) {
                val kind = KINDS[r.nextInt(KINDS.size)]
                did.merge(kind, 1, Int::plus)
                when (kind) {
                    "open" -> open()
                    "back" -> back()
                    "home" -> goHome()
                    "switch" -> tasks.keys.toList().randomOrNull(r)?.let { swap(front.last(), top(it)) }
                    "through" -> through()
                    "dialog" -> dialog()
                    "beside" -> beside()
                    "crash" -> crash()
                    "off" -> { screenOff(); screenOn() }
                    "restart" -> if (r.nextInt(3) == 0) restart(powerLost = false)
                    "power" -> if (r.nextInt(3) == 0) restart(powerLost = true)
                }
                use()
            }
            while (!seen) restart(powerLost = false)
            screenOff()
            t += 10 * 60_000
            endBoot(t)
        }

        /** A page that only opens another: a link, a sign-in; sometimes gone before it shows. */
        private fun through() {
            val middle = Page("app${r.nextInt(6)}", "Through")
            val old = front.last()
            if (r.nextBoolean()) {
                swap(old, middle)
                pass(some(5, 1_500), null)
                open(Page(old.pkg, old.cls))
                tasks[old.pkg]?.remove(old)
            } else {
                val next = newPage()
                tasks.getOrPut(next.pkg) { mutableListOf() } += next
                pause(old)
                pass(some(5, 300), null)
                pause(middle)
                pass(some(5, 300), null)
                resume(next)
                front -= old
                front += next
            }
        }

        /** A question over the app (a permission): the app is paused, never stopped, and goes on after it. */
        private fun dialog() {
            val old = front.last()
            val ask = Page("permissions", "Ask")
            swap(old, ask, stopped = false)
            use(some(500, 20_000))
            swap(ask, old)
        }

        /** Two apps on the screen, side by side or one floating; then either is closed. */
        private fun beside() {
            if (front.size > 1) return
            val old = front.last()
            val over = newPage()
            tasks.getOrPut(over.pkg) { mutableListOf() } += over
            resume(over)
            front += over
            use()
            if (r.nextInt(4) == 0) { screenOff(); screenOn(); use() }
            if (seen && r.nextInt(3) == 0) open()
            val gone = if (r.nextBoolean()) front.last() else old
            if (gone !in front || front.size < 2) return
            pause(gone)
            front -= gone
        }

        /**
         * Gone while in front: its stop is written with no pause before it. Not beside another app: where
         * a dialog paused a page of its class before, the history can't tell this stop from that page's,
         * and nothing resumes after it to put that right.
         */
        private fun crash() {
            val old = front.last()
            if (old === home || front.size > 1) return
            tasks[old.pkg]?.remove(old)
            record(ACTIVITY_STOPPED, old)
            pass(some(5, 900), null)
            front.clear()
            front += home
            resume(home)
        }

        private fun screenOff() {
            val early = r.nextBoolean()
            if (early) front.forEach { pause(it, stopped = false) }
            pass(some(0, 40), null)
            record(SCREEN_NON_INTERACTIVE)
            if (!early) front.forEach { pause(it, stopped = false) }
            stops.values.filter { it.usage.time >= t }.forEach { records -= it }
            val gone = stops.filterValues { it.usage.time >= t }.keys
            stops.clear()
            (gone + front).forEach { record(ACTIVITY_STOPPED, it, t + some(1, 400)) }
            pass(some(500, 1_000), "sleep")
            if (lock && !locked && r.nextInt(5) > 0) {
                record(KEYGUARD_SHOWN)
                locked = true
            }
            pass(awhile() * 2, "sleep")
        }

        private fun screenOn() {
            record(SCREEN_INTERACTIVE)
            while (locked) {
                pass(some(300, 60_000), "locked")
                if (r.nextInt(3) == 0) { // only looked at
                    record(SCREEN_NON_INTERACTIVE)
                    pass(awhile(), "sleep")
                    record(SCREEN_INTERACTIVE)
                } else {
                    record(KEYGUARD_HIDDEN)
                    locked = false
                }
            }
            pass(some(1, 800), null)
            front.shuffled(r).also { front.clear() }.forEach {
                resume(it)
                front += it
                pass(some(1, 20), null)
            }
        }

        /** Off and on again, by its menu or because the power went; now and then for hours. */
        private fun restart(powerLost: Boolean) {
            val asleep = r.nextInt(4) == 0
            if (asleep) screenOff()
            val rounds = endBoot(t)
            // The history is saved every 20 minutes and as the phone is shut down. What wasn't is gone for
            // the boots after this one, all of the boot if it was that short; its own rounds have read it.
            val before = saved
            if (!powerLost) saved = t else (t - some(0, 20 * 60_000)).let { if (it > startup) saved = it }
            for ((i, rec) in records.withIndex()) {
                if (rec.boot == boots.size - 1 && (rec.usage.time > saved || saved == before)) records[i] = Record(rec.usage, rec.boot, kept = false)
            }
            if (powerLost) forget(maxOf(saved, (rounds.lastOrNull() ?: 0) - LAG_MS, bootAt), t)
            records.removeAll { it.boot == boots.size - 1 && it.usage.time > t }
            record(DEVICE_SHUTDOWN, at = saved) // written at the next boot's first unlock
            stops.clear()
            tasks.clear()
            front.clear()
            front += home
            pass(some(20_000, 60_000) + if (r.nextInt(3) == 0) r.nextLong(8 * 3_600_000L) else 0, "sleep")
            pass(SWAY, null)

            bootAt = t
            seen = r.nextInt(4) > 0
            if (r.nextInt(6) == 0) lock = !lock
            locked = false
            pass(some(10_000, 30_000), null)
            if (lock) {
                record(KEYGUARD_SHOWN)
                pass(some(1_000, 30_000), "locked")
                while (r.nextInt(3) == 0) {
                    record(SCREEN_NON_INTERACTIVE)
                    pass(awhile(), "sleep")
                    record(SCREEN_INTERACTIVE)
                    pass(some(1_000, 30_000), "locked")
                }
                record(KEYGUARD_HIDDEN)
            }
            // The first unlock: the startup is written then too, before or after the lock screen has gone.
            unlockedAt = t
            pass(some(300, 800), null)
            resume(home)
            startup = record(DEVICE_STARTUP, at = t + some(-900, 300)).usage.time
            pass(some(300, 400), null)
        }

        /** What nobody can know between [a] and [b]: the power went before it was saved or read. */
        private fun forget(a: Long, b: Long) {
            val spans = truth.toList()
            truth.clear()
            for (s in spans) {
                if (s.end <= a || s.start >= b) { truth += s; continue }
                if (s.start < a) truth += Span(s.start, a, s.what)
                truth += Span(maxOf(s.start, a), minOf(s.end, b), null)
                if (s.end > b) truth += Span(b, s.end, s.what)
            }
        }

        /** The boot is over at [end]: when xrnmoni read the history in it, from a second after the unlock on. */
        private fun endBoot(end: Long): List<Long> {
            val rounds = mutableListOf<Long>()
            var at = unlockedAt + some(1_000, 60_000)
            while (seen && at < end) {
                rounds += at
                at += if (r.nextInt(60) == 0) r.nextLong(3 * 3_600_000L) else some(500, 240_000)
            }
            val first = rounds.firstOrNull() ?: end
            val putDown = records.filter { it.boot == boots.size && it.usage.type == SCREEN_NON_INTERACTIVE }
                .associate { it.usage.time + some(0, 300) + Tracker.SCREEN_OFF_ROUNDS_MS.first() to it.usage.time }
                .filterKeys { it in first until end }
            rounds += putDown.keys
            rounds.sort()
            // The last round of the day, once everything is over.
            if (end >= from + 24 * 3_600_000L) rounds += end
            boots += Boot(bootAt, startup, rounds, putDown)
            // The lock screen of a boot xrnmoni didn't run in may be put down as the phone off.
            if (!boots.last().known) forget(bootAt, unlockedAt)
            return rounds
        }

        companion object {
            val KINDS = listOf("open", "back", "home", "switch", "through", "dialog", "beside", "crash", "off", "restart", "power")
        }
    }

    private companion object {
        const val DAYS = 400
        const val LAG_MS = 2_000L
        const val SWAY = 400L
    }
}
