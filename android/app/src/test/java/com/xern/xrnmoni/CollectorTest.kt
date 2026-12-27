package com.xern.xrnmoni

import com.xern.xrnmoni.data.CollectMemo
import com.xern.xrnmoni.data.Collector
import com.xern.xrnmoni.data.HubAnswer
import com.xern.xrnmoni.data.Outbox
import com.xern.xrnmoni.data.Round
import com.xern.xrnmoni.data.TrackFile
import com.xern.xrnmoni.domain.Event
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
import android.content.Intent
import java.io.File
import java.nio.file.Files
import java.time.LocalDateTime
import java.time.ZoneId
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The reading half of a round against a phone whose clock can be set: its usage history moves with
 * the clock, as Android's does, and the hub's clock is the time. Every figure here is in the time as
 * it is; [Phone.shift] is how far the phone's clock is ahead of it.
 */
class CollectorTest {
    private val zone = ZoneId.of("Pacific/Auckland")
    private val dir: File = Files.createTempDirectory("collector").toFile()
    private val outbox = Outbox(File(dir, "outbox"))
    private val memo = Memo()
    private val collector = Collector(memo, outbox, TrackFile(File(dir, "track.json")), { it }, { zone })

    @After fun cleanUp() {
        dir.deleteRecursively()
    }

    private fun at(h: Int, m: Int, s: Int = 0): Long =
        LocalDateTime.of(2026, 11, 20, h, m, s).atZone(zone).toInstant().toEpochMilli()

    private fun secs(ms: Long) = ms / 1000.0

    private class Memo : CollectMemo {
        override val installId = "install-a"
        override var bootKey: String? = null
        override var usageAccess = false
        override var statusLast: String? = null
        override var statusAt = 0L
        override fun noteRead(at: Long) {}
    }

    private inner class Phone(var history: List<Usage>) {
        var shift = 0L
        var online = true
        var canAsk = true
        var boot = "count 5"
        var bootAt = at(8, 0)
        var asked = 0
        var allowed = true
        var dated = true // the hub's answers carry a Date
        var refused = false // the hub refuses the token
        var sway = 0L // how much the clock less the time since boot moves from one round to the next
        private var rounds = 0

        fun round(now: Long, wake: Boolean = false) = collector.collect(
            Round(
                now = now + shift,
                elapsed = now - bootAt + if (rounds++ % 2 == 0) sway else -sway,
                boot = boot,
                allowed = allowed,
                health = { mapOf("usage access" to if (allowed) "ok" else "off") },
                read = { b, e -> history.map { it.copy(time = it.time + shift) }.filter { it.time >= b && it.time < e } },
                ask = {
                    asked++
                    when {
                        refused -> HubAnswer.Refused.also { canAsk = false } // as Prefs.refuse
                        !online -> HubAnswer.None
                        else -> HubAnswer.Clock(if (dated) shift else null)
                    }
                },
                canAsk = canAsk,
                wake = wake,
            ),
        )

        /** The round a broadcast of the screen's starts. */
        fun on(now: Long, action: String) = round(now, wake = action in Collector.WAKE_ACTIONS)

        fun rounds(from: Long, to: Long) {
            var now = from
            while (now <= to) {
                round(now)
                now += 60_000
            }
        }

        fun reboot(at: Long, n: String) {
            boot = n
            bootAt = at
        }
    }

    private fun queued(): List<Event> = outbox.peek(100_000).map { it.event }

    /** The intervals queued, oldest first, after checking none overlaps another. */
    private fun intervals(events: List<Event>): List<Event> {
        val out = events.filter { it.end > it.start }.sortedBy { it.start }
        out.zipWithNext().forEach { (a, b) -> assertTrue("$a overlaps $b", a.end <= b.start + 1e-6) }
        return out
    }

    /** Chat, then a game until the phone is shut down; after a boot, Maps until the screen goes off. */
    private val day = listOf(
        Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
        Usage(at(10, 20), ACTIVITY_RESUMED, "com.example.game"),
        Usage(at(10, 20, 1), ACTIVITY_STOPPED, "com.example.chat"),
        Usage(at(10, 30, 30), DEVICE_SHUTDOWN, "android"),
        Usage(at(10, 35), DEVICE_STARTUP, "android"),
        Usage(at(10, 40, 30), KEYGUARD_HIDDEN, "android"),
        Usage(at(10, 41), ACTIVITY_RESUMED, "com.example.maps"),
        Usage(at(10, 55), SCREEN_NON_INTERACTIVE, "android"),
    )

