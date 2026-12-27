package com.xern.xrnmoni

import android.content.SharedPreferences
import com.xern.xrnmoni.data.Post
import com.xern.xrnmoni.data.Prefs
import com.xern.xrnmoni.ui.checkLabel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PrefsTest {
    /** SharedPreferences in memory, enough for Prefs. */
    private class Memory : SharedPreferences {
        val map = HashMap<String, Any?>()

        override fun getAll(): Map<String, *> = map
        override fun getString(key: String, defValue: String?) = map[key] as String? ?: defValue
        @Suppress("UNCHECKED_CAST")
        override fun getStringSet(key: String, defValues: Set<String>?) = map[key] as Set<String>? ?: defValues
        override fun getInt(key: String, defValue: Int) = map[key] as Int? ?: defValue
        override fun getLong(key: String, defValue: Long) = map[key] as Long? ?: defValue
        override fun getFloat(key: String, defValue: Float) = map[key] as Float? ?: defValue
        override fun getBoolean(key: String, defValue: Boolean) = map[key] as Boolean? ?: defValue
        override fun contains(key: String) = key in map
        override fun registerOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener) {}
        override fun unregisterOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener) {}

        override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
            val changes = HashMap<String, Any?>()
            override fun putString(key: String, value: String?) = apply { changes[key] = value }
            override fun putStringSet(key: String, values: Set<String>?) = apply { changes[key] = values }
            override fun putInt(key: String, value: Int) = apply { changes[key] = value }
            override fun putLong(key: String, value: Long) = apply { changes[key] = value }
            override fun putFloat(key: String, value: Float) = apply { changes[key] = value }
            override fun putBoolean(key: String, value: Boolean) = apply { changes[key] = value }
            override fun remove(key: String) = apply { changes[key] = null }
            override fun clear() = apply { map.clear() }
            override fun commit(): Boolean {
                apply()
                return true
            }
            override fun apply() {
                for ((k, v) in changes) if (v == null) map.remove(k) else map[k] = v
            }
        }
    }

    private val hub = "https://hub.example.org/xrnmoni"
    private val t = 1_795_100_000_000L
    private val hour = 3_600_000L

    @Test fun aRefusalOfTheOldTokenArrivingAfterSaveDoesntRefuseTheNewOne() {
        val prefs = Prefs(Memory()) { 0 }
        // A post with the old token is on its way when the parent saves a new one.
        val inFlight = prefs.tokenGen
        prefs.save(hub, null)
        prefs.refuse(inFlight, t) // its 401 arrives after the Save
        assertFalse(prefs.tokenRefused)
        prefs.refuse(prefs.tokenGen, t) // the new token refused: that one counts
        assertTrue(prefs.tokenRefused)
    }

    @Test fun saveTriesARefusedTokenAgainThoughItIsTheSameOne() {
        // Refused by a hub at the wrong address: the address is put right, the token stays as it is.
        val prefs = Prefs(Memory()) { 0 }
        prefs.refuse(prefs.tokenGen, t)
        assertTrue(prefs.tokenHeld(t + 1_000))
        prefs.save(hub, null)
        assertFalse(prefs.tokenRefused)
        assertFalse(prefs.tokenHeld(t + 1_000))
    }

    @Test fun sendNowTriesARefusedTokenAgainAndTheHubTakingItEndsTheRefusal() {
        val prefs = Prefs(Memory()) { 0 }
        prefs.refuse(prefs.tokenGen, t)
        val inFlight = prefs.tokenGen
        prefs.tryToken()
        prefs.refuse(inFlight, t + 500) // the minute's own post, sent before the tap
        assertFalse(prefs.tokenHeld(t + 1_000))
        assertTrue(prefs.tokenRefused) // until the hub says otherwise
        prefs.posted(t + 1_000, Post.Keep(200))
        assertTrue(prefs.tokenRefused)
        prefs.posted(t + 2_000, Post.Ok(200))
        assertFalse(prefs.tokenRefused)
    }

    @Test fun aRefusedTokenIsTriedAgainByItselfAfterSixHours() {
        val memory = Memory()
        val prefs = Prefs(memory) { 0 }
        prefs.refuse(prefs.tokenGen, t)
        assertTrue(prefs.tokenHeld(t + 6 * hour - 1))
        assertFalse(prefs.tokenHeld(t + 6 * hour))
        prefs.refuse(prefs.tokenGen, t + 6 * hour) // still refused: six hours more
        assertTrue(prefs.tokenHeld(t + 7 * hour))
        assertFalse(prefs.tokenHeld(t)) // the clock set back since: not held for as long as it was
        memory.map.remove("refusedAt") // refused under an earlier version, which didn't say when
        assertFalse(prefs.tokenHeld(t + 7 * hour))
    }

    @Test fun theSignInPageOfAWifiIsNotTheHubTakingTheToken() {
        val prefs = Prefs(Memory()) { 0 }
        prefs.posted(2_000, Post.Keep(200)) // a 200, but without the hub's own answer in it
        prefs.publish()
        assertEquals("Hub not reachable", checkLabel(prefs.status.value, savedAt = 1_000))
        assertEquals(0, prefs.status.value.lastOkAt)
        prefs.posted(3_000, Post.Ok(200))
        prefs.publish()
        assertEquals("Token accepted", checkLabel(prefs.status.value, savedAt = 1_000))
        assertEquals(3_000, prefs.status.value.lastOkAt)
    }
}
