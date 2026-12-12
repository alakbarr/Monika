package ai.monika.trading

import android.app.Activity
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.SystemClock
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.webkit.WebView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.FileProvider
import app.tauri.annotation.Command
import app.tauri.annotation.InvokeArg
import app.tauri.annotation.TauriPlugin
import app.tauri.plugin.Invoke
import app.tauri.plugin.JSObject
import app.tauri.plugin.Plugin
import java.io.File
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

@InvokeArg
class KeystoreKeyArgs {
  lateinit var service: String
  lateinit var key: String
}

@InvokeArg
class KeystoreSetArgs {
  lateinit var service: String
  lateinit var key: String
  lateinit var value: String
}

@InvokeArg
class ShareFileArgs {
  lateinit var filename: String
  lateinit var mimeType: String
  lateinit var content: String
}

/**
 * Native Android Tauri v2 plugin providing:
 * 1. Hardware-backed Android Keystore (AES-256-GCM TEE/StrongBox) secret vault (G2)
 * 2. Monotonic `onPause`/`onResume` >5-minute biometric re-lock latch (G40)
 * 3. Idempotent Android 8+ Notification Channels for critical/HITL/trade alerts (G15)
 * 4. Scoped `FileProvider` Share Intent for report/CSV exports (G47)
 */
@TauriPlugin
class MonikaAndroidPlugin(private val activity: Activity) : Plugin(activity) {
  companion object {
    private const val ANDROID_KEYSTORE_PROVIDER = "AndroidKeyStore"
    private const val VAULT_KEY_ALIAS = "ai.monika.trading.vault.aes256gcm"
    private const val PREFS_NAME = "monika_secure_vault_v1"
    private const val GCM_TAG_BITS = 128
    private const val GCM_IV_BYTES = 12
    private const val MAX_KEY_LEN = 128
    private const val MAX_VALUE_BYTES = 1024
    private const val MAX_SHARE_FILENAME_LEN = 128
    private const val MAX_SHARE_PAYLOAD_BYTES = 5 * 1024 * 1024
    private const val DEFAULT_RELOCK_TIMEOUT_MS = 5L * 60L * 1000L

    private const val CHANNEL_CRITICAL_ALERTS = "monika_critical_alerts"
    private const val CHANNEL_HITL_APPROVALS = "monika_hitl_approvals"
    private const val CHANNEL_TRADE_ACTIVITY = "monika_trade_activity"

    private val ALLOWED_SHARE_MIMES = setOf(
      "text/plain",
      "text/csv",
      "text/markdown",
      "application/json",
      "application/pdf"
    )
  }

  private val stateLock = Any()
  private val vaultLock = Any()
  private var sessionLocked: Boolean = false
  private var pausedAtElapsedMs: Long? = null
  private var lastElapsedMs: Long = 0L

  override fun load(webView: WebView) {
    super.load(webView)
    ensureNotificationChannels()
  }

  override fun onPause(activity: AppCompatActivity) {
    super.onPause(activity)
    synchronized(stateLock) {
      if (pausedAtElapsedMs == null) {
        pausedAtElapsedMs = SystemClock.elapsedRealtime()
      }
    }
  }

  override fun onResume(activity: AppCompatActivity) {
    super.onResume(activity)
    var shouldEmitLock = false
    var elapsedSnapshot = 0L
    synchronized(stateLock) {
      val pausedAt = pausedAtElapsedMs
      pausedAtElapsedMs = null
      if (pausedAt != null) {
        val now = SystemClock.elapsedRealtime()
        if (now < pausedAt) {
          // Fail closed on monotonic anomaly
          sessionLocked = true
          lastElapsedMs = DEFAULT_RELOCK_TIMEOUT_MS + 1L
          shouldEmitLock = true
          elapsedSnapshot = lastElapsedMs
        } else {
          val elapsed = now - pausedAt
          lastElapsedMs = elapsed
          if (elapsed > DEFAULT_RELOCK_TIMEOUT_MS) {
            sessionLocked = true
            shouldEmitLock = true
            elapsedSnapshot = elapsed
          }
        }
      }
    }
    if (shouldEmitLock) {
      val payload = JSObject().apply {
        put("locked", true)
        put("elapsedMs", elapsedSnapshot)
        put("reason", "background_timeout")
      }
      trigger("sessionLocked", payload)
    }
  }

  private fun ensureNotificationChannels() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
    val manager = activity.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
      ?: return

