package com.xern.xrnmoni

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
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

    /**
     * allowBackup="false" kept the install id, the sealed token and the outbox on the phone only
     * until Android 12: there it no longer stops a transfer to a new phone, which then posts under
     * the old phone's install id (two phones making the same event ids) with a token its Keystore
     * can't open, and sends the old phone's queued events again. The extraction rules keep
     * everything out of both a cloud backup and a transfer.
     */
    @Test fun nothingLeavesThePhoneInABackupOrATransfer() {
        assertEquals("false", application.getAttributeNS(android, "allowBackup")) // Android 9 to 11
        assertEquals("@xml/data_extraction_rules", application.getAttributeNS(android, "dataExtractionRules"))
        assertEquals("@xml/backup_rules", application.getAttributeNS(android, "fullBackupContent"))
        val rules = xml("src/main/res/xml/data_extraction_rules.xml")
        val sections = listOf("cloud-backup", "device-transfer").map { it to rules.children(it).single() } +
            ("full-backup-content" to xml("src/main/res/xml/backup_rules.xml"))
        for ((section, part) in sections) {
            assertEquals(section, 0, part.children("include").size)
            val excluded = part.children("exclude").filter { it.getAttribute("path") == "." }.map { it.getAttribute("domain") }
            for (domain in listOf("root", "file", "database", "sharedpref", "external")) {
                assertTrue("$section keeps $domain", domain in excluded)
            }
        }
    }
}
