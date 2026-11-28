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

    @Test fun thePartsAreKeptBetweenRuns() {
        val parts = linkedMapOf("usage access" to "off", "battery" to "ok")
        assertEquals(parts, Health.decode(Health.encode(parts)))
        assertNull(Health.decode(null))
    }
}
