package com.xern.xrnmoni.data

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import androidx.core.content.edit
import com.xern.xrnmoni.BuildConfig
import java.security.KeyStore
import java.util.Base64
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * What the setup screen shows. Times in ms, 0 for never; [lastPost] is an HTTP status, 0 unreachable,
 * -1 none yet; [lastOkAt] is when the hub last took a post.
 */
data class Status(
    val hub: String,
    val hasToken: Boolean,
    val tokenRefused: Boolean,
    val lastPostAt: Long,
    val lastPost: Int,
    val queued: Int,
    val lastReadAt: Long,
    val usageAccess: Boolean,
    val lastOkAt: Long = 0,
)

/**
 * The hub's address, the device token (sealed with a key in the Android Keystore, never stored as
 * it is) and the figures for the setup screen, in this app's preferences.
 */
class Prefs internal constructor(private val prefs: SharedPreferences, private val queued: () -> Int) : CollectMemo {
    constructor(context: Context, queued: () -> Int) : this(context.getSharedPreferences("xrnmoni", Context.MODE_PRIVATE), queued)

    private val flow = MutableStateFlow(read())

    val status: StateFlow<Status> get() = flow

    /** This install's own random id: every event id is made from it, so two phones never share one. */
    override val installId: String
        get() = prefs.getString("install", null) ?: UUID.randomUUID().toString().replace("-", "").also {
            prefs.edit(commit = true) { putString("install", it) }
        }

    val hub: String get() = prefs.getString("hub", null) ?: BuildConfig.DEFAULT_HUB

    val token: String?
        get() = prefs.getString("token", null)?.let { runCatching { Sealed.open(it) }.getOrNull() }

    val tokenRefused: Boolean
        get() = prefs.getBoolean("tokenRefused", false)

    /** Which token is saved: one more each time a new one is, so a refusal can say which it was about. */
    val tokenGen: Int
        get() = prefs.getInt("tokenGen", 0)

    /**
     * The hub refused the token of [gen]. A post still on its way with the old token when a new one is
     * saved gets its 401 after the Save: that refusal is the old token's, and the new one is tried.
     */
    fun refuse(gen: Int) {
        if (gen == tokenGen) prefs.edit { putBoolean("tokenRefused", true) }
    }

    /** A new token is saved: it is tried, whatever the hub said of the last. */
    private fun SharedPreferences.Editor.freshToken(): SharedPreferences.Editor =
        putInt("tokenGen", tokenGen + 1).putBoolean("tokenRefused", false)

    /** What a Save with a new token does to a refusal, without a Keystore to seal one with (tests). */
    internal fun tokenReplaced() = prefs.edit { freshToken() }

    override var bootKey: String?
        get() = prefs.getString("bootKey", null)
        set(value) = prefs.edit { putString("bootKey", value) }

    override var usageAccess: Boolean
        get() = prefs.getBoolean("usageAccess", false)
        set(value) = prefs.edit { putBoolean("usageAccess", value) }

    /** The parts' statuses last sent ([com.xern.xrnmoni.domain.Health.encode]) and when (ms). */
    override var statusLast: String?
        get() = prefs.getString("statusLast", null)
        set(value) = prefs.edit { putString("statusLast", value) }

    override var statusAt: Long
        get() = prefs.getLong("statusAt", 0)
        set(value) = prefs.edit { putLong("statusAt", value) }

    var autostartOpened: Boolean
        get() = prefs.getBoolean("autostartOpened", false)
        set(value) = prefs.edit { putBoolean("autostartOpened", value) }

    /** Saves the hub and, when given, a new token; a new token is tried again even after a 401. */
    fun save(hub: String, token: String?) {
        prefs.edit {
            putString("hub", hub)
            if (token != null) putString("token", Sealed.seal(token)).freshToken()
        }
        publish()
    }

    /** What a post got. A 2xx that isn't the hub's own answer (a Wi-Fi's sign-in page) is the hub not reached. */
    internal fun posted(at: Long, post: Post) {
        prefs.edit {
            putLong("lastPostAt", at).putInt("lastPost", if (post !is Post.Ok && post.status in 200..299) 0 else post.status)
            if (post is Post.Ok) putLong("lastOkAt", at)
        }
    }

    override fun noteRead(at: Long) {
        prefs.edit { putLong("lastReadAt", at) }
    }

    /** Shows the figures as they are now. */
    fun publish() {
        flow.value = read()
    }

    private fun read() = Status(
        hub = hub,
        hasToken = prefs.contains("token"),
        tokenRefused = tokenRefused,
        lastPostAt = prefs.getLong("lastPostAt", 0),
        lastPost = prefs.getInt("lastPost", -1),
        queued = queued(),
        lastReadAt = prefs.getLong("lastReadAt", 0),
        usageAccess = usageAccess,
        lastOkAt = prefs.getLong("lastOkAt", 0),
    )
}

/** The token at rest: AES-GCM under a key that never leaves the Android Keystore (xrnwal's Sealed). */
private object Sealed {
    private const val KEYSTORE = "AndroidKeyStore"
    private const val ALIAS = "xrnmoni-token"
    private const val CIPHER = "AES/GCM/NoPadding"
    private const val IV_BYTES = 12
    private const val TAG_BITS = 128

    private fun key(): SecretKey {
        val store = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build(),
        )
        return generator.generateKey()
    }

    fun seal(text: String): String {
        val cipher = Cipher.getInstance(CIPHER).apply { init(Cipher.ENCRYPT_MODE, key()) }
        return Base64.getEncoder().encodeToString(cipher.iv + cipher.doFinal(text.toByteArray()))
    }

    fun open(sealed: String): String {
        val bytes = Base64.getDecoder().decode(sealed)
        val spec = GCMParameterSpec(TAG_BITS, bytes, 0, IV_BYTES)
        val cipher = Cipher.getInstance(CIPHER).apply { init(Cipher.DECRYPT_MODE, key(), spec) }
        return String(cipher.doFinal(bytes, IV_BYTES, bytes.size - IV_BYTES))
    }
}
