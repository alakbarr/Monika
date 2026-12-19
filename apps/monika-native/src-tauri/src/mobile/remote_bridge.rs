//! Android Native Remote Companion Bridge (S5-A, G2, G5, G14, G15, G21, G38, G40).
//!
//! Provides fail-closed, cross-platform testable primitives for:
//! - Hardware-backed Android Keystore (`MonikaAndroidPlugin` AES-256-GCM vault)
//! - BiometricPrompt policy & monotonic `onResume` >5-minute session re-lock (`G40`)
//! - Compact 185-byte QR pairing URI parsing & fail-closed endpoint/pin validation
//! - Concurrent Wi-Fi <-> 4G/5G transport failover probing (`GET /api/v1/ping` only)
//! - Sanitized local notifications across 3 allowlisted Android 8+ channels
//! - Path-traversal-safe Android `FileProvider` Share Intent payloads

use crate::keystore::{validate_key, validate_value, KeystoreBackend, KeystoreError};
use crate::pinned_transport::{
    classify_endpoint, execute_pinned_fetch, validate_pin_format, PinnedFetchRequest,
    TransportPolicy,
};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fmt;
use std::net::IpAddr;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};
use tauri::plugin::{Builder as PluginBuilder, TauriPlugin};
use tauri::Runtime;
use tokio::task::JoinSet;
use url::Url;

/// Canonical Android package & Kotlin `@TauriPlugin` class name (verified by `prepare_android_project.py`).
pub const ANDROID_PLUGIN_PACKAGE: &str = "ai.monika.trading";
pub const ANDROID_PLUGIN_CLASS: &str = "MonikaAndroidPlugin";

/// Kotlin `@Command` method names exposed by `MonikaAndroidPlugin.kt`.
pub const CMD_KEYSTORE_GET: &str = "keystoreGet";
pub const CMD_KEYSTORE_SET: &str = "keystoreSet";
pub const CMD_KEYSTORE_DELETE: &str = "keystoreDelete";
pub const CMD_SHARE_FILE: &str = "shareFile";
pub const CMD_GET_LIFECYCLE_STATE: &str = "getLifecycleState";
pub const CMD_LOCK_SESSION: &str = "lockSession";
pub const CMD_ACKNOWLEDGE_UNLOCK: &str = "acknowledgeUnlock";

/// Default background timeout triggering mandatory biometric re-lock on resume (5 minutes).
pub const DEFAULT_BIOMETRIC_RELOCK_TIMEOUT_MS: u64 = 5 * 60 * 1000;

/// Compact QR payload target budget (QR Version <= 7) and hard safety ceiling.
pub const COMPACT_QR_BUDGET_BYTES: usize = 200;
pub const MAX_PAIRING_URI_BYTES: usize = 512;

/// Default and maximum concurrent failover probe timeouts (milliseconds).
pub const DEFAULT_FAILOVER_TIMEOUT_MS: u64 = 2_500;
pub const MIN_FAILOVER_TIMEOUT_MS: u64 = 250;
pub const MAX_FAILOVER_TIMEOUT_MS: u64 = 10_000;

/// Android 8+ notification channel IDs created idempotently by `MonikaAndroidPlugin.load()`.
pub const CHANNEL_CRITICAL_ALERTS: &str = "monika_critical_alerts";
pub const CHANNEL_HITL_APPROVALS: &str = "monika_hitl_approvals";
pub const CHANNEL_TRADE_ACTIVITY: &str = "monika_trade_activity";

pub const ALLOWED_NOTIFICATION_CHANNELS: [&str; 3] = [
    CHANNEL_CRITICAL_ALERTS,
    CHANNEL_HITL_APPROVALS,
    CHANNEL_TRADE_ACTIVITY,
];

pub const MAX_NOTIFICATION_TITLE_CHARS: usize = 80;
pub const MAX_NOTIFICATION_BODY_CHARS: usize = 240;
pub const MAX_BIOMETRIC_REASON_CHARS: usize = 140;

pub const MAX_SHARE_FILENAME_LEN: usize = 128;
pub const MAX_SHARE_PAYLOAD_BYTES: usize = 5 * 1024 * 1024;
pub const ALLOWED_SHARE_MIME_TYPES: [&str; 5] = [
    "text/plain",
    "text/csv",
    "text/markdown",
    "application/json",
    "application/pdf",
];

const OTP_ALLOWED_ALPHABET: &str = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
const SECRET_PREFIXES: [&str; 6] = ["mkd_", "mkl_", "Bearer ", "bearer ", "AIza", "sk-"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MobileBridgeError {
    InvalidQrUri(String),
    InvalidEndpoint(String),
    InvalidNotification(String),
    InvalidShareRequest(String),
    InvalidBiometricPolicy(String),
    BridgeUnavailable(String),
    BridgeInvocation(String),
    LockPoisoned(String),
}

impl fmt::Display for MobileBridgeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidQrUri(msg) => write!(f, "Invalid pairing QR URI: {msg}"),
            Self::InvalidEndpoint(msg) => write!(f, "Invalid failover endpoint: {msg}"),
            Self::InvalidNotification(msg) => write!(f, "Invalid local notification: {msg}"),
            Self::InvalidShareRequest(msg) => write!(f, "Invalid Android share request: {msg}"),
            Self::InvalidBiometricPolicy(msg) => write!(f, "Invalid biometric policy: {msg}"),
            Self::BridgeUnavailable(msg) => write!(f, "Mobile native bridge unavailable: {msg}"),
            Self::BridgeInvocation(msg) => write!(f, "Mobile native bridge failure: {msg}"),
            Self::LockPoisoned(msg) => write!(f, "Internal state lock poisoned: {msg}"),
        }
    }
}

impl std::error::Error for MobileBridgeError {}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct NativeLifecycleState {
    pub locked: bool,
    pub elapsed_ms: u64,
    pub paused_at_ms: Option<u64>,
    pub relock_timeout_ms: u64,
}

