//! Tauri IPC commands matching `frontend/src/lib/nativeBridge.ts` verbatim,
//! plus desktop supervisor & Windows VPS administration commands (S3-A, S3-B).

use crate::keystore::KeystoreService;
use crate::mobile::remote_bridge::{
    build_local_notification, parse_pairing_qr_uri, probe_endpoints_failover,
    FailoverProbeResult, MobileBridgeRuntime, NetworkPreference, ParsedPairingQr,
    SessionLockSnapshot, DEFAULT_FAILOVER_TIMEOUT_MS,
};
use crate::pinned_transport::{execute_pinned_fetch, PinnedFetchRequest, PinnedFetchResponse};
use crate::pinned_ws::PinnedWsManager;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, RwLock};
use tauri::{AppHandle, Runtime, State};
use tauri_plugin_notification::NotificationExt;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
use crate::supervisors::{vps_autostart, AppSupervisors, SupervisorStatusSnapshot};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct LocalEngineBootstrap {
    pub base_url: String,
    pub local_api_key: String,
    pub node_id: String,
}

#[derive(Debug, Default)]
pub struct AppBootstrapState {
    local_engine: RwLock<Option<LocalEngineBootstrap>>,
}

impl AppBootstrapState {
    pub fn get(&self) -> Option<LocalEngineBootstrap> {
        self.local_engine
            .read()
            .ok()
            .and_then(|guard| guard.clone())
    }

    pub fn set(&self, next: Option<LocalEngineBootstrap>) {
        if let Ok(mut guard) = self.local_engine.write() {
            *guard = next;
        }
    }
}

#[tauri::command]
pub fn keystore_get(
    keystore: State<'_, Arc<KeystoreService>>,
    key: String,
) -> Result<Option<String>, String> {
    keystore.get(&key).map_err(|err| err.to_string())
}

#[tauri::command]
pub fn keystore_set(
    keystore: State<'_, Arc<KeystoreService>>,
    key: String,
    value: String,
) -> Result<(), String> {
    keystore.set(&key, &value).map_err(|err| err.to_string())
}

#[tauri::command]
pub fn keystore_delete(
    keystore: State<'_, Arc<KeystoreService>>,
    key: String,
) -> Result<(), String> {
    keystore.delete(&key).map_err(|err| err.to_string())
}

#[tauri::command]
pub fn get_local_engine_bootstrap(
    bootstrap: State<'_, Arc<AppBootstrapState>>,
) -> Result<Option<LocalEngineBootstrap>, String> {
    Ok(bootstrap.get())
}

#[tauri::command]
pub async fn pinned_fetch(
    url: String,
    method: Option<String>,
    headers: Option<HashMap<String, String>>,
    body: Option<String>,
    body_base64: Option<String>,
    cert_pin_sha256: Option<String>,
) -> Result<PinnedFetchResponse, String> {
    let req = PinnedFetchRequest {
        url,
        method: method.unwrap_or_else(|| "GET".to_string()),
        headers: headers.unwrap_or_default(),
        body,
        body_base64,
        cert_pin_sha256,
    };
    execute_pinned_fetch(req)
        .await
        .map_err(|err| err.to_string())
}

#[tauri::command]
pub async fn pinned_ws_connect<R: Runtime>(
    app: AppHandle<R>,
    ws_manager: State<'_, Arc<PinnedWsManager>>,
    url: String,
    cert_pin_sha256: Option<String>,
) -> Result<u64, String> {
    ws_manager.connect(app, url, cert_pin_sha256).await
}

#[tauri::command]
pub async fn pinned_ws_send(
    ws_manager: State<'_, Arc<PinnedWsManager>>,
    id: u64,
    data: String,
) -> Result<(), String> {
    ws_manager.send_text(id, data).await
}

#[tauri::command]
pub async fn pinned_ws_close(
    ws_manager: State<'_, Arc<PinnedWsManager>>,
    id: u64,
) -> Result<(), String> {
    ws_manager.close(id).await
}

#[tauri::command]
pub fn share_or_save_file(
    mobile_runtime: State<'_, Arc<MobileBridgeRuntime>>,
    filename: String,
    mime_type: String,
    content: String,
) -> Result<(), String> {
    mobile_runtime
        .share_file(&filename, &mime_type, &content)
        .map_err(|err| err.to_string())
}

#[tauri::command]
pub fn mobile_parse_pairing_qr(raw_uri: String) -> Result<ParsedPairingQr, String> {
    parse_pairing_qr_uri(&raw_uri).map_err(|err| err.to_string())
}