    val channels = listOf(
      NotificationChannel(
        CHANNEL_CRITICAL_ALERTS,
        "Critical Risk & Kill-Switch",
        NotificationManager.IMPORTANCE_HIGH
      ).apply {
        description = "Emergency kill-switch, circuit breaker, and risk breach alerts."
      },
      NotificationChannel(
        CHANNEL_HITL_APPROVALS,
        "Trade Approvals (HITL)",
        NotificationManager.IMPORTANCE_HIGH
      ).apply {
        description = "Pending trade approvals requiring owner confirmation."
      },
      NotificationChannel(
        CHANNEL_TRADE_ACTIVITY,
        "Trade Activity",
        NotificationManager.IMPORTANCE_DEFAULT
      ).apply {
        description = "Order executions and position updates."
      }
    )
    channels.forEach { manager.createNotificationChannel(it) }
  }

  private fun validateKey(key: String) {
    if (key.isEmpty() || key.length > MAX_KEY_LEN) {
      throw IllegalArgumentException("Key length must be between 1 and $MAX_KEY_LEN bytes")
    }
    if (key.contains("..")) {
      throw IllegalArgumentException("Key must not contain '..'")
    }
    val valid = key.all { ch ->
      (ch in 'a'..'z') || (ch in 'A'..'Z') || (ch in '0'..'9') || ch in charArrayOf('.', '_', ':', '-')
    }
    if (!valid) {
      throw IllegalArgumentException("Key contains disallowed characters")
    }
  }

  private fun validateValue(value: String) {
    val bytes = value.toByteArray(StandardCharsets.UTF_8)
    if (bytes.isEmpty() || bytes.size > MAX_VALUE_BYTES) {
      throw IllegalArgumentException("Secret value size must be between 1 and $MAX_VALUE_BYTES bytes")
    }
  }

  private fun storageKey(service: String, key: String): String = "$service::$key"

  private fun getOrCreateVaultKey(): SecretKey {
    val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE_PROVIDER).apply { load(null) }
    val existing = keyStore.getKey(VAULT_KEY_ALIAS, null) as? SecretKey
    if (existing != null) return existing

    val keyGen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE_PROVIDER)
    val baseBuilder = KeyGenParameterSpec.Builder(
      VAULT_KEY_ALIAS,
      KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
    )
      .setKeySize(256)
      .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
      .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
      .setRandomizedEncryptionRequired(true)

    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
      try {
        keyGen.init(baseBuilder.setIsStrongBoxBacked(true).build())
        return keyGen.generateKey()
      } catch (_: Exception) {
        // Gracefully fall back to standard hardware TEE AndroidKeyStore when StrongBox is absent.
      }
    }

    val teeSpec = KeyGenParameterSpec.Builder(
      VAULT_KEY_ALIAS,
      KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
    )
      .setKeySize(256)
      .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
      .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
      .setRandomizedEncryptionRequired(true)
      .build()
    keyGen.init(teeSpec)
    return keyGen.generateKey()
  }

  private fun encryptSecret(plaintext: String): String {
    synchronized(vaultLock) {
      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.ENCRYPT_MODE, getOrCreateVaultKey())
      val iv = cipher.iv
      if (iv.size != GCM_IV_BYTES) {
        throw IllegalStateException("Unexpected AES-GCM IV length: ${iv.size}")
      }
      val ciphertext = cipher.doFinal(plaintext.toByteArray(StandardCharsets.UTF_8))
      val combined = ByteArray(iv.size + ciphertext.size)
      System.arraycopy(iv, 0, combined, 0, iv.size)
      System.arraycopy(ciphertext, 0, combined, iv.size, ciphertext.size)
      return Base64.encodeToString(combined, Base64.NO_WRAP)
    }
  }

  private fun decryptSecret(encoded: String): String {
    synchronized(vaultLock) {
      val combined = Base64.decode(encoded, Base64.NO_WRAP)
      if (combined.size <= GCM_IV_BYTES) {
        throw IllegalStateException("Corrupted encrypted secret payload")
      }
      val iv = combined.copyOfRange(0, GCM_IV_BYTES)
      val ciphertext = combined.copyOfRange(GCM_IV_BYTES, combined.size)
      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.DECRYPT_MODE, getOrCreateVaultKey(), GCMParameterSpec(GCM_TAG_BITS, iv))
      val plain = cipher.doFinal(ciphertext)
      return String(plain, StandardCharsets.UTF_8)
    }
  }

  private fun securePrefs() = activity.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

  @Command
  fun keystoreGet(invoke: Invoke) {
    try {
      val args = invoke.parseArgs(KeystoreKeyArgs::class.java)
      validateKey(args.key)
      val blob = securePrefs().getString(storageKey(args.service, args.key), null)
      val res = JSObject()
      if (blob == null) {
        res.put("value", null)
      } else {
        res.put("value", decryptSecret(blob))
      }
      invoke.resolve(res)
    } catch (err: Exception) {
      invoke.reject("Android Keystore read failed: ${err.message}")
    }
  }

  @Command
  fun keystoreSet(invoke: Invoke) {
    try {
      val args = invoke.parseArgs(KeystoreSetArgs::class.java)
      validateKey(args.key)
      validateValue(args.value)
      val encrypted = encryptSecret(args.value)
      val ok = securePrefs()
        .edit()
        .putString(storageKey(args.service, args.key), encrypted)
        .commit()
      if (!ok) {
        invoke.reject("Failed to commit encrypted secret to Android vault")
        return
      }
      invoke.resolve(JSObject().apply { put("ok", true) })
    } catch (err: Exception) {
      invoke.reject("Android Keystore write failed: ${err.message}")
    }
  }

  @Command
  fun keystoreDelete(invoke: Invoke) {
    try {
      val args = invoke.parseArgs(KeystoreKeyArgs::class.java)
      validateKey(args.key)
      securePrefs()
        .edit()
        .remove(storageKey(args.service, args.key))
        .commit()
      invoke.resolve(JSObject().apply { put("ok", true) })
    } catch (err: Exception) {
      invoke.reject("Android Keystore delete failed: ${err.message}")
    }
  }

  private fun buildLifecycleSnapshot(): JSObject {
    synchronized(stateLock) {
      return JSObject().apply {
        put("locked", sessionLocked)
        put("elapsedMs", lastElapsedMs)
        put("pausedAtMs", pausedAtElapsedMs)
        put("relockTimeoutMs", DEFAULT_RELOCK_TIMEOUT_MS)
      }
    }
  }

  @Command
  fun getLifecycleState(invoke: Invoke) {
    invoke.resolve(buildLifecycleSnapshot())
  }

  @Command
  fun lockSession(invoke: Invoke) {
    synchronized(stateLock) {
      sessionLocked = true
      pausedAtElapsedMs = null
    }
    invoke.resolve(buildLifecycleSnapshot())
  }

  @Command
  fun acknowledgeUnlock(invoke: Invoke) {
    synchronized(stateLock) {
      sessionLocked = false
      pausedAtElapsedMs = null
      lastElapsedMs = 0L
    }
    invoke.resolve(buildLifecycleSnapshot())
  }

  @Command
  fun shareFile(invoke: Invoke) {
    try {
      val args = invoke.parseArgs(ShareFileArgs::class.java)
      val cleanName = args.filename.trim()
      if (cleanName.isEmpty() || cleanName.length > MAX_SHARE_FILENAME_LEN ||
        cleanName.startsWith(".") || cleanName.contains("..") ||
        cleanName.contains("/") || cleanName.contains("\\")
      ) {
        invoke.reject("Unsafe share filename rejected")
        return
      }
      val baseMime = args.mimeType.substringBefore(";").trim().lowercase()
      if (!ALLOWED_SHARE_MIMES.contains(baseMime)) {
        invoke.reject("Unsupported share MIME type: $baseMime")
        return
      }
      val bytes = args.content.toByteArray(StandardCharsets.UTF_8)
      if (bytes.size > MAX_SHARE_PAYLOAD_BYTES) {
        invoke.reject("Share payload exceeds 5 MiB limit")
        return
      }

      val shareDir = File(activity.cacheDir, "shared").apply { mkdirs() }
      val cutoffMs = System.currentTimeMillis() - (60L * 60L * 1000L)
      shareDir.listFiles()?.forEach { old ->
        if (old.isFile && old.lastModified() < cutoffMs) {
          old.delete()
        }
      }
      val target = File(shareDir, cleanName)
      target.writeBytes(bytes)

      val uri = FileProvider.getUriForFile(
        activity,
        "${activity.packageName}.fileprovider",
        target
      )
      val sendIntent = Intent(Intent.ACTION_SEND).apply {
        type = baseMime
        putExtra(Intent.EXTRA_STREAM, uri)
        putExtra(Intent.EXTRA_TITLE, cleanName)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
      }
      val chooser = Intent.createChooser(sendIntent, "Share $cleanName")
      activity.runOnUiThread {
        activity.startActivity(chooser)
      }
      invoke.resolve(JSObject().apply { put("ok", true) })
    } catch (err: Exception) {
      invoke.reject("Android share intent failed: ${err.message}")
    }
  }
}