impl Default for NativeLifecycleState {
    fn default() -> Self {
        Self {
            locked: false,
            elapsed_ms: 0,
            paused_at_ms: None,
            relock_timeout_ms: DEFAULT_BIOMETRIC_RELOCK_TIMEOUT_MS,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ShareFileRequest {
    pub filename: String,
    pub mime_type: String,
    pub content: String,
}

/// Abstract bridge to Kotlin `MonikaAndroidPlugin` (injected with mock in unit tests).
pub trait AndroidBridgeInvoker: Send + Sync {
    fn keystore_get(&self, service: &str, key: &str) -> Result<Option<String>, MobileBridgeError>;
    fn keystore_set(&self, service: &str, key: &str, value: &str)
        -> Result<(), MobileBridgeError>;
    fn keystore_delete(&self, service: &str, key: &str) -> Result<(), MobileBridgeError>;
    fn share_file(&self, req: &ShareFileRequest) -> Result<(), MobileBridgeError>;
    fn get_lifecycle_state(&self) -> Result<NativeLifecycleState, MobileBridgeError>;
    fn lock_session(&self) -> Result<NativeLifecycleState, MobileBridgeError>;
    fn acknowledge_unlock(&self) -> Result<NativeLifecycleState, MobileBridgeError>;
}

#[cfg(target_os = "android")]
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct KeystoreKeyPayload<'a> {
    service: &'a str,
    key: &'a str,
}

#[cfg(target_os = "android")]
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct KeystoreSetPayload<'a> {
    service: &'a str,
    key: &'a str,
    value: &'a str,
}

#[cfg(target_os = "android")]
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct KeystoreGetResponse {
    value: Option<String>,
}

#[cfg(target_os = "android")]
#[derive(Serialize)]
struct EmptyPayload {}

#[cfg(target_os = "android")]
pub struct TauriAndroidBridgeInvoker<R: Runtime> {
    handle: tauri::plugin::PluginHandle<R>,
}

#[cfg(target_os = "android")]
impl<R: Runtime> TauriAndroidBridgeInvoker<R> {
    pub fn new(handle: tauri::plugin::PluginHandle<R>) -> Self {
        Self { handle }
    }
}

#[cfg(target_os = "android")]
impl<R: Runtime> AndroidBridgeInvoker for TauriAndroidBridgeInvoker<R> {
    fn keystore_get(&self, service: &str, key: &str) -> Result<Option<String>, MobileBridgeError> {
        let resp: KeystoreGetResponse = self
            .handle
            .run_mobile_plugin(CMD_KEYSTORE_GET, KeystoreKeyPayload { service, key })
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))?;
        Ok(resp.value)
    }

    fn keystore_set(
        &self,
        service: &str,
        key: &str,
        value: &str,
    ) -> Result<(), MobileBridgeError> {
        self.handle
            .run_mobile_plugin::<serde_json::Value>(
                CMD_KEYSTORE_SET,
                KeystoreSetPayload {
                    service,
                    key,
                    value,
                },
            )
            .map(|_| ())
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))
    }

    fn keystore_delete(&self, service: &str, key: &str) -> Result<(), MobileBridgeError> {
        self.handle
            .run_mobile_plugin::<serde_json::Value>(
                CMD_KEYSTORE_DELETE,
                KeystoreKeyPayload { service, key },
            )
            .map(|_| ())
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))
    }

    fn share_file(&self, req: &ShareFileRequest) -> Result<(), MobileBridgeError> {
        self.handle
            .run_mobile_plugin::<serde_json::Value>(CMD_SHARE_FILE, req)
            .map(|_| ())
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))
    }

    fn get_lifecycle_state(&self) -> Result<NativeLifecycleState, MobileBridgeError> {
        self.handle
            .run_mobile_plugin(CMD_GET_LIFECYCLE_STATE, EmptyPayload {})
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))
    }

    fn lock_session(&self) -> Result<NativeLifecycleState, MobileBridgeError> {
        self.handle
            .run_mobile_plugin(CMD_LOCK_SESSION, EmptyPayload {})
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))
    }

    fn acknowledge_unlock(&self) -> Result<NativeLifecycleState, MobileBridgeError> {
        self.handle
            .run_mobile_plugin(CMD_ACKNOWLEDGE_UNLOCK, EmptyPayload {})
            .map_err(|err| MobileBridgeError::BridgeInvocation(err.to_string()))
    }
}

/// Hardware-backed Android Keystore adapter conforming to `crate::keystore::KeystoreBackend`.
pub struct AndroidKeystoreBackend {
    invoker: Arc<dyn AndroidBridgeInvoker>,
}

impl AndroidKeystoreBackend {
    pub fn new(invoker: Arc<dyn AndroidBridgeInvoker>) -> Self {
        Self { invoker }
    }
}

impl KeystoreBackend for AndroidKeystoreBackend {
    fn get(&self, service: &str, key: &str) -> Result<Option<String>, KeystoreError> {
        validate_key(key)?;
        self.invoker
            .keystore_get(service, key)
            .map_err(|err| KeystoreError::Backend(err.to_string()))
    }

    fn set(&self, service: &str, key: &str, value: &str) -> Result<(), KeystoreError> {
        validate_key(key)?;
        validate_value(value)?;
        self.invoker
            .keystore_set(service, key, value)
            .map_err(|err| KeystoreError::Backend(err.to_string()))
    }

    fn delete(&self, service: &str, key: &str) -> Result<(), KeystoreError> {
        validate_key(key)?;
        self.invoker
            .keystore_delete(service, key)
            .map_err(|err| KeystoreError::Backend(err.to_string()))
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct SessionLockSnapshot {
    pub locked: bool,
    pub elapsed_ms: u64,
    pub relock_timeout_ms: u64,
    pub reason: Option<String>,
}

#[derive(Debug, Clone)]
struct RelockState {
    locked: bool,
    paused_at_ms: Option<u64>,
    last_elapsed_ms: u64,
    last_reason: Option<String>,
    relock_timeout_ms: u64,
}

/// Monotonic `onResume` >5-minute session re-lock state machine (G40).
#[derive(Debug)]
pub struct BiometricRelockGuard {
    state: Mutex<RelockState>,
}

impl Default for BiometricRelockGuard {
    fn default() -> Self {
        Self::build_with_timeout(DEFAULT_BIOMETRIC_RELOCK_TIMEOUT_MS)
    }
}

impl BiometricRelockGuard {
    fn build_with_timeout(relock_timeout_ms: u64) -> Self {
        Self {
            state: Mutex::new(RelockState {
                locked: false,
                paused_at_ms: None,
                last_elapsed_ms: 0,
                last_reason: None,
                relock_timeout_ms,
            }),
        }
    }

    pub fn new(relock_timeout_ms: u64) -> Result<Self, MobileBridgeError> {
        if relock_timeout_ms == 0 {
            return Err(MobileBridgeError::InvalidBiometricPolicy(
                "Biometric re-lock timeout must be > 0 ms".to_string(),
            ));
        }
        Ok(Self::build_with_timeout(relock_timeout_ms))
    }

    pub fn snapshot(&self) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let guard = self
            .state
            .lock()
            .map_err(|_| MobileBridgeError::LockPoisoned("BiometricRelockGuard".to_string()))?;
        Ok(SessionLockSnapshot {
            locked: guard.locked,
            elapsed_ms: guard.last_elapsed_ms,
            relock_timeout_ms: guard.relock_timeout_ms,
            reason: guard.last_reason.clone(),
        })
    }

    pub fn on_pause(&self, now_monotonic_ms: u64) -> Result<(), MobileBridgeError> {
        let mut guard = self
            .state
            .lock()
            .map_err(|_| MobileBridgeError::LockPoisoned("BiometricRelockGuard".to_string()))?;
        // Preserve the earliest pause timestamp so repeated pause callbacks cannot reset the clock.
        if guard.paused_at_ms.is_none() {
            guard.paused_at_ms = Some(now_monotonic_ms);
        }
        Ok(())
    }

    pub fn on_resume(
        &self,
        now_monotonic_ms: u64,
    ) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let mut guard = self
            .state
            .lock()
            .map_err(|_| MobileBridgeError::LockPoisoned("BiometricRelockGuard".to_string()))?;
        if let Some(paused_at) = guard.paused_at_ms.take() {
            if now_monotonic_ms < paused_at {
                // Fail-closed on monotonic clock anomaly.
                guard.locked = true;
                guard.last_elapsed_ms = guard.relock_timeout_ms.saturating_add(1);
                guard.last_reason = Some("clock_anomaly".to_string());
            } else {
                let elapsed = now_monotonic_ms - paused_at;
                guard.last_elapsed_ms = elapsed;
                if elapsed > guard.relock_timeout_ms {
                    guard.locked = true;
                    guard.last_reason = Some("background_timeout".to_string());
                }
            }
        }
        Ok(SessionLockSnapshot {
            locked: guard.locked,
            elapsed_ms: guard.last_elapsed_ms,
            relock_timeout_ms: guard.relock_timeout_ms,
            reason: guard.last_reason.clone(),
        })
    }

