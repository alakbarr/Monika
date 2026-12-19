//! OS-backed DPAPI / Credential Manager keystore for zero-login local owner auth (G2, G30).

use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};
use std::collections::HashMap;
use std::fmt;
#[cfg(any(target_os = "android", target_os = "ios"))]
use std::sync::OnceLock;
use std::sync::{Arc, Mutex, RwLock};

pub const KEYSTORE_SERVICE: &str = "ai.monika.trading";
pub const LOCAL_ENGINE_API_KEY_NAME: &str = "local_engine_api_key";
pub const LOCAL_PG_PASSWORD_KEY_NAME: &str = "local_pg_password";
pub const MAX_KEY_LEN: usize = 128;
/// Windows Credential Manager caps CRED_MAX_CREDENTIAL_BLOB_SIZE at 2560 UTF-16LE bytes.
pub const MAX_VALUE_BYTES: usize = 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum KeystoreError {
    InvalidKey(String),
    InvalidValue(String),
    Backend(String),
}

impl fmt::Display for KeystoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidKey(msg) => write!(f, "Invalid keystore key: {msg}"),
            Self::InvalidValue(msg) => write!(f, "Invalid keystore value: {msg}"),
            Self::Backend(msg) => write!(f, "Keystore backend error: {msg}"),
        }
    }
}

impl std::error::Error for KeystoreError {}

pub trait KeystoreBackend: Send + Sync {
    fn get(&self, service: &str, key: &str) -> Result<Option<String>, KeystoreError>;
    fn set(&self, service: &str, key: &str, value: &str) -> Result<(), KeystoreError>;
    fn delete(&self, service: &str, key: &str) -> Result<(), KeystoreError>;
}

#[cfg(any(target_os = "android", target_os = "ios"))]
static MOBILE_KEYSTORE_BACKEND: OnceLock<Arc<dyn KeystoreBackend>> = OnceLock::new();

/// Register the hardware-backed mobile keystore backend (Android Keystore AES-256-GCM)
/// during Tauri mobile plugin setup. Fails closed until registered.
#[cfg(any(target_os = "android", target_os = "ios"))]
pub fn register_mobile_keystore_backend(backend: Arc<dyn KeystoreBackend>) {
    let _ = MOBILE_KEYSTORE_BACKEND.set(backend);
}

#[derive(Debug, Default)]
pub struct OsKeystoreBackend;

impl KeystoreBackend for OsKeystoreBackend {
    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    fn get(&self, service: &str, key: &str) -> Result<Option<String>, KeystoreError> {
        let entry = keyring::Entry::new(service, key)
            .map_err(|err| KeystoreError::Backend(err.to_string()))?;
        match entry.get_password() {
            Ok(secret) => Ok(Some(secret)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(err) => Err(KeystoreError::Backend(err.to_string())),
        }
    }

    #[cfg(any(target_os = "android", target_os = "ios"))]
    fn get(&self, service: &str, key: &str) -> Result<Option<String>, KeystoreError> {
        let backend = MOBILE_KEYSTORE_BACKEND.get().ok_or_else(|| {
            KeystoreError::Backend(
                "Mobile native keystore requires mobile bridge initialization".to_string(),
            )
        })?;
        backend.get(service, key)
    }

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    fn set(&self, service: &str, key: &str, value: &str) -> Result<(), KeystoreError> {
        let entry = keyring::Entry::new(service, key)
            .map_err(|err| KeystoreError::Backend(err.to_string()))?;
        entry
            .set_password(value)
            .map_err(|err| KeystoreError::Backend(err.to_string()))
    }

    #[cfg(any(target_os = "android", target_os = "ios"))]
    fn set(&self, service: &str, key: &str, value: &str) -> Result<(), KeystoreError> {
        let backend = MOBILE_KEYSTORE_BACKEND.get().ok_or_else(|| {
            KeystoreError::Backend(
                "Mobile native keystore requires mobile bridge initialization".to_string(),
            )
        })?;
        backend.set(service, key, value)
    }

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    fn delete(&self, service: &str, key: &str) -> Result<(), KeystoreError> {
        let entry = keyring::Entry::new(service, key)
            .map_err(|err| KeystoreError::Backend(err.to_string()))?;
        match entry.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(err) => Err(KeystoreError::Backend(err.to_string())),
        }
    }

