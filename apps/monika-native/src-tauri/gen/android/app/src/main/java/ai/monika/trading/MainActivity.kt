package ai.monika.trading

import android.os.Bundle
import androidx.activity.enableEdgeToEdge
import app.tauri.TauriActivity

/**
 * Monika Android Remote Companion entry activity.
 *
 * Per owner preference, FLAG_SECURE is intentionally NOT enabled so the owner can capture
 * manual PnL/position screenshots; session confidentiality is enforced by monotonic >5-minute
 * biometric re-lock inside [MonikaAndroidPlugin] and hardware-backed Android Keystore storage.
 */
class MainActivity : TauriActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    enableEdgeToEdge()
    super.onCreate(savedInstanceState)
  }
}
