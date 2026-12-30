package com.xern.xrnmoni.data

import com.xern.xrnmoni.BuildConfig
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

/** Which phone app the hub offers, for the Version row. Installing it is left to the browser and the phone. */
class Updates(private val prefs: Prefs) {
    /**
     * Asks the hub, unless it was asked in the last [every] ms. The answer's version is kept, its link
     * isn't: null where there is no app, no answer or nothing to ask with.
     */
    suspend fun ask(every: Long = 0): Offer? = withContext(Dispatchers.IO) {
        val now = System.currentTimeMillis()
        val hub = hubAddress(prefs.hub, local = BuildConfig.DEBUG)
        val token = prefs.token
        if (hub == null || token == null || prefs.tokenRefused || now - prefs.offerAt in 0 until every) return@withContext null
        prefs.offerAt = now
        val offer = try {
            askOffer(hub, token)
        } catch (_: IOException) {
            return@withContext null
        }
        prefs.offered = offer?.version
        prefs.publish()
        offer
    }

    companion object {
        const val SCREEN_MS = 60_000L
        const val BACKGROUND_MS = 12 * 3_600_000L
    }
}

/** The phone app the hub's Get page offers: its [version], and a [link] to it that works for an hour. */
data class Offer(val version: String, val link: String)

/** Whether [version] comes after [than], number by number: 0.10.0 is newer than 0.9.1. */
fun newer(version: String, than: String): Boolean {
    val a = numbers(version) ?: return false
    val b = numbers(than) ?: return false
    for (i in 0 until maxOf(a.size, b.size)) {
        val d = a.getOrElse(i) { 0 }.compareTo(b.getOrElse(i) { 0 })
        if (d != 0) return d > 0
    }
    return false
}

private fun numbers(version: String): List<Int>? =
    version.split('.').map { it.toIntOrNull() ?: return null }

/** The newest Android app among the files of the hub's `/api/downloads`, or null where it has none. */
fun offer(json: String, hub: String): Offer? {
    val files = (runCatching { Json.parseToJsonElement(json) as? JsonObject }.getOrNull()?.get("files") as? JsonArray).orEmpty()
    return files.mapNotNull { file ->
        fun text(key: String) = ((file as? JsonObject)?.get(key) as? JsonPrimitive)?.contentOrNull.orEmpty()
        if (text("kind") != "Android") return@mapNotNull null
        // A hub from before it said the version has it in the file's name only.
        val version = text("version").ifEmpty { VERSION.find(text("name"))?.value.orEmpty() }
        // Only ever a file of the hub's own.
        if (numbers(version) == null || !LINK.matches(text("href"))) null else Offer(version, "$hub/${text("href")}")
    }.reduceOrNull { best, other -> if (newer(other.version, best.version)) other else best }
}

private val VERSION = Regex("""\d+(\.\d+)+""")
private val LINK = Regex("""downloads/[A-Za-z0-9._-]+\?k=[A-Za-z0-9._-]+""")

/** Asks the hub, with the device's [token], which app it offers. Throws where it didn't answer. */
@Throws(IOException::class)
fun askOffer(hub: String, token: String): Offer? {
    val c = URL("$hub/api/downloads").openConnection() as HttpURLConnection
    try {
        c.instanceFollowRedirects = false
        c.useCaches = false
        c.connectTimeout = 15_000
        c.readTimeout = 30_000
        c.setRequestProperty("Authorization", "Bearer $token")
        c.setRequestProperty("User-Agent", "xrnmoni-android")
        if (c.responseCode != 200) throw IOException("status ${c.responseCode}")
        return offer(c.inputStream.use { it.readBytes().decodeToString() }, hub)
    } finally {
        c.disconnect()
    }
}
