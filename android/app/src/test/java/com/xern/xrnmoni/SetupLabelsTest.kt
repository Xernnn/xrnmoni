package com.xern.xrnmoni

import com.xern.xrnmoni.data.Status
import com.xern.xrnmoni.ui.autostartLabel
import com.xern.xrnmoni.ui.checkLabel
import com.xern.xrnmoni.ui.postLabel
import com.xern.xrnmoni.ui.recordingLabel
import com.xern.xrnmoni.ui.time
import com.xern.xrnmoni.ui.updateLabel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SetupLabelsTest {
    private val t = 1_795_100_000_000L
    private val base = Status(
        hub = "https://hub.example.org/xrnmoni", hasToken = true, tokenRefused = false, lastPostAt = 0,
        lastPost = -1, queued = 0, lastReadAt = 0, usageAccess = true,
    )

    @Test fun lastPostSaysPlainlyWhatTheHubAnswered() {
        assertEquals("—", postLabel(base))
        assertEquals("Token refused", postLabel(base.copy(tokenRefused = true, lastPost = 401, lastPostAt = t)))
        assertEquals("Hub not reachable", postLabel(base.copy(lastPost = 0, lastPostAt = t, lastOkAt = t - 60_000)))
        assertEquals("Locked out", postLabel(base.copy(lastPost = 429, lastPostAt = t)))
        assertEquals("Error 502", postLabel(base.copy(lastPost = 502, lastPostAt = t)))
        // The time the hub last took a post.
        assertEquals(time(t), postLabel(base.copy(lastPost = 200, lastPostAt = t, lastOkAt = t)))
        assertEquals("No token", postLabel(base.copy(hasToken = false)))
    }

    /** The notification says the same, with "Recording" for no trouble. */
    @Test fun recordingIsOnOnlyWhileThePhoneIsRecorded() {
        assertNull(base.trouble)
        assertEquals("On", recordingLabel(base, running = true))
        assertEquals("Off", recordingLabel(base, running = false))
        // Installed just now: the service runs, but there is no hub to record for, nor access to anything.
        assertEquals("Not set up", recordingLabel(base.copy(hasToken = false, usageAccess = false), running = true))
        assertEquals("No usage access", recordingLabel(base.copy(usageAccess = false, tokenRefused = true), running = true))
        assertEquals("Token refused", recordingLabel(base.copy(tokenRefused = true), running = true))
        // Without a network it goes on, and what it records waits.
        assertEquals("On", recordingLabel(base.copy(lastPost = 0, lastPostAt = t), running = true))
    }

    @Test fun autostartIsThereOnEveryPhoneWhoseMakerHasAList() {
        assertEquals("On", autostartLabel(true, page = true))
        assertEquals("Off", autostartLabel(false, page = true))
        assertEquals("Open", autostartLabel(null, page = true)) // Oppo, Vivo, Huawei, OnePlus: only the parent can look
        assertNull(autostartLabel(null, page = false))
    }

    @Test fun theVersionRowOffersOnlyANewerApp() {
        assertNull(updateLabel(base, "0.9.1", failed = false)) // never asked, or the hub has none
        assertNull(updateLabel(base.copy(offered = "0.9.1"), "0.9.1", failed = false))
        assertNull(updateLabel(base.copy(offered = "0.9.0"), "0.9.1", failed = false))
        assertEquals("Update", updateLabel(base.copy(offered = "0.10.0"), "0.9.1", failed = false))
        assertEquals("Hub not reachable", updateLabel(base.copy(offered = "0.10.0"), "0.9.1", failed = true))
        assertNull(updateLabel(base.copy(offered = "0.10.0", tokenRefused = true), "0.9.1", failed = false)) // no link without a token
    }

    @Test fun besideSaveTheCheckSaysWhetherTheHubTookTheToken() {
        val saved = t
        assertEquals("Saved", checkLabel(base.copy(lastPost = 200, lastPostAt = saved - 1_000, lastOkAt = saved - 1_000), saved))
        assertEquals("Token accepted", checkLabel(base.copy(lastPost = 200, lastPostAt = saved + 800, lastOkAt = saved + 800), saved))
        assertEquals("Token refused", checkLabel(base.copy(tokenRefused = true, lastPost = 401, lastPostAt = saved + 800), saved))
        assertEquals("Hub not reachable", checkLabel(base.copy(lastPost = 0, lastPostAt = saved + 800), saved))
    }
}