    #[cfg(any(target_os = "android", target_os = "ios"))]
    fn delete(&self, service: &str, key: &str) -> Result<(), KeystoreError> {
        let backend = MOBILE_KEYSTORE_BACKEND.get().ok_or_else(|| {
            KeystoreError::Backend(
                "Mobile native keystore requires mobile bridge initialization".to_string(),
            )
        })?;
        backend.delete(service, key)
    }
}

/// Thread-safe in-memory backend for isolated unit tests.
#[derive(Default)]
pub struct InMemoryKeystoreBackend {
    entries: RwLock<HashMap<(String, String), String>>,
}

impl fmt::Debug for InMemoryKeystoreBackend {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let count = self.entries.read().map(|guard| guard.len()).unwrap_or(0);
        f.debug_struct("InMemoryKeystoreBackend")
            .field("entry_count", &count)
            .finish()
    }
}

impl KeystoreBackend for InMemoryKeystoreBackend {
    fn get(&self, service: &str, key: &str) -> Result<Option<String>, KeystoreError> {
        let guard = self
            .entries
            .read()
            .map_err(|_| KeystoreError::Backend("In-memory keystore lock poisoned".to_string()))?;
        Ok(guard.get(&(service.to_string(), key.to_string())).cloned())
    }

    fn set(&self, service: &str, key: &str, value: &str) -> Result<(), KeystoreError> {
        let mut guard = self
            .entries
            .write()
            .map_err(|_| KeystoreError::Backend("In-memory keystore lock poisoned".to_string()))?;
        guard.insert((service.to_string(), key.to_string()), value.to_string());
        Ok(())
    }

    fn delete(&self, service: &str, key: &str) -> Result<(), KeystoreError> {
        let mut guard = self
            .entries
            .write()
            .map_err(|_| KeystoreError::Backend("In-memory keystore lock poisoned".to_string()))?;
        guard.remove(&(service.to_string(), key.to_string()));
        Ok(())
    }
}

pub fn validate_key(key: &str) -> Result<(), KeystoreError> {
    if key.is_empty() || key.len() > MAX_KEY_LEN {
        return Err(KeystoreError::InvalidKey(format!(
            "Key length must be between 1 and {MAX_KEY_LEN} bytes"
        )));
    }
    if key.contains("..") {
        return Err(KeystoreError::InvalidKey(
            "Key must not contain '..'".to_string(),
        ));
    }
    if !key
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b':' | b'-'))
    {
        return Err(KeystoreError::InvalidKey(
            "Key may contain only ASCII alphanumeric characters and . _ : -".to_string(),
        ));
    }
    Ok(())
}

pub fn validate_value(value: &str) -> Result<(), KeystoreError> {
    if value.is_empty() {
        return Err(KeystoreError::InvalidValue(
            "Value must not be empty".to_string(),
        ));
    }
    if value.len() > MAX_VALUE_BYTES {
        return Err(KeystoreError::InvalidValue(format!(
            "Value exceeds {MAX_VALUE_BYTES} UTF-8 byte Credential Manager ceiling"
        )));
    }
    Ok(())
}

pub struct KeystoreService {
    service_name: String,
    backend: Arc<dyn KeystoreBackend>,
    mint_lock: Mutex<()>,
}

impl fmt::Debug for KeystoreService {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("KeystoreService")
            .field("service_name", &self.service_name)
            .field("backend", &"<REDACTED>")
            .finish()
    }
}

impl KeystoreService {
    pub fn new(service_name: impl Into<String>, backend: Arc<dyn KeystoreBackend>) -> Self {
        Self {
            service_name: service_name.into(),
            backend,
            mint_lock: Mutex::new(()),
        }
    }

    pub fn os_default() -> Self {
        Self::new(KEYSTORE_SERVICE, Arc::new(OsKeystoreBackend))
    }

    pub fn in_memory() -> Self {
        Self::new(KEYSTORE_SERVICE, Arc::new(InMemoryKeystoreBackend::default()))
    }

    pub fn get(&self, key: &str) -> Result<Option<String>, KeystoreError> {
        validate_key(key)?;
        self.backend.get(&self.service_name, key)
    }