    /** The day as it happened, whatever the clock was set to after the reboot. */
    private fun assertTheDay(events: List<Event>, until: Long) {
        val spans = intervals(events)
        val apps = spans.filter { it.type == "app" }
        assertEquals(secs(at(10, 30, 30) - at(10, 0) + at(10, 55) - at(10, 41)), apps.sumOf { it.duration }, 1e-6)
        assertEquals(secs(at(10, 30, 30) - at(10, 20)), apps.filter { it.title == "com.example.game" }.sumOf { it.duration }, 1e-6)
        assertEquals(secs(at(10, 41)), apps.filter { it.title == "com.example.maps" }.minOf { it.start }, 1e-6)
        assertTrue(spans.all { it.start >= secs(at(10, 0)) })
        assertTrue(events.all { it.end <= secs(until) })
        assertEquals(listOf(secs(at(8, 0)), secs(at(10, 35))), events.filter { it.type == "boot" }.map { it.start }.sorted())
    }

    private fun aDayWithAReboot(shiftAfterBoot: Long, online: (Long) -> Boolean = { true }): Phone {
        val phone = Phone(day)
        phone.rounds(at(10, 1), at(10, 30))
        phone.reboot(at(10, 35), "count 6")
        phone.shift = shiftAfterBoot // set before xrnmoni runs in this boot
        var now = at(10, 36)
        while (now <= at(11, 0)) {
            phone.online = online(now)
            phone.round(now)
            now += 60_000
        }
        return phone
    }

    @Test fun aClockSetForwardAfterABootBeforeXrnmoniRunsSendsTheDayAsItHappened() {
        aDayWithAReboot(20 * 3_600_000L)
        assertTheDay(queued(), at(11, 0))
        assertEquals(listOf("+20h"), queued().filter { it.type == "clock" }.map { it.title })
    }

    @Test fun aClockSetBackAfterABootBeforeXrnmoniRunsSendsTheDayAsItHappened() {
        aDayWithAReboot(-3 * 3_600_000L)
        assertTheDay(queued(), at(11, 0))
        assertEquals(listOf("-3h"), queued().filter { it.type == "clock" }.map { it.title })
    }

    @Test fun aRebootWithTheClockLeftAloneIsJustAReboot() {
        aDayWithAReboot(0)
        assertTheDay(queued(), at(11, 0))
        assertTrue(queued().none { it.type == "clock" })
    }

    /** Minutes in each app, and "locked", in what was queued. */
    private fun minutes(): Map<String, Double> = intervals(queued()).filter { it.type != "sleep" }
        .groupBy { it.title ?: it.type }.mapValues { (_, e) -> Math.round(e.sumOf { it.duration } / 6) / 10.0 }

    @Test fun thePowerLostInAnAppIsTimeOffNotTimeInTheApp() {
        // A game from 10:00; the power goes at 10:30:30, the history last saved at 10:20. On again at
        // 18:00, the PIN at 18:05: the lock screen's record waited for it, with its own time, and the
        // startup is written only then, after it.
        val game = listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.game", "Play"))
        val phone = Phone(game)
        phone.sway = 300
        phone.rounds(at(10, 1), at(10, 30))
        phone.history = game + listOf(
            Usage(at(10, 20), DEVICE_SHUTDOWN, "android"),
            Usage(at(18, 0, 20), KEYGUARD_SHOWN, "android"),
            Usage(at(18, 5), DEVICE_STARTUP, "android"),
            Usage(at(18, 5) + 400, KEYGUARD_HIDDEN, "android"),
            Usage(at(18, 5) + 600, ACTIVITY_RESUMED, "com.example.maps", "Map"),
            Usage(at(18, 15), ACTIVITY_PAUSED, "com.example.maps", "Map"),
            Usage(at(18, 15), SCREEN_NON_INTERACTIVE, "android"),
        )
        phone.reboot(at(18, 0), "count 6")
        phone.rounds(at(18, 5, 20), at(18, 20, 20))
        // Up to the last round before the power went; the rest of that minute nobody saw.
        assertEquals(mapOf("com.example.game" to 30.0, "locked" to 4.7, "com.example.maps" to 10.0), minutes())
        val sleep = intervals(queued()).filter { it.type == "sleep" }
        assertEquals(secs(at(18, 0) - phoneLastSeen()), sleep.filter { it.end <= secs(at(18, 0)) + 1 }.sumOf { it.duration }, 1.0)
        assertEquals(1, queued().count { it.type == "boot" && it.start > secs(at(17, 0)) })
    }

