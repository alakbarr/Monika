package ai.monika.trading

import android.graphics.Color
import android.os.Bundle
import android.webkit.WebView
import androidx.activity.OnBackPressedCallback
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge

/**
 * Monika Android Remote Companion entry activity.
 *
 * Per owner preference, FLAG_SECURE is intentionally NOT enabled so the owner can capture
 * manual PnL/position screenshots; session confidentiality is enforced by monotonic >5-minute
 * biometric re-lock inside [MonikaAndroidPlugin] and hardware-backed Android Keystore storage.
 */
class MainActivity : TauriActivity() {
  private var activeWebView: WebView? = null

  private fun hasActiveQrScannerCamera(): Boolean {
    return try {
      val cls = Class.forName("app.tauri.barcodescanner.BarcodeScannerPlugin")
      val method = cls.getMethod("getActiveCamera")
      method.invoke(null) != null
    } catch (_: Exception) {
      false
    }
  }

  override fun onWebViewCreate(webView: WebView) {
    super.onWebViewCreate(webView)
    activeWebView = webView
  }

  override fun onCreate(savedInstanceState: Bundle?) {
    enableEdgeToEdge(
      statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
      navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT)
    )
    super.onCreate(savedInstanceState)

    onBackPressedDispatcher.addCallback(
      this,
      object : OnBackPressedCallback(true) {
        override fun handleOnBackPressed() {
          if (hasActiveQrScannerCamera()) {
            activeWebView?.evaluateJavascript(
              "window.dispatchEvent(new CustomEvent('monika:cancel-qr-scan'));",
              null
            )
            return
          }
          val wv = activeWebView
          if (wv != null && wv.canGoBack()) {
            wv.goBack()
            return
          }
          isEnabled = false
          onBackPressedDispatcher.onBackPressed()
          isEnabled = true
        }
      }
    )
  }
}