#[tauri::command]
pub async fn mobile_probe_failover(
    endpoints: Vec<String>,
    cert_pin_sha256: Option<String>,
    network_preference: Option<String>,
    timeout_ms: Option<u64>,
) -> Result<FailoverProbeResult, String> {
    let pref = NetworkPreference::parse_opt(network_preference.as_deref());
    probe_endpoints_failover(
        &endpoints,
        cert_pin_sha256.as_deref(),
        pref,
        timeout_ms.unwrap_or(DEFAULT_FAILOVER_TIMEOUT_MS),
    )
    .await
    .map_err(|err| err.to_string())
}

#[tauri::command]
pub fn mobile_check_session_lock(
    mobile_runtime: State<'_, Arc<MobileBridgeRuntime>>,
) -> Result<SessionLockSnapshot, String> {
    mobile_runtime
        .check_session_lock()
        .map_err(|err| err.to_string())
}

#[tauri::command]
pub fn mobile_lock_session(
    mobile_runtime: State<'_, Arc<MobileBridgeRuntime>>,
) -> Result<SessionLockSnapshot, String> {
    mobile_runtime.lock_session().map_err(|err| err.to_string())
}

#[tauri::command]
pub fn mobile_unlock_session(
    mobile_runtime: State<'_, Arc<MobileBridgeRuntime>>,
    verified: bool,
) -> Result<SessionLockSnapshot, String> {
    mobile_runtime
        .unlock_session(verified)
        .map_err(|err| err.to_string())
}

#[tauri::command]
pub fn mobile_send_local_notification<R: Runtime>(
    app: AppHandle<R>,
    channel_id: String,
    title: String,
    body: String,
) -> Result<(), String> {
    let payload =
        build_local_notification(&channel_id, &title, &body).map_err(|err| err.to_string())?;
    app.notification()
        .builder()
        .channel_id(&payload.channel_id)
        .title(&payload.title)
        .body(&payload.body)
        .show()
        .map_err(|err| err.to_string())
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[tauri::command]
pub fn get_supervisor_status(
    supervisors: State<'_, Arc<AppSupervisors>>,
) -> Result<SupervisorStatusSnapshot, String> {
    Ok(supervisors.status_snapshot())
}

/// Gracefully stop Engine -> Tunnel -> Postgres prior to applying an in-place updater package (G39).
#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[tauri::command]
pub async fn prepare_for_update(
    supervisors: State<'_, Arc<AppSupervisors>>,
) -> Result<(), String> {
    supervisors.graceful_stop_all().await;
    Ok(())
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[tauri::command]
pub async fn restart_local_supervisors(
    supervisors: State<'_, Arc<AppSupervisors>>,
) -> Result<SupervisorStatusSnapshot, String> {
    supervisors.restart_all().await?;
    Ok(supervisors.status_snapshot())
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[tauri::command]
pub fn open_logs_dir<R: Runtime>(
    app: AppHandle<R>,
    supervisors: State<'_, Arc<AppSupervisors>>,
) -> Result<String, String> {
    use tauri_plugin_opener::OpenerExt;

    let logs_dir = supervisors.paths().logs_dir();
    let _ = std::fs::create_dir_all(&logs_dir);
    let path_str = logs_dir.display().to_string();
    app.opener()
        .open_path(&path_str, None::<&str>)
        .map_err(|err| format!("Failed opening logs directory: {err}"))?;
    Ok(path_str)
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[tauri::command]
pub fn configure_vps_autostart(highest_privilege: bool) -> Result<Vec<String>, String> {
    let exe_path = std::env::current_exe().map_err(|err| err.to_string())?;
    vps_autostart::install_session1_autostart(&exe_path, highest_privilege)
        .map_err(|err| err.to_string())
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[tauri::command]
pub fn ensure_private_lan_firewall(port: Option<u16>) -> Result<Vec<String>, String> {
    vps_autostart::ensure_private_lan_firewall_rule(port.unwrap_or(8443))
        .map_err(|err| err.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_engine_bootstrap_serializes_with_exact_camel_case_keys() {
        let state = AppBootstrapState::default();
        assert_eq!(state.get(), None);

        state.set(Some(LocalEngineBootstrap {
            base_url: "http://127.0.0.1:8000".to_string(),
            local_api_key: "mkl_abc".to_string(),
            node_id: "nd_0123456789ab".to_string(),
        }));

        let val = state.get().unwrap();
        let json = serde_json::to_value(&val).unwrap();
        assert_eq!(json["baseUrl"], "http://127.0.0.1:8000");
        assert_eq!(json["localApiKey"], "mkl_abc");
        assert_eq!(json["nodeId"], "nd_0123456789ab");
    }
}