    pub fn lock_now(&self, reason: &str) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let mut guard = self
            .state
            .lock()
            .map_err(|_| MobileBridgeError::LockPoisoned("BiometricRelockGuard".to_string()))?;
        guard.locked = true;
        guard.paused_at_ms = None;
        guard.last_reason = Some(reason.trim().to_string());
        Ok(SessionLockSnapshot {
            locked: guard.locked,
            elapsed_ms: guard.last_elapsed_ms,
            relock_timeout_ms: guard.relock_timeout_ms,
            reason: guard.last_reason.clone(),
        })
    }

    pub fn sync_from_native(
        &self,
        native: &NativeLifecycleState,
    ) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let mut guard = self
            .state
            .lock()
            .map_err(|_| MobileBridgeError::LockPoisoned("BiometricRelockGuard".to_string()))?;
        if native.locked {
            guard.locked = true;
            guard.last_elapsed_ms = guard.last_elapsed_ms.max(native.elapsed_ms);
            if guard.last_reason.is_none() {
                guard.last_reason = Some("native_background_timeout".to_string());
            }
        }
        Ok(SessionLockSnapshot {
            locked: guard.locked,
            elapsed_ms: guard.last_elapsed_ms,
            relock_timeout_ms: guard.relock_timeout_ms,
            reason: guard.last_reason.clone(),
        })
    }

    /// Fail-closed unlock: only clears lock when `verified == true`.
    pub fn verify_unlock(&self, verified: bool) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let mut guard = self
            .state
            .lock()
            .map_err(|_| MobileBridgeError::LockPoisoned("BiometricRelockGuard".to_string()))?;
        if verified {
            guard.locked = false;
            guard.paused_at_ms = None;
            guard.last_elapsed_ms = 0;
            guard.last_reason = None;
        }
        Ok(SessionLockSnapshot {
            locked: guard.locked,
            elapsed_ms: guard.last_elapsed_ms,
            relock_timeout_ms: guard.relock_timeout_ms,
            reason: guard.last_reason.clone(),
        })
    }
}

pub fn validate_biometric_reason(reason: &str) -> Result<String, MobileBridgeError> {
    let cleaned: String = reason
        .trim()
        .chars()
        .filter(|ch| !ch.is_control())
        .take(MAX_BIOMETRIC_REASON_CHARS)
        .collect();
    if cleaned.is_empty() {
        return Err(MobileBridgeError::InvalidBiometricPolicy(
            "Biometric prompt reason cannot be empty".to_string(),
        ));
    }
    Ok(cleaned)
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ParsedPairingQr {
    pub node_id: Option<String>,
    pub label: Option<String>,
    pub endpoints: Vec<String>,
    pub cert_pin_sha256: Option<String>,
    pub otp_code: String,
    pub byte_len: usize,
    pub within_compact_qr_budget: bool,
}

fn normalize_and_validate_otp(raw: &str) -> Result<String, MobileBridgeError> {
    let stripped: String = raw
        .trim()
        .to_ascii_uppercase()
        .chars()
        .filter(|ch| *ch != '-')
        .collect();
    if stripped.len() != 8 {
        return Err(MobileBridgeError::InvalidQrUri(format!(
            "Pairing OTP must contain exactly 8 symbols (got {})",
            stripped.len()
        )));
    }
    if !stripped
        .chars()
        .all(|ch| OTP_ALLOWED_ALPHABET.contains(ch))
    {
        return Err(MobileBridgeError::InvalidQrUri(
            "Pairing OTP contains characters outside safe Base32 alphabet".to_string(),
        ));
    }
    Ok(format!("{}-{}", &stripped[..4], &stripped[4..]))
}

fn validate_optional_node_id(raw: Option<String>) -> Result<Option<String>, MobileBridgeError> {
    let Some(val) = raw.map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) else {
        return Ok(None);
    };
    let Some(hex_part) = val.strip_prefix("nd_") else {
        return Err(MobileBridgeError::InvalidQrUri(
            "Node ID must start with 'nd_'".to_string(),
        ));
    };
    if hex_part.len() != 12 || !hex_part.chars().all(|c| c.is_ascii_hexdigit()) {
        return Err(MobileBridgeError::InvalidQrUri(
            "Node ID must match 'nd_<12hex>'".to_string(),
        ));
    }
    Ok(Some(format!("nd_{}", hex_part.to_ascii_lowercase())))
}

fn sanitize_optional_label(raw: Option<String>) -> Option<String> {
    let cleaned: String = raw?
        .trim()
        .chars()
        .filter(|ch| !ch.is_control())
        .take(24)
        .collect();
    if cleaned.is_empty() {
        None
    } else {
        Some(cleaned)
    }
}

fn normalize_endpoint_url(raw: &str) -> Result<(String, TransportPolicy), MobileBridgeError> {
    let parsed = Url::parse(raw.trim())
        .map_err(|err| MobileBridgeError::InvalidEndpoint(format!("Malformed URL '{raw}': {err}")))?;
    let policy = classify_endpoint(&parsed)
        .map_err(|err| MobileBridgeError::InvalidEndpoint(err.to_string()))?;
    let host = parsed
        .host_str()
        .ok_or_else(|| MobileBridgeError::InvalidEndpoint("Missing host".to_string()))?;
    let port_part = parsed
        .port()
        .map(|p| format!(":{p}"))
        .unwrap_or_default();
    let path = parsed.path().trim_end_matches('/');
    let clean_path = if path == "/" { "" } else { path };
    let normalized = format!("{}://{}{}{}", parsed.scheme(), host, port_part, clean_path);
    Ok((normalized, policy))
}

