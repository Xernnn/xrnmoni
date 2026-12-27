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

    @Test fun aRefusalOfTheOldTokenArrivingAfterSaveDoesntRefuseTheNewOne() {
        val prefs = Prefs(Memory()) { 0 }
        // A post with the old token is on its way when the parent saves a new one.
        val inFlight = prefs.tokenGen
        prefs.tokenReplaced()
        prefs.refuse(inFlight) // its 401 arrives after the Save
        assertFalse(prefs.tokenRefused)
        prefs.refuse(prefs.tokenGen) // the new token refused: that one counts
        assertTrue(prefs.tokenRefused)
        prefs.tokenReplaced()
        assertFalse(prefs.tokenRefused)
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