    private fun phoneLastSeen() = at(10, 30) - Collector.LAG_MS

    @Test fun aPhoneWithNoLockScreenIsNotLockedAfterARestart() {
        // Android writes the lock screen's records only when it changes, and here it never shows.
        val phone = Phone(
            listOf(
                Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.game", "Play"),
                Usage(at(10, 30), DEVICE_SHUTDOWN, "android"),
                Usage(at(10, 31, 15), DEVICE_STARTUP, "android"),
                Usage(at(10, 32), ACTIVITY_RESUMED, "com.example.game", "Play"),
                Usage(at(11, 0), ACTIVITY_PAUSED, "com.example.game", "Play"),
                Usage(at(11, 0), SCREEN_NON_INTERACTIVE, "android"),
                Usage(at(11, 0, 1), ACTIVITY_STOPPED, "com.example.game", "Play"),
                Usage(at(11, 10), SCREEN_INTERACTIVE, "android"),
                Usage(at(11, 10, 1), ACTIVITY_RESUMED, "com.example.game", "Play"),
                Usage(at(11, 20), SCREEN_NON_INTERACTIVE, "android"),
            ),
        )
        phone.rounds(at(10, 1), at(10, 29))
        phone.reboot(at(10, 31), "count 6")
        phone.rounds(at(10, 32), at(11, 25))
        assertEquals(mapOf("com.example.game" to 68.0), minutes())
    }

    @Test fun anUnlockWrittenJustBeforeTheStartupIsStillAnUnlock() {
        // Both are written at the first unlock, by two parts of Android, in either order.
        val phone = Phone(
            listOf(
                Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.game", "Play"),
                Usage(at(10, 30), DEVICE_SHUTDOWN, "android"),
                Usage(at(10, 31, 20), KEYGUARD_SHOWN, "android"),
                Usage(at(10, 33), KEYGUARD_HIDDEN, "android"),
                Usage(at(10, 33) + 100, ACTIVITY_RESUMED, "com.example.game", "Play"),
                Usage(at(10, 33) + 300, DEVICE_STARTUP, "android"),
                Usage(at(11, 3), SCREEN_NON_INTERACTIVE, "android"),
            ),
        )
        phone.rounds(at(10, 1), at(10, 29))
        phone.reboot(at(10, 31), "count 6")
        phone.sway = 300
        phone.rounds(at(10, 33, 1), at(11, 10, 1)) // a round reads each in turn
        phone.rounds(at(11, 11), at(11, 12))
        assertEquals(mapOf("com.example.game" to 60.0, "locked" to 1.7), minutes())
    }

    @Test fun android9WhichRecordsNoShutdownOrStartupIsOffInBetweenToo() {
        val phone = Phone(
            listOf(
                Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.game", "Play"),
                Usage(at(18, 0, 20), KEYGUARD_SHOWN, "android"),
                Usage(at(18, 1, 20), KEYGUARD_HIDDEN, "android"),
                Usage(at(18, 1, 21), ACTIVITY_RESUMED, "com.example.maps", "Map"),
                Usage(at(18, 11, 21), SCREEN_NON_INTERACTIVE, "android"),
            ),
        )
        phone.rounds(at(10, 1), at(10, 30))
        phone.reboot(at(18, 0), "count 6")
        phone.rounds(at(18, 2), at(18, 15))
        assertEquals(mapOf("com.example.game" to 30.0, "locked" to 1.0, "com.example.maps" to 10.0), minutes())
    }

