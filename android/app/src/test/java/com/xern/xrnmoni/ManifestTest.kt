package com.xern.xrnmoni

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Test
import org.w3c.dom.Element

/** What the manifest and its resources promise, read as the build reads them. */
class ManifestTest {
    private val android = "http://schemas.android.com/apk/res/android"

    /** The module's own folder, whichever folder the tests run from. */
    private fun file(path: String): File = listOf(File(path), File("app", path)).firstOrNull { it.isFile }
        ?: error("$path not found from ${File("").absolutePath}")

    private fun xml(path: String): Element =
        DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(file(path)).documentElement

    private fun Element.children(tag: String): List<Element> {
        val nodes = getElementsByTagName(tag)
        return (0 until nodes.length).map { nodes.item(it) as Element }
    }

    private val application get() = xml("src/main/AndroidManifest.xml").children("application").single()

    /**
     * The setup screen was locked to portrait. Android 16 ignores that on a tablet or an unfolded
     * phone for an app targeting it, so the screen is laid out to work either way round instead.
     */
    @Test fun theSetupScreenTurnsWithThePhone() {
        val activity = application.children("activity").single()
        assertEquals("", activity.getAttributeNS(android, "screenOrientation"))
    }
}
