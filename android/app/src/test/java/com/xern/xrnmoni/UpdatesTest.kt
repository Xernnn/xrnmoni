package com.xern.xrnmoni

import com.sun.net.httpserver.HttpServer
import com.xern.xrnmoni.data.Offer
import com.xern.xrnmoni.data.askOffer
import com.xern.xrnmoni.data.newer
import com.xern.xrnmoni.data.offer
import java.io.IOException
import java.net.InetSocketAddress
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdatesTest {
    private val hub = "https://hub.example.org/xrnmoni"

    private fun file(name: String, kind: String = "Android", version: String? = null, href: String = "downloads/$name?k=1795100000.ab-_12") =
        """{"name":"$name","kind":"$kind","size":3,"sha256":"00","modified":1,${version?.let { "\"version\":\"$it\"," }.orEmpty()}"href":"$href"}"""

    private fun files(vararg files: String) = """{"files":[${files.joinToString()}]}"""

    @Test fun versionsAreComparedByNumber() {
        assertTrue(newer("0.10.0", "0.9.1"))
        assertFalse(newer("0.9.1", "0.10.0"))
        assertTrue(newer("0.3", "0.2.4"))
        assertTrue(newer("1.0.1", "1.0"))
        assertFalse(newer("0.3.0", "0.3.0"))
        assertFalse(newer("0.3", "0.3.0"))
        assertFalse(newer("", "0.2.4"))
        assertFalse(newer("0.3.0-beta", "0.2.4")) // no number of a release
    }

    @Test fun theNewestPhoneAppTheHubHoldsIsOffered() {
        val json = files(
            file("xrnmoni-windows-0.9.0.zip", kind = "Windows", version = "0.9.0"),
            file("xrnmoni-android-0.9.0.apk", version = "0.9.0"),
            file("xrnmoni-android-0.10.0.apk", version = "0.10.0"),
            file("xrnmoni-android-0.2.4.apk", version = "0.2.4"),
        )
        assertEquals(Offer("0.10.0", "$hub/downloads/xrnmoni-android-0.10.0.apk?k=1795100000.ab-_12"), offer(json, hub))
        // A hub that doesn't say the version yet: the file's name does.
        assertEquals("0.3.0", offer(files(file("xrnmoni-android-0.3.0.apk")), hub)?.version)
    }

    @Test fun nothingIsOfferedWhereThereIsNoAppOrTheLinkIsNotTheHubs() {
        for (json in listOf(
            "", "<html>Sign in to the Wi-Fi</html>", "[]", "{}", files(), files("7"), files(file("xrnmoni-android.apk")),
            files(file("xrnmoni-linux-0.9.0.tar.gz", kind = "Linux", version = "0.9.0")),
            files(file("a-0.3.0.apk", href = "https://evil.example/a-0.3.0.apk?k=1")), files(file("a-0.3.0.apk", href = "downloads/../login?k=1")),
        )) assertNull(json, offer(json, hub))
    }

    @Test fun theHubIsAskedWithTheDevicesToken() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        var status = 200
        val asked = mutableListOf<String?>()
        server.createContext("/") {
            asked += "${it.requestMethod} ${it.requestURI.path} ${it.requestHeaders.getFirst("Authorization")}"
            val body = files(file("xrnmoni-android-0.3.0.apk", version = "0.3.0")).toByteArray()
            it.sendResponseHeaders(status, body.size.toLong())
            it.responseBody.use { out -> out.write(body) }
        }
        server.start()
        try {
            val here = "http://127.0.0.1:${server.address.port}/xrnmoni"
            assertEquals("0.3.0", askOffer(here, "a-token")?.version)
            assertEquals(listOf("GET /xrnmoni/api/downloads Bearer a-token"), asked)
            status = 503
            assertThrows(IOException::class.java) { askOffer(here, "a-token") }
        } finally {
            server.stop(0)
        }
    }
}