/// Parse & strictly validate a `monika://pair?...` QR payload (both compact backend `c=`
/// and full §4.3 `v=1&id=...&n=...&e=url1,url2&p=...&o=...` forms).
pub fn parse_pairing_qr_uri(raw_uri: &str) -> Result<ParsedPairingQr, MobileBridgeError> {
    let trimmed = raw_uri.trim();
    if trimmed.is_empty() {
        return Err(MobileBridgeError::InvalidQrUri(
            "QR payload is empty".to_string(),
        ));
    }
    let byte_len = trimmed.len();
    if byte_len > MAX_PAIRING_URI_BYTES {
        return Err(MobileBridgeError::InvalidQrUri(format!(
            "QR payload exceeds {MAX_PAIRING_URI_BYTES}-byte safety ceiling ({byte_len} bytes)"
        )));
    }

    let parsed = Url::parse(trimmed)
        .map_err(|err| MobileBridgeError::InvalidQrUri(format!("Malformed URI: {err}")))?;
    if !parsed.scheme().eq_ignore_ascii_case("monika") {
        return Err(MobileBridgeError::InvalidQrUri(format!(
            "Expected 'monika://' scheme, got '{}'",
            parsed.scheme()
        )));
    }
    let host_ok = parsed
        .host_str()
        .is_some_and(|h| h.eq_ignore_ascii_case("pair"));
    if !host_ok {
        return Err(MobileBridgeError::InvalidQrUri(
            "Expected 'monika://pair' pairing URI".to_string(),
        ));
    }

    let mut params: HashMap<String, String> = HashMap::new();
    for (k, v) in parsed.query_pairs() {
        params.insert(k.to_string(), v.to_string());
    }

    let raw_otp = params
        .get("c")
        .or_else(|| params.get("o"))
        .map(String::as_str)
        .unwrap_or("");
    let otp_code = normalize_and_validate_otp(raw_otp)?;

    let cert_pin_sha256 = match params
        .get("p")
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
    {
        Some(pin) => {
            validate_pin_format(&pin)
                .map_err(|err| MobileBridgeError::InvalidQrUri(err.to_string()))?;
            Some(pin)
        }
        None => None,
    };

    let mut endpoints = Vec::new();
    let mut seen = HashSet::new();
    let mut requires_pin = false;
    if let Some(raw_eps) = params.get("e") {
        for raw_ep in raw_eps.split(',').map(str::trim).filter(|s| !s.is_empty()) {
            let (norm, policy) = normalize_endpoint_url(raw_ep)
                .map_err(|err| MobileBridgeError::InvalidQrUri(err.to_string()))?;
            if policy == TransportPolicy::PinnedSelfSigned {
                requires_pin = true;
            }
            if seen.insert(norm.clone()) {
                endpoints.push(norm);
            }
        }
    }

    if requires_pin && cert_pin_sha256.is_none() {
        return Err(MobileBridgeError::InvalidQrUri(
            "LAN self-signed HTTPS endpoint requires a valid 43-char SHA-256 cert pin ('p=')"
                .to_string(),
        ));
    }

    let node_id = validate_optional_node_id(params.get("id").cloned())?;
    let label = sanitize_optional_label(params.get("n").cloned());

    Ok(ParsedPairingQr {
        node_id,
        label,
        endpoints,
        cert_pin_sha256,
        otp_code,
        byte_len,
        within_compact_qr_budget: byte_len <= COMPACT_QR_BUDGET_BYTES,
    })
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Default)]
#[serde(rename_all = "lowercase")]
pub enum NetworkPreference {
    #[default]
    Auto,
    Wifi,
    Cellular,
    Vpn,
}