    @Test fun bootsXrnmoniDidNotRunInAreReadFromTheHistoryAfterwards() {
        // The power goes at 10:30:30 in a game. Then xrnmoni isn't started (Autostart off): in that boot
        // the child is in Maps for 20 minutes and shuts the phone down. It runs again in the next.
        val game = listOf(Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.game", "Play"))
        val phone = Phone(game)
        phone.rounds(at(10, 1), at(10, 30))
        phone.history = game + listOf(
            Usage(at(10, 20), DEVICE_SHUTDOWN, "android"),
            Usage(at(14, 0, 20), KEYGUARD_SHOWN, "android"),
            Usage(at(14, 5), DEVICE_STARTUP, "android"),
            Usage(at(14, 5) + 400, KEYGUARD_HIDDEN, "android"),
            Usage(at(14, 5) + 600, ACTIVITY_RESUMED, "com.example.maps", "Map"),
            Usage(at(14, 25), DEVICE_SHUTDOWN, "android"),
            Usage(at(18, 0, 20), KEYGUARD_SHOWN, "android"),
            Usage(at(18, 5), DEVICE_STARTUP, "android"),
            Usage(at(18, 5) + 400, KEYGUARD_HIDDEN, "android"),
            Usage(at(18, 5) + 600, ACTIVITY_RESUMED, "com.example.chat", "Main"),
            Usage(at(18, 15), SCREEN_NON_INTERACTIVE, "android"),
        )
        phone.reboot(at(18, 0), "count 7")
        phone.rounds(at(18, 6), at(18, 20))
        assertEquals(
            mapOf("com.example.game" to 30.0, "locked" to 9.3, "com.example.maps" to 20.0, "com.example.chat" to 10.0),
            minutes(),
        )
        assertEquals(listOf(at(8, 0), at(14, 5), at(18, 0)).map(::secs), queued().filter { it.type == "boot" }.map { it.start }.sorted())
    }

    @Test fun offlineAfterABootTheHistoryWaitsForTheHubsClock() {
        val phone = Phone(day)
        phone.rounds(at(10, 1), at(10, 30))
        val before = queued().size
        phone.reboot(at(10, 35), "count 6")
        phone.shift = 20 * 3_600_000L
        phone.online = false
        phone.rounds(at(10, 36), at(10, 50))
        // Nothing of the new boot yet: no boot, no status, no history, nothing in the clock as it was set.
        assertEquals(before, queued().size)
        phone.online = true
        phone.rounds(at(10, 51), at(11, 0))
        assertTheDay(queued(), at(11, 0))
    }

    @Test fun aPhoneWhoseClockIsHoursOutFromTheStartSendsTheTimeAsItIs() {
        val phone = Phone(day.take(3))
        phone.shift = 5 * 3_600_000L
        phone.rounds(at(10, 1), at(10, 25))
        val apps = intervals(queued()).filter { it.type == "app" }
        assertEquals(secs(at(10, 0)), apps.first().start, 1e-6)
        assertTrue(queued().all { it.end <= secs(at(10, 25)) })
        assertTrue(queued().none { it.type == "clock" }) // nothing moved: the clock was out all along
        assertEquals(1, phone.asked) // once a boot
    }

    @Test fun aClockSetAMonthAheadDropsNothingThatWaitsToBeSent() {
        // Offline (nothing is sent here), the child sets the clock 31 days ahead for one round: the
        // outbox's 30-day cap must count in the time as it is, not in the clock as set.
        val phone = Phone(day.take(3))
        phone.rounds(at(10, 1), at(10, 25))
        val waiting = queued().filter { it.type == "app" }.size
        phone.shift = 31 * 86_400_000L
        phone.round(at(10, 26))
        assertEquals(waiting + 1, queued().filter { it.type == "app" }.size)
        assertEquals(listOf("+31d"), queued().filter { it.type == "clock" }.map { it.title })
    }

    @Test fun aHubGoneForHalfADayNoLongerHoldsTheHistoryBack() {
        val phone = Phone(day.take(3))
        phone.bootAt = at(10, 0) - 13 * 3_600_000L
        phone.online = false
        phone.rounds(at(10, 1), at(10, 25))
        assertEquals(secs(at(10, 24) - at(10, 0)), intervals(queued()).filter { it.type == "app" }.sumOf { it.duration }, 1e-6)
    }

    @Test fun aHubThatAnswersWithoutADateLetsTheHistoryBeReadAtOnce() {
        // The hub is there, its clock unknown: waiting half a day for a Date that never comes
        // would only hold the history back, as on the long wait without the hub.
        val phone = Phone(day.take(3))
        phone.dated = false
        phone.rounds(at(10, 1), at(10, 25))
        assertEquals(secs(at(10, 24) - at(10, 0)), intervals(queued()).filter { it.type == "app" }.sumOf { it.duration }, 1e-6)
        assertEquals(1, phone.asked)
    }

    @Test fun aRefusedTokenReadsNothingEvenAfterHalfADayWithoutTheHub() {
        val phone = Phone(day.take(3))
        phone.bootAt = at(10, 0) - 13 * 3_600_000L
        phone.refused = true
        phone.rounds(at(10, 1), at(10, 25))
        assertTrue(queued().isEmpty())
        assertEquals(1, phone.asked)
    }

    @Test fun withNoTokenNothingIsReadThatCouldBeInTheWrongTime() {
        val phone = Phone(day.take(3))
        phone.bootAt = at(10, 0) - 13 * 3_600_000L
        phone.canAsk = false
        phone.rounds(at(10, 1), at(10, 25))
        assertTrue(queued().isEmpty())
        assertEquals(0, phone.asked)
    }

    @Test fun theScreenOnRoundSendsAWakeAtTheTimeAsItIs() {
        val phone = Phone(day.take(3))
        phone.rounds(at(10, 1), at(10, 5))
        phone.shift = 2 * 3_600_000L // set within the boot: the offset takes it off
        phone.rounds(at(10, 6), at(10, 9))
        phone.round(at(10, 9, 30), wake = true)
        phone.allowed = false // nothing is read, but the screen coming on still goes
        phone.round(at(10, 12, 15), wake = true)
        phone.round(at(10, 13))
        val wakes = queued().filter { it.type == "wake" }
        assertEquals(listOf(secs(at(10, 9, 30)), secs(at(10, 12, 15))), wakes.map { it.start })
        assertTrue(wakes.all { it.end == it.start && it.duration == 0.0 && it.app == null })
        assertEquals(2, wakes.map { it.id }.toSet().size)
    }

    /** The hub's pick of the phone's newest word: the event ending last, a point after a stretch ending with it. */
    private fun newest(events: List<Event>) = events.maxWith(compareBy<Event>({ it.end }, { it.end <= it.start }))

    /** Chat until the screen goes off at 10:05; on again at 10:20, the lock screen until 10:22:10, then the game. */
    private val unlocked = listOf(
        Usage(at(10, 0), ACTIVITY_RESUMED, "com.example.chat"),
        Usage(at(10, 5), SCREEN_NON_INTERACTIVE, "android"),
        Usage(at(10, 5), KEYGUARD_SHOWN, "android"),
        Usage(at(10, 5, 1), ACTIVITY_STOPPED, "com.example.chat"),
        Usage(at(10, 20), SCREEN_INTERACTIVE, "android"),
        Usage(at(10, 22, 10), KEYGUARD_HIDDEN, "android"),
        Usage(at(10, 22, 11), ACTIVITY_RESUMED, "com.example.game"),
    )

    /** What reached the outbox when the recording is stopped half a minute after the unlock. */
    private fun unlockedThenStopped(unlockRound: Long): List<Event> {
        val phone = Phone(unlocked)
        phone.rounds(at(10, 1), at(10, 6))
        phone.on(at(10, 20) + 100, Intent.ACTION_SCREEN_ON)
        phone.rounds(at(10, 21), at(10, 22)) // the lock screen's whole minutes go
        phone.on(unlockRound, Intent.ACTION_USER_PRESENT)
        phone.round(at(10, 22, 40)) // reads the unlock: the lock screen's stretch ends there
        return queued()
    }

    @Test fun theUnlockRoundSendsAWakeAfterTheLockScreenItEnds() {
        val events = unlockedThenStopped(at(10, 22, 10) + 300)
        val last = newest(events)
        assertEquals("wake", last.type)
        assertTrue(last.end >= secs(at(10, 22, 10)))
        // One for the screen coming on, one for the unlock.
        assertEquals(2, events.count { it.type == "wake" })
    }

    @Test fun anUnlockBroadcastBeforeTheHistoryMarksItStillEndsInAWake() {
        // The broadcast's round can run before the history has the lock screen gone: the stretch
        // read later ends after that round's wake, so a wake at its end follows it.
        val events = unlockedThenStopped(at(10, 22, 10) - 300)
        val last = newest(events)
        assertEquals("wake", last.type)
        assertTrue(last.end >= secs(at(10, 22, 10)))
        assertEquals(3, events.count { it.type == "wake" })
    }

    @Test fun aGlanceAtTheLockScreenEndsInTheSleepWithOneWake() {
        val glance = unlocked.take(5) + Usage(at(10, 20, 8), SCREEN_NON_INTERACTIVE, "android")
        val phone = Phone(glance)
        phone.rounds(at(10, 1), at(10, 6))
        phone.on(at(10, 20) + 100, Intent.ACTION_SCREEN_ON)
        phone.round(at(10, 20, 13)) // the rounds 5 s and 67 s after the screen goes off
        phone.round(at(10, 21, 15))
        val events = queued()
        assertEquals("sleep", newest(events).type)
        assertEquals(1, events.count { it.type == "wake" })
    }
}