    pub fn set(&self, key: &str, value: &str) -> Result<(), KeystoreError> {
        validate_key(key)?;
        validate_value(value)?;
        let _guard = self
            .mint_lock
            .lock()
            .map_err(|_| KeystoreError::Backend("Keystore mint lock poisoned".to_string()))?;
        self.backend.set(&self.service_name, key, value)
    }

    pub fn delete(&self, key: &str) -> Result<(), KeystoreError> {
        validate_key(key)?;
        let _guard = self
            .mint_lock
            .lock()
            .map_err(|_| KeystoreError::Backend("Keystore mint lock poisoned".to_string()))?;
        self.backend.delete(&self.service_name, key)
    }

    /// Return an existing persisted secret or atomically generate a CSPRNG secret.
    pub fn get_or_create_secret(&self, key: &str, prefix: &str) -> Result<String, KeystoreError> {
        validate_key(key)?;
        let _guard = self
            .mint_lock
            .lock()
            .map_err(|_| KeystoreError::Backend("Keystore mint lock poisoned".to_string()))?;

        if let Some(existing) = self.backend.get(&self.service_name, key)? {
            if !existing.trim().is_empty() {
                return Ok(existing);
            }
        }

        let mut raw = [0u8; 32];
        getrandom::getrandom(&mut raw)
            .map_err(|err| KeystoreError::Backend(format!("CSPRNG failure: {err}")))?;
        let candidate = format!("{prefix}{}", URL_SAFE_NO_PAD.encode(raw));
        validate_value(&candidate)?;
        self.backend.set(&self.service_name, key, &candidate)?;
        Ok(candidate)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crud_and_idempotent_delete_succeed() {
        let ks = KeystoreService::in_memory();
        assert_eq!(ks.get("node_token:nd_123456789abc").unwrap(), None);

        ks.set("node_token:nd_123456789abc", "mkd_secret_token_value")
            .unwrap();
        assert_eq!(
            ks.get("node_token:nd_123456789abc").unwrap().as_deref(),
            Some("mkd_secret_token_value")
        );

        ks.delete("node_token:nd_123456789abc").unwrap();
        assert_eq!(ks.get("node_token:nd_123456789abc").unwrap(), None);
        // Deleting missing entry remains idempotent
        ks.delete("node_token:nd_123456789abc").unwrap();
    }

    #[test]
    fn get_or_create_secret_is_persistent_and_high_entropy() {
        let ks = KeystoreService::in_memory();
        let first = ks
            .get_or_create_secret(LOCAL_ENGINE_API_KEY_NAME, "mkl_")
            .unwrap();
        assert!(first.starts_with("mkl_"));
        assert!(first.len() >= 46);

        let second = ks
            .get_or_create_secret(LOCAL_ENGINE_API_KEY_NAME, "mkl_")
            .unwrap();
        assert_eq!(first, second);
    }

    #[test]
    fn invalid_keys_and_oversized_values_fail_closed() {
        let ks = KeystoreService::in_memory();
        for bad_key in ["", "../escape", "a/b", "a\\b", "bad key", "line\nbreak"] {
            assert!(matches!(
                ks.get(bad_key),
                Err(KeystoreError::InvalidKey(_))
            ));
            assert!(matches!(
                ks.set(bad_key, "val"),
                Err(KeystoreError::InvalidKey(_))
            ));
        }

        let too_long_key = "k".repeat(MAX_KEY_LEN + 1);
        assert!(matches!(
            ks.get(&too_long_key),
            Err(KeystoreError::InvalidKey(_))
        ));

        assert!(matches!(
            ks.set("valid_key", ""),
            Err(KeystoreError::InvalidValue(_))
        ));
        let oversized = "x".repeat(MAX_VALUE_BYTES + 1);
        assert!(matches!(
            ks.set("valid_key", &oversized),
            Err(KeystoreError::InvalidValue(_))
        ));
    }

    #[test]
    fn debug_representation_never_leaks_secrets() {
        let ks = KeystoreService::in_memory();
        ks.set("local_engine_api_key", "super_sensitive_api_secret_999")
            .unwrap();
        let formatted = format!("{ks:?}");
        assert!(!formatted.contains("super_sensitive_api_secret_999"));
        assert!(formatted.contains("<REDACTED>"));
    }
}
