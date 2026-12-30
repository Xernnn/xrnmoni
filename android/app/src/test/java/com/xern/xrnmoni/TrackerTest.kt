package com.xern.xrnmoni

import com.xern.xrnmoni.data.Recorder
import com.xern.xrnmoni.domain.Act
import com.xern.xrnmoni.domain.Event
import com.xern.xrnmoni.domain.Ids
import com.xern.xrnmoni.domain.Open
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
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TrackerTest {
    // A zone far from UTC, so a midnight that only works in UTC would show.
    private val zone = ZoneId.of("Pacific/Auckland")
    private val labels = mapOf("com.example.chat" to "Chat", "com.example.maps" to "Maps")
    private val tracker = Tracker("install-a", zone, { labels[it] ?: it })

    private fun at(h: Int, m: Int, s: Int = 0, day: Int = 20): Long =
        LocalDateTime.of(2026, 11, day, h, m, s).atZone(zone).toInstant().toEpochMilli()

    private fun secs(ms: Long) = ms / 1000.0

    private fun state(from: Long) = TrackState(cursor = from)

    /** (type, app, start, end) of each event, for comparing the shape of a run's output. */
    private fun shape(events: List<Event>) = events.map { listOf(it.type, it.app, it.start, it.end) }

    @Test fun derivedIdsMatchTheDesktopAgents() {
        // agent.py: derived_id("boot", "laptop", 42)
        assertEquals("b2c69bef21c34f3aa638d48a6a6754e2", Ids.derived("boot", "laptop", 42))
    }

    @Test fun appSwitchesBecomeAppIntervalsCutIntoMinutePieces() {
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 2, 30), ACTIVITY_PAUSED, "com.example.chat", "Main"),
            Usage(at(10, 2, 30), ACTIVITY_RESUMED, "com.example.maps", "Map"),
            Usage(at(10, 2, 31), ACTIVITY_STOPPED, "com.example.chat", "Main"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 3))
        assertEquals(
            listOf(
                listOf("app", "Chat", secs(at(10, 0)), secs(at(10, 1))),
                listOf("app", "Chat", secs(at(10, 1)), secs(at(10, 2))),
                listOf("app", "Chat", secs(at(10, 2)), secs(at(10, 2, 30))),
            ),
            shape(step.events),
        )
        val e = step.events.first()
        assertEquals("com.example.chat", e.title)
        assertEquals(60.0, e.duration, 0.0)
        assertTrue(step.events.all { it.id.matches(Regex("[0-9a-f]{32}")) })
        assertEquals(step.events.size, step.events.map { it.id }.toSet().size)
        // Maps is in front, its first minute not over yet.
        assertEquals(Open("app", "com.example.maps", "Maps", at(10, 2, 30), at(10, 2, 30)), step.state.open)
    }

    @Test fun anAppWithoutALabelGoesByItsPackage() {
        val usage = listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.unknown"), Usage(at(10, 0, 20), SCREEN_NON_INTERACTIVE, "android"))
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 1))
        assertEquals("com.example.unknown", step.events.first().app)
    }

    @Test fun theScreenOffIsSleepAndTheLockScreenIsLocked() {
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 0, 30), SCREEN_NON_INTERACTIVE, "android"),
            Usage(at(10, 0, 30), ACTIVITY_PAUSED, "com.example.chat", "Main"),
            Usage(at(10, 0, 31), ACTIVITY_STOPPED, "com.example.chat", "Main"),
            Usage(at(10, 0, 31), KEYGUARD_SHOWN, "android"),
            Usage(at(10, 2), SCREEN_INTERACTIVE, "android"),
            Usage(at(10, 2, 5), KEYGUARD_HIDDEN, "android"),
            Usage(at(10, 2, 6), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 2, 20), SCREEN_NON_INTERACTIVE, "android"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 2, 40))
        assertEquals(
            listOf(
                listOf("app", "Chat", secs(at(10, 0)), secs(at(10, 0, 30))),
                listOf("sleep", null, secs(at(10, 0, 30)), secs(at(10, 0, 31))),
                listOf("sleep", null, secs(at(10, 0, 31)), secs(at(10, 1, 30))),
                listOf("sleep", null, secs(at(10, 1, 30)), secs(at(10, 2))),
                listOf("locked", null, secs(at(10, 2)), secs(at(10, 2, 5))),
                listOf("app", "Chat", secs(at(10, 2, 6)), secs(at(10, 2, 20))),
                listOf("sleep", null, secs(at(10, 2, 20)), secs(at(10, 2, 21))), // its first second, at once
            ),
            shape(step.events),
        )
        assertNull(step.events[1].title)
        assertEquals("sleep", step.state.open?.type)
    }

    @Test fun sleepBeatsTheLockScreen() {
        val usage = listOf(
            Usage(at(10, 0), KEYGUARD_SHOWN, "android"),
            Usage(at(10, 0, 10), SCREEN_NON_INTERACTIVE, "android"),
            Usage(at(10, 0, 40), SCREEN_INTERACTIVE, "android"),
            Usage(at(10, 0, 50), KEYGUARD_HIDDEN, "android"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 1))
        assertEquals(
            listOf(
                listOf("locked", null, secs(at(10, 0)), secs(at(10, 0, 10))),
                listOf("sleep", null, secs(at(10, 0, 10)), secs(at(10, 0, 11))),
                listOf("sleep", null, secs(at(10, 0, 11)), secs(at(10, 0, 40))),
                listOf("locked", null, secs(at(10, 0, 40)), secs(at(10, 0, 50))),
            ),
            shape(step.events),
        )
        assertNull(step.state.open) // unlocked, no app in front
    }

    @Test fun aStoppedActivityEndsOnlyTheAppStillInFront() {
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 0, 10), ACTIVITY_RESUMED, "com.example.maps", "Map"),
            Usage(at(10, 0, 11), ACTIVITY_STOPPED, "com.example.chat", "Main"),
            Usage(at(10, 0, 30), ACTIVITY_STOPPED, "com.example.maps", "Map"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 1))
        assertEquals(
            listOf(
                listOf("app", "Chat", secs(at(10, 0)), secs(at(10, 0, 10))),
                listOf("app", "Maps", secs(at(10, 0, 10)), secs(at(10, 0, 30))),
            ),
            shape(step.events),
        )
    }

    @Test fun aPageOpeningAnotherOfItsOwnClassIsStillTheApp() {
        // A product opened from a product, and back: the first one's stop comes after the second is in
        // front, and names the same class.
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat", "Detail"),
            Usage(at(10, 1), ACTIVITY_PAUSED, "com.example.chat", "Detail"),
            Usage(at(10, 1) + 30, ACTIVITY_RESUMED, "com.example.chat", "Detail"),
            Usage(at(10, 1) + 400, ACTIVITY_STOPPED, "com.example.chat", "Detail"),
            Usage(at(10, 41), ACTIVITY_PAUSED, "com.example.chat", "Detail"),
            Usage(at(10, 41) + 30, ACTIVITY_RESUMED, "com.example.chat", "Detail"),
            Usage(at(10, 41) + 400, ACTIVITY_STOPPED, "com.example.chat", "Detail"),
            Usage(at(10, 50), ACTIVITY_PAUSED, "com.example.chat", "Detail"),
            Usage(at(10, 50), SCREEN_NON_INTERACTIVE, "android"),
            Usage(at(10, 50) + 100, ACTIVITY_STOPPED, "com.example.chat", "Detail"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 52))
        val chat = step.events.filter { it.type == "app" }
        assertEquals(setOf("Chat"), chat.map { it.app }.toSet())
        assertEquals(secs(at(10, 50) - at(10, 0)), chat.sumOf { it.duration }, 1e-6)
    }

    @Test fun aLateStopOfAPageReachedAgainThroughAnotherIsNotTheNewOnes() {
        // Detail opens a sign-in page, which opens Detail anew; both stops come seconds later.
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat", "Detail"),
            Usage(at(10, 1), ACTIVITY_PAUSED, "com.example.chat", "Detail"),
            Usage(at(10, 1) + 30, ACTIVITY_RESUMED, "com.example.maps", "SignIn"),
            Usage(at(10, 1, 2), ACTIVITY_PAUSED, "com.example.maps", "SignIn"),
            Usage(at(10, 1, 2) + 30, ACTIVITY_RESUMED, "com.example.chat", "Detail"),
            Usage(at(10, 1, 5), ACTIVITY_STOPPED, "com.example.maps", "SignIn"),
            Usage(at(10, 1, 6), ACTIVITY_STOPPED, "com.example.chat", "Detail"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 30))
        assertEquals("com.example.chat", step.state.open?.pkg)
        assertEquals(at(10, 1, 2) + 30, step.state.open?.start)
    }

    @Test fun closingAWindowOverAnAppGoesBackToTheApp() {
        // Maps full screen, Chat floating over it for three minutes (or beside it): Maps is resumed all
        // along, so nothing says it is in front again.
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.maps", "Map"),
            Usage(at(10, 10), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 13), ACTIVITY_PAUSED, "com.example.chat", "Main"),
            Usage(at(10, 13, 1), ACTIVITY_STOPPED, "com.example.chat", "Main"),
            Usage(at(11, 3), ACTIVITY_PAUSED, "com.example.maps", "Map"),
            Usage(at(11, 3), SCREEN_NON_INTERACTIVE, "android"),
        )
        val apps = tracker.run(state(at(9, 59)), usage, at(9, 59), at(11, 5)).events.filter { it.type == "app" }
        assertEquals(secs(at(10, 13) - at(10, 10)), apps.filter { it.app == "Chat" }.sumOf { it.duration }, 1e-6)
        assertEquals(secs(at(11, 3) - at(10, 0) - 180_000), apps.filter { it.app == "Maps" }.sumOf { it.duration }, 1e-6)
    }

    @Test fun ofTwoWindowsOfAnAppTheOneOpenedLastIsTheOneClosed() {
        // The browser beside Chat, then a second window of it over both, closed after a minute.
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.browser", "Tab"),
            Usage(at(10, 10), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 20), ACTIVITY_RESUMED, "com.example.browser", "Tab"),
            Usage(at(10, 21), ACTIVITY_PAUSED, "com.example.browser", "Tab"),
            Usage(at(10, 21, 1), ACTIVITY_STOPPED, "com.example.browser", "Tab"),
            Usage(at(10, 40), SCREEN_NON_INTERACTIVE, "android"),
        )
        val apps = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 45)).events.filter { it.type == "app" }
        assertEquals(29 * 60.0, apps.filter { it.app == "Chat" }.sumOf { it.duration }, 1e-6)
    }

    @Test fun afterTheScreenWasOffOnlyWhatResumesIsInFront() {
        // The pause of Maps never reached the history. It ends with the screen off at the latest, and
        // isn't taken for the app in front each time another one pauses.
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.maps", "Map"),
            Usage(at(10, 1), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 2), ACTIVITY_PAUSED, "com.example.chat", "Main"),
            Usage(at(10, 2), SCREEN_NON_INTERACTIVE, "android"),
            Usage(at(10, 2, 1), ACTIVITY_STOPPED, "com.example.chat", "Main"),
            Usage(at(10, 5), SCREEN_INTERACTIVE, "android"),
            Usage(at(10, 5, 1), ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(10, 6), ACTIVITY_PAUSED, "com.example.chat", "Main"),
            Usage(at(10, 6, 2), ACTIVITY_RESUMED, "com.example.game", "Play"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 8))
        val after = step.events.filter { it.type == "app" && it.start >= secs(at(10, 5, 1)) }
        assertEquals(listOf("Chat", "Chat", "com.example.game"), after.map { it.app })
        assertEquals(listOf(Act("com.example.game", "Play")), step.state.resumed)
    }

    @Test fun anIntervalIsCutAtLocalMidnight() {
        val usage = listOf(
            Usage(at(23, 59, 30), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(0, 0, 45, day = 21), SCREEN_NON_INTERACTIVE, "android"),
        )
        val step = tracker.run(state(at(23, 59)), usage, at(23, 59), at(0, 1, day = 21))
        assertEquals(
            listOf(
                listOf("app", "Chat", secs(at(23, 59, 30)), secs(at(0, 0, day = 21))),
                listOf("app", "Chat", secs(at(0, 0, day = 21)), secs(at(0, 0, 45, day = 21))),
            ),
            shape(step.events.filter { it.type == "app" }),
        )
    }

    @Test fun theSameHistoryReadAgainGivesTheSameIds() {
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(10, 3, 10), ACTIVITY_RESUMED, "com.example.maps"),
            Usage(at(10, 4), SCREEN_NON_INTERACTIVE, "android"),
        )
        val first = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 6))
        val again = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 6))
        assertEquals(first, again)
        // Another phone with the same history makes other ids: the hub's ids are unique across devices.
        val other = Tracker("install-b", zone, { labels[it] ?: it }).run(state(at(9, 59)), usage, at(9, 59), at(10, 6))
        assertTrue(first.events.map { it.id }.intersect(other.events.map { it.id }.toSet()).isEmpty())
    }

    @Test fun aRunSplitInTwoSendsWhatOneRunSends() {
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(10, 3, 10), ACTIVITY_RESUMED, "com.example.maps"),
            Usage(at(10, 4), SCREEN_NON_INTERACTIVE, "android"),
            Usage(at(10, 9), SCREEN_INTERACTIVE, "android"),
            Usage(at(10, 9, 1), ACTIVITY_RESUMED, "com.example.chat"),
        )
        val whole = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 12))
        for (cut in listOf(at(10, 1, 15), at(10, 3, 10), at(10, 5, 59), at(10, 9, 1))) {
            val one = tracker.run(state(at(9, 59)), usage, at(9, 59), cut)
            val two = tracker.run(one.state, usage, cut, at(10, 12))
            assertEquals("cut at $cut", whole.events, one.events + two.events)
            assertEquals(whole.state, two.state)
        }
    }

    @Test fun theOpenIntervalCarriesOverAndItsTailWaitsForItsEnd() {
        val start = listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"))
        val one = tracker.run(state(at(9, 59)), start, at(9, 59), at(10, 2, 30))
        assertEquals(2, one.events.size) // 10:00-10:01, 10:01-10:02; 10:02-10:02:30 waits
        val two = tracker.run(one.state, emptyList(), at(10, 2, 30), at(10, 3, 30))
        assertEquals(listOf(listOf("app", "Chat", secs(at(10, 2)), secs(at(10, 3)))), shape(two.events))
        val end = listOf(Usage(at(10, 3, 40), SCREEN_NON_INTERACTIVE, "android"))
        val three = tracker.run(two.state, end, at(10, 3, 30), at(10, 4))
        assertEquals(listOf("app", "Chat", secs(at(10, 3)), secs(at(10, 3, 40))), shape(three.events).first())
    }

    @Test fun aShutdownIsAPointAndThePhoneSleepsUntilItStartsAgain() {
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(10, 0, 20), DEVICE_SHUTDOWN, "android"),
            Usage(at(10, 1, 50), DEVICE_STARTUP, "android"),
            Usage(at(10, 2, 10), KEYGUARD_SHOWN, "android"),
            Usage(at(10, 2, 30), KEYGUARD_HIDDEN, "android"),
        )
        val step = tracker.run(state(at(9, 59)).copy(began = at(12, 0)), usage, at(9, 59), at(10, 3))
        assertEquals(
            listOf(
                listOf("app", "Chat", secs(at(10, 0)), secs(at(10, 0, 20))),
                listOf("shutdown", null, secs(at(10, 0, 20)), secs(at(10, 0, 20))),
                listOf("sleep", null, secs(at(10, 0, 20)), secs(at(10, 0, 21))),
                listOf("sleep", null, secs(at(10, 0, 21)), secs(at(10, 1, 20))),
                listOf("sleep", null, secs(at(10, 1, 20)), secs(at(10, 1, 50))),
                // an earlier boot than this one, so the history reports it
                listOf("boot", null, secs(at(10, 1, 50)), secs(at(10, 1, 50))),
                // locked from when the history says so: a phone with no lock screen never does
                listOf("locked", null, secs(at(10, 2, 10)), secs(at(10, 2, 30))),
            ),
            shape(step.events).sortedWith(compareBy({ it[2] as Double }, { it[0] as String })),
        )
    }

    @Test fun aStartupWithNoShutdownEndsTheAppWhereThePhoneWasLastSeen() {
        val one = tracker.run(state(at(9, 59)), listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat")), at(9, 59), at(10, 1, 30))
        assertEquals(at(10, 1, 30), one.state.alive)
        // The power was lost; nothing until the phone starts again at noon, and this boot is a later one.
        val two = tracker.run(one.state.copy(began = at(13, 0)), listOf(Usage(at(12, 0), DEVICE_STARTUP, "android")), at(10, 1, 30), at(12, 0, 10))
        val kinds = shape(two.events)
        assertEquals(listOf("app", "Chat", secs(at(10, 1)), secs(at(10, 1, 30))), kinds.first())
        val sleep = two.events.filter { it.type == "sleep" }
        assertEquals(secs(at(10, 1, 30)), sleep.first().start, 0.0)
        assertEquals(listOf("boot", null, secs(at(12, 0)), secs(at(12, 0))), shape(two.events.filter { it.type == "boot" }).single())
        assertEquals(secs(at(12, 0)), sleep.last().end, 0.0)
        assertEquals(secs(at(12, 0) - at(10, 1, 30)), sleep.sumOf { it.duration }, 1e-6)
        assertNull(two.state.open) // on, and nothing yet says what shows
    }

    @Test fun aStartupOfThisBootIsLeftToTheBootEvent() {
        val step = tracker.run(state(at(9, 59)).copy(began = at(10, 0)), listOf(Usage(at(10, 0, 30), DEVICE_STARTUP, "android")), at(9, 59), at(10, 1))
        assertTrue(step.events.none { it.type == "boot" })
        val boot = tracker.bootEvent(at(10, 0), 57)
        assertEquals(boot.id, tracker.bootEvent(at(10, 0) + 400, 57).id) // the boot time moves a little between starts
        assertNotEquals(boot.id, tracker.bootEvent(at(10, 0), 58).id)
        assertEquals("boot", boot.type)
        assertEquals(boot.start, boot.end, 0.0)
    }

    @Test fun historyTooOldToReadEndsWhatWasOpenWhereThePhoneWasLastSeen() {
        val one = tracker.run(state(at(9, 59)), listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat")), at(9, 59), at(10, 0, 30))
        // Read again only days later, past what the phone keeps.
        val later = at(10, 0, day = 28)
        val two = tracker.run(one.state, listOf(Usage(later + 5_000, ACTIVITY_RESUMED, "com.example.maps")), later, later + 10_000)
        assertEquals(listOf(listOf("app", "Chat", secs(at(10, 0)), secs(at(10, 0, 30)))), shape(two.events))
        assertEquals("com.example.maps", two.state.open?.pkg)
    }

    @Test fun historyTooOldToReadLeavesTheClocksCorrectionStanding() {
        // The phone's clock is two hours ahead, and xrnmoni was stopped for over a week.
        val ahead = 2 * 3_600_000L
        val before = state(at(9, 59) + ahead).copy(offset = ahead, boot = "count 5", wall = at(9, 59) + ahead, elapsed = 60_000, anchored = "count 5")
        val later = at(10, 0, day = 28)
        val usage = listOf(Usage(later + ahead, ACTIVITY_RESUMED, "com.example.maps"), Usage(later + ahead + 30_000, SCREEN_NON_INTERACTIVE, "android"))
        val step = tracker.run(before, usage, later + ahead, later + ahead + 60_000)
        assertEquals(listOf("app", "Maps", secs(later), secs(later + 30_000)), shape(step.events).first())
        assertEquals(ahead, step.state.offset)
        assertEquals("count 5", step.state.anchored)
    }

    @Test fun eventsOutsideTheRunsWindowAreLeftForAnotherRun() {
        val usage = listOf(
            Usage(at(9, 58), ACTIVITY_RESUMED, "com.example.maps"),
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(10, 2), SCREEN_NON_INTERACTIVE, "android"),
        )
        val step = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 2))
        assertTrue(step.events.all { it.app == "Chat" })
        assertEquals("app", step.state.open?.type) // the screen-off at 10:02 is the next run's
    }

    /**
     * A phone whose clock can be set: [shift] is how far its clock is ahead of the time. Its usage
     * history moves with the clock, as Android's does (UsageStatsService moves the days it kept by
     * the change), so every record reads as its time plus the shift now. Each [round] is one of the
     * Recorder's: the clock check, then the history from the cursor to the clock.
     */
    private inner class Phone(private val history: List<Usage>, private val bootAt: Long) {
        var shift = 0L
        val sent = mutableListOf<Event>()

        fun round(s: TrackState, now: Long): TrackState {
            val wall = now + shift
            val clock = tracker.clock(s, wall, elapsed = now - bootAt, boot = "count 5")
            sent += clock.events
            val usage = history.map { it.copy(time = it.time + shift) }
            val step = tracker.run(clock.state, usage, clock.state.cursor, wall)
            sent += step.events
            return step.state
        }
    }

    /** The intervals sent, oldest first, after checking none overlaps another. */
    private fun intervals(events: List<Event>): List<Event> {
        val out = events.filter { it.end > it.start }.sortedBy { it.start }
        out.zipWithNext().forEach { (a, b) -> assertTrue("$a overlaps $b", a.end <= b.start + 1e-6) }
        return out
    }

    @Test fun aClockSetForwardTwoDaysAndBackSendsTheTimesAsTheyHappened() {
        val history = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(10, 5, 20), ACTIVITY_RESUMED, "com.android.settings"),
            Usage(at(10, 5, 21), ACTIVITY_STOPPED, "com.example.chat"),
            // the clock is set on two days at 10:05:40, for a game
            Usage(at(10, 6), ACTIVITY_RESUMED, "com.example.game"),
            Usage(at(10, 6, 1), ACTIVITY_STOPPED, "com.android.settings"),
            Usage(at(10, 19, 50), ACTIVITY_RESUMED, "com.android.settings"),
            Usage(at(10, 19, 51), ACTIVITY_STOPPED, "com.example.game"),
            // and back at 10:20
            Usage(at(10, 20, 10), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(at(10, 20, 11), ACTIVITY_STOPPED, "com.android.settings"),
            Usage(at(10, 21, 30), SCREEN_NON_INTERACTIVE, "android"),
        )
        val phone = Phone(history, bootAt = at(8, 0))
        var s = state(at(9, 59, 30))
        var now = at(10, 0, 30)
        while (now <= at(10, 23, 30)) {
            if (now > at(10, 5, 40) && now - 60_000 < at(10, 5, 40)) phone.shift = 2 * 86_400_000L
            if (now > at(10, 20) && now - 60_000 < at(10, 20)) phone.shift = 0
            s = phone.round(s, now)
            now += 60_000
        }
        val apps = phone.sent.filter { it.type == "app" }
        // Every second from 10:00 to the screen going off, once: none made up over the jump, none lost.
        assertEquals(secs(at(10, 21, 30) - at(10, 0)), apps.sumOf { it.duration }, 1e-6)
        assertEquals(secs(at(10, 19, 50) - at(10, 6)), apps.filter { it.title == "com.example.game" }.sumOf { it.duration }, 1e-6)
        val sent = intervals(phone.sent)
        assertTrue(sent.all { it.start >= secs(at(10, 0)) && it.end <= secs(at(10, 23, 30)) })
        val clocks = phone.sent.filter { it.type == "clock" }
        assertEquals(listOf("+2d", "-2d"), clocks.map { it.title })
        assertEquals(listOf(secs(at(10, 6, 30)), secs(at(10, 20, 30))), clocks.map { it.start })
        assertEquals(0L, s.offset)
    }

    @Test fun aClockSetBackAnHourKeepsReading() {
        val history = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            // the clock is set back an hour at 10:10:10
            Usage(at(10, 15), ACTIVITY_RESUMED, "com.example.maps"),
            Usage(at(10, 15, 1), ACTIVITY_STOPPED, "com.example.chat"),
            Usage(at(10, 20), SCREEN_NON_INTERACTIVE, "android"),
        )
        val phone = Phone(history, bootAt = at(8, 0))
        var s = state(at(9, 59, 30))
        var now = at(10, 0, 30)
        while (now <= at(10, 22, 30)) {
            if (now > at(10, 10, 10) && now - 60_000 < at(10, 10, 10)) phone.shift = -3_600_000L
            s = phone.round(s, now)
            now += 60_000
        }
        val apps = intervals(phone.sent).filter { it.type == "app" }
        assertEquals(secs(at(10, 20) - at(10, 0)), apps.sumOf { it.duration }, 1e-6)
        assertEquals(secs(at(10, 20) - at(10, 15)), apps.filter { it.app == "Maps" }.sumOf { it.duration }, 1e-6)
        assertEquals(secs(at(10, 20)), apps.last().end, 1e-6)
        assertEquals(listOf("-1h"), phone.sent.filter { it.type == "clock" }.map { it.title })
        assertEquals(-3_600_000L, s.offset)
    }

    @Test fun networkTimeSteppingTheClockAFewSecondsLosesAndRepeatsNothing() {
        // Network time puts the clock right by 40 s, back and then forward; Android moves the history
        // by anything over 2 s, so the state must move with it, without a clock mark or an offset.
        for (step in listOf(-40_000L, 40_000L)) {
            val history = listOf(
                Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
                Usage(at(10, 4, 50), ACTIVITY_RESUMED, "com.example.game"),
                Usage(at(10, 4, 51), ACTIVITY_STOPPED, "com.example.chat"),
                Usage(at(10, 9, 40), SCREEN_NON_INTERACTIVE, "android"),
            )
            val phone = Phone(history, bootAt = at(8, 0))
            var s = state(at(9, 59, 30))
            var now = at(10, 0, 30)
            while (now <= at(10, 11, 30)) {
                if (now > at(10, 5, 5) && now - 60_000 < at(10, 5, 5)) phone.shift = step
                s = phone.round(s, now)
                now += 60_000
            }
            val apps = phone.sent.filter { it.type == "app" }
            assertEquals("$step", secs(at(10, 9, 40) - at(10, 0)), apps.sumOf { it.duration }, 1e-6)
            assertEquals("$step", secs(at(10, 9, 40) - at(10, 4, 50)), apps.filter { it.title == "com.example.game" }.sumOf { it.duration }, 1e-6)
            assertEquals("$step", apps.size, apps.map { it.id }.toSet().size)
            assertTrue("$step", phone.sent.none { it.type == "clock" })
            assertEquals(0L, s.offset)
        }
    }

    @Test fun driftANewBootAndTheFirstRunAreNotAClockChange() {
        val first = tracker.clock(state(at(10, 0)), at(10, 0), elapsed = 7_200_000, boot = "count 5")
        assertTrue(first.events.isEmpty())
        // Network time moved the clock 20 s in a minute.
        val drift = tracker.clock(first.state, at(10, 1, 20), elapsed = 7_260_000, boot = "count 5")
        assertTrue(drift.events.isEmpty())
        assertEquals(0L, drift.state.offset)
        // A reboot: the time since boot starts again, and the clock can't be compared with it.
        val reboot = tracker.clock(drift.state, at(11, 0), elapsed = 30_000, boot = "count 6")
        assertTrue(reboot.events.isEmpty())
        assertEquals(drift.state.cursor, reboot.state.cursor)
    }

    @Test fun aCursorAheadOfTheClockAfterAnUnseenChangeReadsAgainFromNow() {
        val one = tracker.run(state(at(9, 59)), listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat")), at(9, 59), at(10, 1, 30))
        // Set back an hour in a boot xrnmoni didn't see, and the hub couldn't be asked.
        val clock = tracker.clock(one.state.copy(boot = "count 5", wall = at(10, 1, 30), elapsed = 1_000), at(9, 2), elapsed = 60_000, boot = "count 6")
        val step = tracker.rebase(clock.state, skew = null, wall = at(9, 2), boot = "count 6")
        assertEquals(listOf(listOf("app", "Chat", secs(at(10, 1)), secs(at(10, 1, 30)))), shape(step.events.filter { it.type == "app" }))
        assertEquals(listOf("-1h"), step.events.filter { it.type == "clock" }.map { it.title })
        assertEquals(at(9, 2), step.state.cursor)
        assertNull(step.state.open)
        // The clock went back at least that far: the offset says so, until the hub can say better.
        assertEquals(at(9, 2) - at(10, 1, 30), step.state.offset)
        assertEquals("count 6", step.state.anchored)
        val next = tracker.run(step.state, listOf(Usage(at(9, 2, 10), ACTIVITY_RESUMED, "com.example.maps")), at(9, 2), at(9, 3))
        assertEquals("com.example.maps", next.state.open?.pkg)
    }

    @Test fun theHubsClockCorrectsAnOffsetOnlyWhenFarOut() {
        val s = state(at(10, 0))
        assertEquals(2 * 86_400_000L, Tracker.anchor(s, 2 * 86_400_000L).offset)
        val set = s.copy(offset = 2 * 86_400_000L)
        assertEquals(set, Tracker.anchor(set, 2 * 86_400_000L + 30_000))
        assertEquals(0L, Tracker.anchor(set, 1_500).offset)
    }

    @Test fun networkTimePuttingRightAClockMinutesFastEndsWithNoOffset() {
        // The clock ran 2 minutes fast; network time sets it right, which the tracker can't tell from
        // a person setting it back 2 minutes. The hub's clock, at the next post, puts the offset right.
        val first = tracker.clock(state(at(10, 2)), at(10, 2), elapsed = 7_200_000, boot = "count 5")
        val corrected = tracker.clock(first.state, at(10, 1), elapsed = 7_260_000, boot = "count 5")
        assertEquals(-120_000L, corrected.state.offset)
        assertEquals(0L, Tracker.anchor(corrected.state, 700).offset)
    }

    @Test fun clockChangesAreLabelledByTheirTwoLargestUnits() {
        assertEquals("+2d 3h", Tracker.jumpLabel(2 * 86_400_000L + 3 * 3_600_000L + 4 * 60_000L))
        assertEquals("-45m", Tracker.jumpLabel(-45 * 60_000L))
        assertEquals("+1h 5m", Tracker.jumpLabel(65 * 60_000L))
        assertEquals("+2d", Tracker.jumpLabel(2 * 86_400_000L + 10_000))
    }

    @Test fun theFirstRoundAfterTheScreenGoesOffSendsTheSleep() {
        // Chat until the screen goes off at 10:00:20. It took a second round, the phone held awake for
        // more than a minute after every screen-off, for the hub to have a whole minute of the sleep.
        val off = at(10, 0, 20)
        val on = at(10, 30, 45)
        val usage = listOf(
            Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
            Usage(off, SCREEN_NON_INTERACTIVE, "android"),
            Usage(on, SCREEN_INTERACTIVE, "android"),
        )
        val before = tracker.run(state(at(9, 59)), usage, at(9, 59), off - 1_000)
        val first = tracker.run(before.state, usage, before.state.cursor, off + Tracker.SCREEN_OFF_ROUNDS_MS.first() - Recorder.LAG_MS)
        assertEquals(
            listOf(listOf("app", "Chat", secs(at(10, 0)), secs(off)), listOf("sleep", null, secs(off), secs(off + 1_000))),
            shape(first.events),
        )
        // Woken half an hour on, the rest of the sleep follows, whole and once.
        val rest = tracker.run(first.state, usage, first.state.cursor, at(10, 31)).events
        val sleep = (first.events + rest).filter { it.type == "sleep" }
        sleep.zipWithNext().forEach { (a, b) -> assertEquals(a.end, b.start, 0.0) }
        assertEquals(listOf(secs(off), secs(on)), listOf(sleep.first().start, sleep.last().end))
        assertEquals(secs(on - off), sleep.sumOf { it.duration }, 1e-6)
        // Read in one go instead, in the morning say, it is the same events.
        val whole = tracker.run(state(at(9, 59)), usage, at(9, 59), at(10, 31)).events
        assertEquals(whole.map { it.id }, (before.events + first.events + rest).map { it.id })
    }

    @Test fun thePhoneIsHeldAwakeForASecondRoundOnlyWhereTheSleepWasNotSent() {
        fun rounds(unsent: Boolean): List<Any> {
            val did = mutableListOf<Any>()
            runBlocking {
                Tracker.afterScreenOff(wait = { did += it }, round = { did += "round" }, again = { did += "again by $it"; unsent })
            }
            return did
        }
        assertEquals(listOf(5_000L, "round", "again by 67000"), rounds(unsent = false))
        assertEquals(listOf(5_000L, "round", "again by 67000", 67_000L, "round"), rounds(unsent = true))
    }

    @Test fun aSleepAnOlderXrnmoniBeganGoesOnWhereItStopped() {
        // Updated while the phone slept: 0.3.0 and older had sent whole minutes from the sleep's start,
        // or nothing of it yet.
        val off = at(10, 0, 20)
        for (minutes in 0..2) {
            val sent = off + minutes * 60_000L
            val open = Open("sleep", start = off, sent = sent)
            val step = tracker.run(state(sent + 5_000).copy(screenOn = false, open = open), listOf(Usage(at(10, 10), SCREEN_INTERACTIVE, "android")), sent + 5_000, at(10, 11))
            assertEquals("$minutes", secs(sent), step.events.first().start, 0.0)
            assertEquals("$minutes", secs(at(10, 10) - sent), step.events.sumOf { it.duration }, 1e-6)
            step.events.zipWithNext().forEach { (a, b) -> assertEquals("$minutes", a.end, b.start, 0.0) }
        }
    }
}
