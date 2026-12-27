package com.xern.xrnmoni

import com.xern.xrnmoni.domain.Health
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HealthTest {
    private val ok = linkedMapOf("usage access" to "ok", "notifications" to "ok", "battery" to "ok", "autostart" to "ok")
    private val hour = 3_600_000L
    private val t = 1_795_100_000_000L

    @Test fun thePartsGoAtStartOnAChangeAndEverySixHours() {
        assertTrue(Health.due(ok, null, 0, t, fresh = false)) // never sent
        assertTrue(Health.due(ok, ok, t, t + 1_000, fresh = true)) // the app just started
        assertFalse(Health.due(ok, ok, t, t + hour, fresh = false))
        assertTrue(Health.due(ok + ("usage access" to "off"), ok, t, t + hour, fresh = false))
        assertTrue(Health.due(ok, ok, t, t + 6 * hour, fresh = false))
        assertTrue(Health.due(ok, ok, t, t - hour, fresh = false)) // the clock went back past the last
    }

    @Test fun eachPartIsAStatusPointWithItsState() {
        val parts = ok + ("usage access" to "off") + ("battery" to "restricted")
        val points = Health.points("install-a", parts, t)
        assertEquals(listOf("usage access", "notifications", "battery", "autostart"), points.map { it.app })
        assertEquals(listOf("off", "ok", "restricted", "ok"), points.map { it.title })
        assertTrue(points.all { it.type == "status" && it.start == t / 1000.0 && it.end == it.start && it.duration == 0.0 })
        assertEquals(4, points.map { it.id }.toSet().size)
        assertTrue(points.all { it.id.matches(Regex("[0-9a-f]{32}")) })
    }

    @Test fun theSetupScreenAndTheHubAskTheSameOfNotificationsAndBattery() {
        // A blocked Recording channel hides that xrnmoni records, with the permission still granted.
        assertTrue(Health.notificationsOk(appEnabled = true, channelImportance = 2))
        assertFalse(Health.notificationsOk(appEnabled = true, channelImportance = 0))
        assertFalse(Health.notificationsOk(appEnabled = false, channelImportance = 2))
        assertTrue(Health.notificationsOk(appEnabled = true, channelImportance = null)) // made on the first start
        // Exempt from optimisation but restricted in the background can still be stopped.
        assertTrue(Health.batteryOk(ignoringOptimizations = true, backgroundRestricted = false))
        assertFalse(Health.batteryOk(ignoringOptimizations = true, backgroundRestricted = true))
        assertFalse(Health.batteryOk(ignoringOptimizations = false, backgroundRestricted = false))
    }

    @Test fun thePartsAreKeptBetweenRuns() {
        val parts = linkedMapOf("usage access" to "off", "battery" to "ok")
        assertEquals(parts, Health.decode(Health.encode(parts)))
        assertNull(Health.decode(null))
    }

    @Test fun theWayToARestrictedSettingIsShownOnceUsageAccessWasTriedAndRefused() {
        assertFalse(Health.restricted(35, opened = false, allowed = false)) // nothing tried yet: Allow comes first
        assertTrue(Health.restricted(35, opened = true, allowed = false))
        assertTrue(Health.restricted(36, opened = true, allowed = false))
        assertFalse(Health.restricted(36, opened = true, allowed = true))
        assertFalse(Health.restricted(34, opened = true, allowed = false)) // Android 14 doesn't hold Usage access back
    }
}