impl NetworkPreference {
    pub fn parse_opt(raw: Option<&str>) -> Self {
        match raw.map(str::trim).map(str::to_ascii_lowercase).as_deref() {
            Some("wifi") => Self::Wifi,
            Some("cellular") | Some("4g") | Some("5g") => Self::Cellular,
            Some("vpn") | Some("tailscale") => Self::Vpn,
            _ => Self::Auto,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RankedEndpoint {
    pub endpoint: String,
    pub policy: TransportPolicy,
    pub priority: u8,
}

fn is_rfc1918_or_local_host(host: &str) -> bool {
    let lower = host.to_ascii_lowercase();
    if lower == "localhost" || lower.ends_with(".local") {
        return true;
    }
    let stripped = host.trim_start_matches('[').trim_end_matches(']');
    match stripped.parse::<IpAddr>() {
        Ok(IpAddr::V4(v4)) => v4.is_private() || v4.is_loopback() || v4.is_link_local(),
        Ok(IpAddr::V6(v6)) => v6.is_loopback() || (v6.segments()[0] & 0xfe00) == 0xfc00,
        Err(_) => false,
    }
}

fn endpoint_priority(url: &Url, policy: TransportPolicy, pref: NetworkPreference) -> u8 {
    let host = url.host_str().unwrap_or("");
    let is_lan = is_rfc1918_or_local_host(host);
    match pref {
        NetworkPreference::Wifi => match (policy, is_lan) {
            (TransportPolicy::PinnedSelfSigned, true) => 0,
            (TransportPolicy::WebPkiStrict, _) => 1,
            (TransportPolicy::AllowedPlaintextTunnel, _) => 2,
            (TransportPolicy::PinnedSelfSigned, false) => 3,
        },
        NetworkPreference::Cellular => match (policy, is_lan) {
            (TransportPolicy::WebPkiStrict, _) => 0,
            (TransportPolicy::AllowedPlaintextTunnel, _) => 1,
            (TransportPolicy::PinnedSelfSigned, false) => 2,
            (TransportPolicy::PinnedSelfSigned, true) => 3,
        },
        NetworkPreference::Vpn => match policy {
            TransportPolicy::WebPkiStrict => 0,
            TransportPolicy::AllowedPlaintextTunnel => 1,
            TransportPolicy::PinnedSelfSigned => 2,
        },
        NetworkPreference::Auto => match (policy, is_lan) {
            (TransportPolicy::WebPkiStrict, _) => 0,
            (TransportPolicy::AllowedPlaintextTunnel, _) => 1,
            (TransportPolicy::PinnedSelfSigned, _) => 2,
        },
    }
}

/// Filter, deduplicate, and deterministically rank candidate node endpoints for failover.
pub fn rank_endpoints(
    endpoints: &[String],
    cert_pin_sha256: Option<&str>,
    pref: NetworkPreference,
) -> Result<Vec<RankedEndpoint>, MobileBridgeError> {
    let clean_pin = cert_pin_sha256
        .map(str::trim)
        .filter(|s| !s.is_empty());
    if let Some(pin) = clean_pin {
        validate_pin_format(pin)
            .map_err(|err| MobileBridgeError::InvalidEndpoint(err.to_string()))?;
    }

    let mut ranked = Vec::new();
    let mut seen = HashSet::new();
    for raw in endpoints {
        let Ok((norm, policy)) = normalize_endpoint_url(raw) else {
            continue;
        };
        if policy == TransportPolicy::PinnedSelfSigned && clean_pin.is_none() {
            continue;
        }
        if !seen.insert(norm.clone()) {
            continue;
        }
        let parsed = Url::parse(&norm)
            .map_err(|err| MobileBridgeError::InvalidEndpoint(err.to_string()))?;
        let priority = endpoint_priority(&parsed, policy, pref);
        ranked.push(RankedEndpoint {
            endpoint: norm,
            policy,
            priority,
        });
    }

    if ranked.is_empty() {
        return Err(MobileBridgeError::InvalidEndpoint(
            "No safe endpoints available for failover probe".to_string(),
        ));
    }

    ranked.sort_by_key(|item| item.priority);
    Ok(ranked)
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct EndpointProbeAttempt {
    pub endpoint: String,
    pub ok: bool,
    pub status: Option<u16>,
    pub latency_ms: u64,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct FailoverProbeResult {
    pub healthy_endpoint: Option<String>,
    pub network_preference: NetworkPreference,
    pub attempts: Vec<EndpointProbeAttempt>,
}

/// Concurrently probe candidate node endpoints via idempotent `GET /api/v1/ping`
/// with strict `rustls` ECDSA SHA-256 cert pinning and per-probe timeout.
///
/// Picks the highest-priority healthy endpoint so Wi-Fi <-> 4G/5G handoff never stalls
/// behind an unreachable RFC1918 LAN IP timeout.
pub async fn probe_endpoints_failover(
    endpoints: &[String],
    cert_pin_sha256: Option<&str>,
    pref: NetworkPreference,
    timeout_ms: u64,
) -> Result<FailoverProbeResult, MobileBridgeError> {
    let ranked = rank_endpoints(endpoints, cert_pin_sha256, pref)?;
    let bounded_timeout = Duration::from_millis(
        timeout_ms.clamp(MIN_FAILOVER_TIMEOUT_MS, MAX_FAILOVER_TIMEOUT_MS),
    );
    let pin_owned = cert_pin_sha256
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);

    let mut join_set: JoinSet<(usize, EndpointProbeAttempt)> = JoinSet::new();
    for (idx, item) in ranked.iter().enumerate() {
        let endpoint = item.endpoint.clone();
        let ping_url = format!("{endpoint}/api/v1/ping");
        let pin_for_task = if item.policy == TransportPolicy::PinnedSelfSigned {
            pin_owned.clone()
        } else {
            None
        };

        join_set.spawn(async move {
            let started = Instant::now();
            let req = PinnedFetchRequest {
                url: ping_url,
                method: "GET".to_string(),
                headers: HashMap::new(),
                body: None,
                cert_pin_sha256: pin_for_task,
                ..Default::default()
            };
            let outcome = tokio::time::timeout(bounded_timeout, execute_pinned_fetch(req)).await;
            let latency_ms = u64::try_from(started.elapsed().as_millis()).unwrap_or(u64::MAX);
            let attempt = match outcome {
                Ok(Ok(resp)) => EndpointProbeAttempt {
                    endpoint,
                    ok: (200..300).contains(&resp.status),
                    status: Some(resp.status),
                    latency_ms,
                    error: if (200..300).contains(&resp.status) {
                        None
                    } else {
                        Some(format!("HTTP {}", resp.status))
                    },
                },
                Ok(Err(err)) => EndpointProbeAttempt {
                    endpoint,
                    ok: false,
                    status: None,
                    latency_ms,
                    error: Some(err.to_string()),
                },
                Err(_) => EndpointProbeAttempt {
                    endpoint,
                    ok: false,
                    status: None,
                    latency_ms,
                    error: Some(format!("Probe timed out after {}ms", bounded_timeout.as_millis())),
                },
            };
            (idx, attempt)
        });
    }

    let mut indexed_results: Vec<(usize, EndpointProbeAttempt)> = Vec::with_capacity(ranked.len());
    while let Some(res) = join_set.join_next().await {
        if let Ok(pair) = res {
            indexed_results.push(pair);
        }
    }
    indexed_results.sort_by_key(|(idx, _)| *idx);

    let healthy_endpoint = indexed_results
        .iter()
        .find(|(_, attempt)| attempt.ok)
        .map(|(_, attempt)| attempt.endpoint.clone());
    let attempts = indexed_results
        .into_iter()
        .map(|(_, attempt)| attempt)
        .collect();

    Ok(FailoverProbeResult {
        healthy_endpoint,
        network_preference: pref,
        attempts,
    })
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct LocalNotificationPayload {
    pub channel_id: String,
    pub title: String,
    pub body: String,
}

fn redact_secret_tokens(input: &str) -> String {
    let mut output = input.to_string();
    for prefix in SECRET_PREFIXES {
        while let Some(pos) = output.find(prefix) {
            let tail = &output[pos + prefix.len()..];
            let token_len = tail
                .find(|c: char| c.is_whitespace() || matches!(c, ',' | ';' | '"' | '\'' | ')'))
                .unwrap_or(tail.len());
            let end = pos + prefix.len() + token_len;
            output.replace_range(pos..end, "[REDACTED]");
        }
    }
    output
}

fn sanitize_notification_text(raw: &str, max_chars: usize) -> String {
    let redacted = redact_secret_tokens(raw);
    redacted
        .trim()
        .chars()
        .filter(|ch| !ch.is_control() || *ch == ' ')
        .take(max_chars)
        .collect::<String>()
        .trim()
        .to_string()
}

/// Validate notification channel against allowlist and strip control characters / leaked secrets.
pub fn build_local_notification(
    channel_id: &str,
    title: &str,
    body: &str,
) -> Result<LocalNotificationPayload, MobileBridgeError> {
    let clean_channel = channel_id.trim();
    if !ALLOWED_NOTIFICATION_CHANNELS.contains(&clean_channel) {
        return Err(MobileBridgeError::InvalidNotification(format!(
            "Unsupported notification channel '{clean_channel}'"
        )));
    }
    let clean_title = sanitize_notification_text(title, MAX_NOTIFICATION_TITLE_CHARS);
    if clean_title.is_empty() {
        return Err(MobileBridgeError::InvalidNotification(
            "Notification title cannot be empty".to_string(),
        ));
    }
    let clean_body = sanitize_notification_text(body, MAX_NOTIFICATION_BODY_CHARS);
    if clean_body.is_empty() {
        return Err(MobileBridgeError::InvalidNotification(
            "Notification body cannot be empty".to_string(),
        ));
    }

    Ok(LocalNotificationPayload {
        channel_id: clean_channel.to_string(),
        title: clean_title,
        body: clean_body,
    })
}

/// Validate filename (zero path traversal), MIME type allowlist, and size ceiling for Android Share Intent.
pub fn prepare_share_file_request(
    filename: &str,
    mime_type: &str,
    content: &str,
) -> Result<ShareFileRequest, MobileBridgeError> {
    let trimmed_name = filename.trim();
    if trimmed_name.is_empty() || trimmed_name.len() > MAX_SHARE_FILENAME_LEN {
        return Err(MobileBridgeError::InvalidShareRequest(format!(
            "Filename length must be between 1 and {MAX_SHARE_FILENAME_LEN} bytes"
        )));
    }
    if trimmed_name.contains("..")
        || trimmed_name.contains('/')
        || trimmed_name.contains('\\')
        || trimmed_name.chars().any(|c| c.is_control())
    {
        return Err(MobileBridgeError::InvalidShareRequest(
            "Filename contains forbidden path traversal or control characters".to_string(),
        ));
    }
    if !trimmed_name
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
    {
        return Err(MobileBridgeError::InvalidShareRequest(
            "Filename may contain only ASCII alphanumeric, '.', '_', or '-'".to_string(),
        ));
    }
    if trimmed_name.starts_with('.') {
        return Err(MobileBridgeError::InvalidShareRequest(
            "Hidden dotfiles cannot be shared".to_string(),
        ));
    }

    let base_mime = mime_type
        .split(';')
        .next()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    if !ALLOWED_SHARE_MIME_TYPES.contains(&base_mime.as_str()) {
        return Err(MobileBridgeError::InvalidShareRequest(format!(
            "Unsupported share MIME type '{base_mime}'"
        )));
    }

    if content.len() > MAX_SHARE_PAYLOAD_BYTES {
        return Err(MobileBridgeError::InvalidShareRequest(format!(
            "Share payload exceeds {} byte limit",
            MAX_SHARE_PAYLOAD_BYTES
        )));
    }

    Ok(ShareFileRequest {
        filename: trimmed_name.to_string(),
        mime_type: base_mime,
        content: content.to_string(),
    })
}

/// Runtime coordinator managed in Tauri state across mobile & desktop targets.
pub struct MobileBridgeRuntime {
    relock_guard: BiometricRelockGuard,
    invoker: OnceLock<Arc<dyn AndroidBridgeInvoker>>,
    session_op_lock: std::sync::Mutex<()>,
}

impl Default for MobileBridgeRuntime {
    fn default() -> Self {
        Self::new()
    }
}

impl MobileBridgeRuntime {
    pub fn new() -> Self {
        Self {
            relock_guard: BiometricRelockGuard::default(),
            invoker: OnceLock::new(),
            session_op_lock: std::sync::Mutex::new(()),
        }
    }

    pub fn attach_android_invoker(&self, invoker: Arc<dyn AndroidBridgeInvoker>) {
        let _ = self.invoker.set(invoker);
    }

    pub fn relock_guard(&self) -> &BiometricRelockGuard {
        &self.relock_guard
    }

    pub fn check_session_lock(&self) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let _guard = self
            .session_op_lock
            .lock()
            .map_err(|_| MobileBridgeError::BridgeUnavailable("Session lock poisoned".to_string()))?;
        if let Some(invoker) = self.invoker.get() {
            let native_state = invoker.get_lifecycle_state()?;
            return self.relock_guard.sync_from_native(&native_state);
        }
        self.relock_guard.snapshot()
    }

    pub fn lock_session(&self) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let _guard = self
            .session_op_lock
            .lock()
            .map_err(|_| MobileBridgeError::BridgeUnavailable("Session lock poisoned".to_string()))?;
        if let Some(invoker) = self.invoker.get() {
            let _ = invoker.lock_session()?;
        }
        self.relock_guard.lock_now("manual_lock")
    }

    pub fn unlock_session(&self, verified: bool) -> Result<SessionLockSnapshot, MobileBridgeError> {
        let _guard = self
            .session_op_lock
            .lock()
            .map_err(|_| MobileBridgeError::BridgeUnavailable("Session lock poisoned".to_string()))?;
        let snapshot = self.relock_guard.verify_unlock(verified)?;
        if verified && !snapshot.locked {
            if let Some(invoker) = self.invoker.get() {
                let _ = invoker.acknowledge_unlock()?;
            }
        }
        Ok(snapshot)
    }

    pub fn share_file(
        &self,
        filename: &str,
        mime_type: &str,
        content: &str,
    ) -> Result<(), MobileBridgeError> {
        let req = prepare_share_file_request(filename, mime_type, content)?;
        let invoker = self.invoker.get().ok_or_else(|| {
            MobileBridgeError::BridgeUnavailable(
                "Native share intent is only available on mobile targets; use dialog+fs save on desktop.".to_string(),
            )
        })?;
        invoker.share_file(&req)
    }
}

/// Initialize the internal `monika-mobile` Tauri v2 plugin.
/// On Android, binds `ai.monika.trading.MonikaAndroidPlugin` and wires hardware Android Keystore.
pub fn init<R: Runtime>(runtime: Arc<MobileBridgeRuntime>) -> TauriPlugin<R> {
    PluginBuilder::new("monika-mobile")
        .setup(move |_app, _api| {
            #[cfg(target_os = "android")]
            {
                let handle =
                    _api.register_android_plugin(ANDROID_PLUGIN_PACKAGE, ANDROID_PLUGIN_CLASS)?;
                let invoker: Arc<dyn AndroidBridgeInvoker> =
                    Arc::new(TauriAndroidBridgeInvoker::new(handle));
                crate::keystore::register_mobile_keystore_backend(Arc::new(
                    AndroidKeystoreBackend::new(invoker.clone()),
                ));
                runtime.attach_android_invoker(invoker);
            }
            #[cfg(not(target_os = "android"))]
            let _ = &runtime;
            Ok(())
        })
        .build()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pinned_transport::{
        compute_der_cert_pin_b64url, ensure_crypto_provider_installed, ring_crypto_provider,
    };
    use rcgen::generate_simple_self_signed;
    use rustls::ServerConfig;
    use rustls_pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer};
    use std::sync::atomic::{AtomicBool, Ordering};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;
    use tokio_rustls::TlsAcceptor;

    struct MockAndroidBridge {
        store: Mutex<HashMap<(String, String), String>>,
        shared: Mutex<Vec<ShareFileRequest>>,
        lifecycle: Mutex<NativeLifecycleState>,
        fail_keystore: AtomicBool,
    }

    impl MockAndroidBridge {
        fn new() -> Self {
            Self {
                store: Mutex::new(HashMap::new()),
                shared: Mutex::new(Vec::new()),
                lifecycle: Mutex::new(NativeLifecycleState::default()),
                fail_keystore: AtomicBool::new(false),
            }
        }
    }

    impl AndroidBridgeInvoker for MockAndroidBridge {
        fn keystore_get(
            &self,
            service: &str,
            key: &str,
        ) -> Result<Option<String>, MobileBridgeError> {
            if self.fail_keystore.load(Ordering::Acquire) {
                return Err(MobileBridgeError::BridgeInvocation(
                    "Simulated TEE failure".to_string(),
                ));
            }
            Ok(self
                .store
                .lock()
                .unwrap()
                .get(&(service.to_string(), key.to_string()))
                .cloned())
        }

        fn keystore_set(
            &self,
            service: &str,
            key: &str,
            value: &str,
        ) -> Result<(), MobileBridgeError> {
            if self.fail_keystore.load(Ordering::Acquire) {
                return Err(MobileBridgeError::BridgeInvocation(
                    "Simulated TEE write error".to_string(),
                ));
            }
            self.store
                .lock()
                .unwrap()
                .insert((service.to_string(), key.to_string()), value.to_string());
            Ok(())
        }

        fn keystore_delete(&self, service: &str, key: &str) -> Result<(), MobileBridgeError> {
            if self.fail_keystore.load(Ordering::Acquire) {
                return Err(MobileBridgeError::BridgeInvocation(
                    "Simulated TEE delete error".to_string(),
                ));
            }
            self.store
                .lock()
                .unwrap()
                .remove(&(service.to_string(), key.to_string()));
            Ok(())
        }

        fn share_file(&self, req: &ShareFileRequest) -> Result<(), MobileBridgeError> {
            self.shared.lock().unwrap().push(req.clone());
            Ok(())
        }

        fn get_lifecycle_state(&self) -> Result<NativeLifecycleState, MobileBridgeError> {
            Ok(self.lifecycle.lock().unwrap().clone())
        }

        fn lock_session(&self) -> Result<NativeLifecycleState, MobileBridgeError> {
            let mut guard = self.lifecycle.lock().unwrap();
            guard.locked = true;
            Ok(guard.clone())
        }

        fn acknowledge_unlock(&self) -> Result<NativeLifecycleState, MobileBridgeError> {
            let mut guard = self.lifecycle.lock().unwrap();
            guard.locked = false;
            guard.elapsed_ms = 0;
            Ok(guard.clone())
        }
    }

    #[test]
    fn biometric_relock_guard_enforces_monotonic_5m_boundary_and_fail_closed_unlock() {
        assert!(matches!(
            BiometricRelockGuard::new(0),
            Err(MobileBridgeError::InvalidBiometricPolicy(_))
        ));

        let guard = BiometricRelockGuard::new(300_000).unwrap();
        assert!(!guard.snapshot().unwrap().locked);

        // Backgrounded for exactly 300_000 ms (5m00s) -> stays unlocked
        guard.on_pause(1_000).unwrap();
        // Repeated on_pause must NOT reset original pause timestamp
        guard.on_pause(250_000).unwrap();
        let snap = guard.on_resume(301_000).unwrap();
        assert!(!snap.locked);
        assert_eq!(snap.elapsed_ms, 300_000);

        // Backgrounded for 300_001 ms (> 5m) -> MUST lock fail-closed
        guard.on_pause(400_000).unwrap();
        let locked = guard.on_resume(700_001).unwrap();
        assert!(locked.locked);
        assert_eq!(locked.elapsed_ms, 300_001);
        assert_eq!(locked.reason.as_deref(), Some("background_timeout"));

        // Cancelled/failed biometric keeps session locked
        let still_locked = guard.verify_unlock(false).unwrap();
        assert!(still_locked.locked);

        // Verified biometric unlocks cleanly
        let unlocked = guard.verify_unlock(true).unwrap();
        assert!(!unlocked.locked);
        assert_eq!(unlocked.elapsed_ms, 0);

        // Monotonic clock rollback -> fail-closed lock
        guard.on_pause(900_000).unwrap();
        let anomaly = guard.on_resume(899_000).unwrap();
        assert!(anomaly.locked);
        assert_eq!(anomaly.reason.as_deref(), Some("clock_anomaly"));
    }

    #[test]
    fn mobile_runtime_syncs_native_android_lock_and_share_intent() {
        let runtime = MobileBridgeRuntime::new();
        // Without Android bridge attached, share_file fails closed cleanly
        assert!(matches!(
            runtime.share_file("report.csv", "text/csv", "a,b\n1,2"),
            Err(MobileBridgeError::BridgeUnavailable(_))
        ));

        let mock = Arc::new(MockAndroidBridge::new());
        runtime.attach_android_invoker(mock.clone());

        // Simulate Kotlin MonikaAndroidPlugin latching lock after >5m in Doze
        {
            let mut lc = mock.lifecycle.lock().unwrap();
            lc.locked = true;
            lc.elapsed_ms = 360_000;
        }
        let synced = runtime.check_session_lock().unwrap();
        assert!(synced.locked);
        assert_eq!(synced.elapsed_ms, 360_000);

        // Failed biometric does not clear Kotlin lock
        assert!(runtime.unlock_session(false).unwrap().locked);
        assert!(mock.lifecycle.lock().unwrap().locked);

        // Verified biometric clears both Rust and Kotlin locks
        assert!(!runtime.unlock_session(true).unwrap().locked);
        assert!(!mock.lifecycle.lock().unwrap().locked);

        // Manual lock propagates to Kotlin
        assert!(runtime.lock_session().unwrap().locked);
        assert!(mock.lifecycle.lock().unwrap().locked);

        // Valid share intent succeeds and reaches Kotlin bridge
        runtime
            .share_file("journal_2026.csv", "text/csv; charset=utf-8", "sym,pnl\nXAUUSD,12.5")
            .unwrap();
        let shared = mock.shared.lock().unwrap();
        assert_eq!(shared.len(), 1);
        assert_eq!(shared[0].filename, "journal_2026.csv");
        assert_eq!(shared[0].mime_type, "text/csv");
    }

    #[test]
    fn android_keystore_backend_roundtrips_and_fails_closed() {
        let mock = Arc::new(MockAndroidBridge::new());
        let backend = AndroidKeystoreBackend::new(mock.clone());
        let ks = crate::keystore::KeystoreService::new("ai.monika.trading", Arc::new(backend));

        assert_eq!(ks.get("node_token:nd_aabbccddeeff").unwrap(), None);
        ks.set("node_token:nd_aabbccddeeff", "mkd_android_hardware_token")
            .unwrap();
        assert_eq!(
            ks.get("node_token:nd_aabbccddeeff").unwrap().as_deref(),
            Some("mkd_android_hardware_token")
        );
        ks.delete("node_token:nd_aabbccddeeff").unwrap();
        assert_eq!(ks.get("node_token:nd_aabbccddeeff").unwrap(), None);

        // Simulated hardware TEE error fails closed
        mock.fail_keystore.store(true, Ordering::Release);
        assert!(matches!(
            ks.get("node_token:nd_aabbccddeeff"),
            Err(KeystoreError::Backend(_))
        ));
        assert!(matches!(
            ks.set("node_token:nd_aabbccddeeff", "mkd_x"),
            Err(KeystoreError::Backend(_))
        ));
    }

    #[test]
    fn parse_pairing_qr_uri_validates_compact_185b_payloads_and_rejects_unsafe_inputs() {
        let valid_pin = compute_der_cert_pin_b64url(b"monika-android-test-cert");

        // Backend compact `c=` format (<= 200B)
        let compact = format!(
            "monika://pair?e=https://vps-sg.tailnet.ts.net&c=ABCD-EFGH&p={valid_pin}"
        );
        let parsed_compact = parse_pairing_qr_uri(&compact).unwrap();
        assert!(parsed_compact.within_compact_qr_budget);
        assert_eq!(parsed_compact.otp_code, "ABCD-EFGH");
        assert_eq!(
            parsed_compact.endpoints,
            vec!["https://vps-sg.tailnet.ts.net".to_string()]
        );
        assert_eq!(parsed_compact.cert_pin_sha256.as_deref(), Some(valid_pin.as_str()));

        // Full §4.3 multi-endpoint format (`o=` + `id=` + `n=` + Tailscale + LAN TLS)
        let full = format!(
            "monika://pair?v=1&id=nd_0123456789ab&n=VPS%20SG&e=https://vps.ts.net,https://192.168.1.50:8443,http://100.88.12.5:8000&p={valid_pin}&o=23456789"
        );
        let parsed_full = parse_pairing_qr_uri(&full).unwrap();
        assert!(parsed_full.within_compact_qr_budget);
        assert_eq!(parsed_full.node_id.as_deref(), Some("nd_0123456789ab"));
        assert_eq!(parsed_full.label.as_deref(), Some("VPS SG"));
        assert_eq!(parsed_full.otp_code, "2345-6789");
        assert_eq!(parsed_full.endpoints.len(), 3);

        // Fail-closed negative cases
        assert!(parse_pairing_qr_uri("").is_err());
        assert!(parse_pairing_qr_uri("https://evil.example/pair?c=ABCD-EFGH").is_err());
        assert!(parse_pairing_qr_uri("monika://other?c=ABCD-EFGH").is_err());
        // Plaintext LAN HTTP rejected fail-closed
        assert!(parse_pairing_qr_uri("monika://pair?e=http://192.168.1.50:8000&c=ABCD-EFGH").is_err());
        // LAN self-signed HTTPS without pin rejected fail-closed
        assert!(parse_pairing_qr_uri("monika://pair?e=https://192.168.1.50:8443&c=ABCD-EFGH").is_err());
        // Confusable OTP symbols (0, 1, O, I) rejected fail-closed
        assert!(parse_pairing_qr_uri("monika://pair?e=https://vps.ts.net&c=0O1I-ABCD").is_err());
        // Oversized DoS URI rejected
        let giant = format!("monika://pair?c=ABCD-EFGH&n={}", "A".repeat(600));
        assert!(parse_pairing_qr_uri(&giant).is_err());
    }

    #[test]
    fn endpoint_ranking_adapts_to_wifi_vs_cellular_and_filters_unpinned_lan() {
        let pin = compute_der_cert_pin_b64url(b"rank-cert");
        let eps = vec![
            "https://192.168.1.50:8443".to_string(),
            "https://vps-sg.tailnet.ts.net".to_string(),
            "http://100.77.2.10:8000".to_string(),
            "http://192.168.1.50:8000".to_string(), // unsafe plaintext LAN -> dropped
        ];

        let wifi_ranked = rank_endpoints(&eps, Some(&pin), NetworkPreference::Wifi).unwrap();
        assert_eq!(wifi_ranked.len(), 3);
        assert_eq!(wifi_ranked[0].endpoint, "https://192.168.1.50:8443");
        assert_eq!(wifi_ranked[1].endpoint, "https://vps-sg.tailnet.ts.net");
        assert_eq!(wifi_ranked[2].endpoint, "http://100.77.2.10:8000");

        let cell_ranked = rank_endpoints(&eps, Some(&pin), NetworkPreference::Cellular).unwrap();
        assert_eq!(cell_ranked[0].endpoint, "https://vps-sg.tailnet.ts.net");
        assert_eq!(cell_ranked[1].endpoint, "http://100.77.2.10:8000");
        assert_eq!(cell_ranked[2].endpoint, "https://192.168.1.50:8443");

        // Without cert pin, LAN self-signed HTTPS is filtered out fail-closed
        let no_pin = rank_endpoints(&eps, None, NetworkPreference::Auto).unwrap();
        assert_eq!(no_pin.len(), 2);
        assert!(no_pin.iter().all(|r| !r.endpoint.contains("192.168.1.50")));
    }

    #[tokio::test]
    async fn concurrent_failover_switches_from_dead_endpoint_to_live_pinned_tls_and_rejects_bad_pin() {
        ensure_crypto_provider_installed();

        // Bind a dead port (bind then drop immediately so connection refuses quickly)
        let dead_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let dead_port = dead_listener.local_addr().unwrap().port();
        drop(dead_listener);

        // Spin up a real local ECDSA P-256 self-signed TLS server serving `/api/v1/ping`
        let certified = generate_simple_self_signed(vec!["127.0.0.1".to_string()]).unwrap();
        let cert_der = certified.cert.der().to_vec();
        let key_der = certified.key_pair.serialize_der();
        let good_pin = compute_der_cert_pin_b64url(&cert_der);
        let wrong_pin = compute_der_cert_pin_b64url(b"mismatched-mitm-certificate");

        let server_cfg = ServerConfig::builder_with_provider(Arc::new(ring_crypto_provider()))
            .with_safe_default_protocol_versions()
            .unwrap()
            .with_no_client_auth()
            .with_single_cert(
                vec![CertificateDer::from(cert_der)],
                PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(key_der)),
            )
            .unwrap();
        let acceptor = TlsAcceptor::from(Arc::new(server_cfg));
        let live_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let live_port = live_listener.local_addr().unwrap().port();

        let server_task = tokio::spawn(async move {
            for _ in 0..2 {
                let Ok((stream, _)) = live_listener.accept().await else {
                    break;
                };
                let acceptor_clone = acceptor.clone();
                tokio::spawn(async move {
                    if let Ok(mut tls_stream) = acceptor_clone.accept(stream).await {
                        let mut buf = [0u8; 1024];
                        let _ = tls_stream.read(&mut buf).await;
                        let body = r#"{"status":"ok"}"#;
                        let resp = format!(
                            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                            body.len(),
                            body
                        );
                        let _ = tls_stream.write_all(resp.as_bytes()).await;
                        let _ = tls_stream.shutdown().await;
                    }
                });
            }
        });

        let endpoints = vec![
            format!("https://127.0.0.1:{dead_port}"),
            format!("https://127.0.0.1:{live_port}"),
        ];

        // 1. Valid pin -> automatically fails over from dead endpoint to live pinned TLS server
        let ok_res = probe_endpoints_failover(
            &endpoints,
            Some(&good_pin),
            NetworkPreference::Cellular,
            2_500,
        )
        .await
        .unwrap();
        assert_eq!(
            ok_res.healthy_endpoint.as_deref(),
            Some(format!("https://127.0.0.1:{live_port}").as_str())
        );
        assert_eq!(ok_res.attempts.len(), 2);

        // 2. Wrong pin -> MITM / mismatched cert MUST fail closed (no healthy endpoint)
        let bad_res = probe_endpoints_failover(
            &endpoints,
            Some(&wrong_pin),
            NetworkPreference::Cellular,
            2_500,
        )
        .await
        .unwrap();
        assert_eq!(bad_res.healthy_endpoint, None);
        assert!(bad_res.attempts.iter().all(|a| !a.ok));

        server_task.abort();
    }

    #[test]
    fn local_notification_validates_channels_and_redacts_secrets() {
        assert!(build_local_notification("unknown_channel", "Hi", "Body").is_err());
        assert!(build_local_notification(CHANNEL_CRITICAL_ALERTS, "   ", "Body").is_err());
        assert!(build_local_notification(CHANNEL_CRITICAL_ALERTS, "Title", "\n\t").is_err());

        let sanitized = build_local_notification(
            CHANNEL_CRITICAL_ALERTS,
            "Kill-Switch Triggered\n",
            "Auth token mkd_secret_123456 and Bearer top_secret_jwt revoked",
        )
        .unwrap();
        assert_eq!(sanitized.channel_id, CHANNEL_CRITICAL_ALERTS);
        assert_eq!(sanitized.title, "Kill-Switch Triggered");
        assert!(!sanitized.body.contains("mkd_secret"));
        assert!(!sanitized.body.contains("top_secret_jwt"));
        assert!(sanitized.body.contains("[REDACTED]"));
    }

    #[test]
    fn share_file_validation_blocks_path_traversal_and_unsafe_mime() {
        assert!(prepare_share_file_request("../secret.env", "text/plain", "x").is_err());
        assert!(prepare_share_file_request("sub/file.csv", "text/csv", "x").is_err());
        assert!(prepare_share_file_request(".hidden.txt", "text/plain", "x").is_err());
        assert!(prepare_share_file_request("run.apk", "application/vnd.android.package-archive", "x").is_err());

        let ok = prepare_share_file_request("pnl_report.json", "application/json; charset=utf-8", "{}").unwrap();
        assert_eq!(ok.filename, "pnl_report.json");
        assert_eq!(ok.mime_type, "application/json");

        assert!(validate_biometric_reason("Approve BUY XAUUSD").is_ok());
        assert!(validate_biometric_reason("   \n  ").is_err());
    }
}
