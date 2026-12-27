package com.xern.xrnmoni

import com.xern.xrnmoni.data.TrackFile
import com.xern.xrnmoni.domain.Act
import com.xern.xrnmoni.domain.Open
import com.xern.xrnmoni.domain.TrackState
import java.io.File
import java.nio.file.Files
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TrackFileTest {
    private val dir: File = Files.createTempDirectory("track").toFile()
    private val file = File(dir, "track.json")

    @After fun cleanUp() {
        dir.deleteRecursively()
    }

    @Test fun aStateComesBackAsItWasSaved() {
        val state = TrackState(
            cursor = 5_000, resumed = listOf(Act("com.example.game", "Play"), Act("com.example.chat")), paused = listOf(Act("com.example.maps", "Map")),
            slept = true, open = Open("app", "com.example.chat", "Chat", 1_000, 4_000), offset = -60, anchored = "count 5",
        )
        TrackFile(file).write(state)
        assertEquals(state, TrackFile(file).read())
    }

    @Test fun theStateAnEarlierVersionSavedKeepsItsAppInFront() {
        // As 0.2.4 wrote it, with one app in front.
        file.writeText(
            """{"cursor":1795122000000,"alive":1795122000000,"front":"com.example.chat","frontClass":"Main","open":{"type":"app",""" +
                """"pkg":"com.example.chat","label":"Chat","start":1795121000000,"sent":1795121960000},"boot":"count 5","wall":1795122002000,""" +
                """"elapsed":7200000,"offset":3600000,"anchored":"count 5"}""",
        )
        val state = TrackFile(file).read()!!
        assertEquals(Act("com.example.chat", "Main"), state.front)
        assertEquals("com.example.chat", state.open?.pkg)
        assertEquals(3_600_000L, state.offset)
        assertEquals("count 5", state.anchored)
        file.writeText("""{"cursor":1795122000000,"screenOn":false,"locked":true}""")
        assertNull(TrackFile(file).read()!!.front)
    }
}
