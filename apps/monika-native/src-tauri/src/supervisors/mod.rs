//! Supervisor orchestrator managing `MONIKA_HOME`, tier/mode markers, `node_identity.json`,
//! PostgreSQL 16 portable, Python engine, and secure remote/LAN tunnels (S3-B).

pub mod engine_supervisor;
pub mod postgres_supervisor;
pub mod tunnel_supervisor;
pub mod vps_autostart;

use crate::commands::{AppBootstrapState, LocalEngineBootstrap};
use crate::diagnostics::append_launcher_log;
use crate::keystore::{
    KeystoreService, LOCAL_ENGINE_API_KEY_NAME, LOCAL_PG_PASSWORD_KEY_NAME,
};
use engine_supervisor::{
    resolve_python_executable, EngineRunConfig, EngineSnapshot, EngineStatusKind,
    EngineSupervisor, EngineTimingConfig, ENGINE_PORT_START, ENGINE_PORT_END,
};
use postgres_supervisor::{
    resolve_postgres_bin_dir, PostgresSnapshot, PostgresSupervisor, PG_PORT_END, PG_PORT_START,
};
use serde::{Deserialize, Serialize};
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};
use tokio::sync::Mutex as AsyncMutex;
use tunnel_supervisor::{TunnelSnapshot, TunnelSupervisor};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeploymentMode {
    Local,
    Vps,
    RemoteOnly,
}

impl DeploymentMode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Local => "local",
            Self::Vps => "vps",
            Self::RemoteOnly => "remote_only",
        }
    }

    pub fn parse_str(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "local" => Some(Self::Local),
            "vps" => Some(Self::Vps),
            "remote_only" => Some(Self::RemoteOnly),
            _ => None,
        }
    }

    pub fn resolve(paths: &MonikaHomePaths) -> Self {
        let env_val = std::env::var("MONIKA_DEPLOYMENT_MODE").ok();
        Self::resolve_with_env(paths, env_val.as_deref())
    }

    pub fn resolve_with_env(paths: &MonikaHomePaths, env_val: Option<&str>) -> Self {
        if let Some(raw) = env_val {
            if let Some(m) = Self::parse_str(raw) {
                return m;
            }
        }
        if let Ok(disk_val) = fs::read_to_string(paths.mode_marker_path()) {
            if let Some(m) = Self::parse_str(&disk_val) {
                return m;
            }
        }
        Self::Local
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InstallationTier {
    Trial,
    Full,
}

impl InstallationTier {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Trial => "trial",
            Self::Full => "full",
        }
    }

    pub fn parse_str(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "trial" => Some(Self::Trial),
            "full" => Some(Self::Full),
            _ => None,
        }
    }

    pub fn resolve(paths: &MonikaHomePaths) -> Self {
        let env_val = std::env::var("MONIKA_TIER").ok();
        Self::resolve_with_env(paths, env_val.as_deref())
    }

    pub fn resolve_with_env(paths: &MonikaHomePaths, env_val: Option<&str>) -> Self {
        if let Some(raw) = env_val {
            if let Some(t) = Self::parse_str(raw) {
                return t;
            }
        }
        if let Ok(disk_val) = fs::read_to_string(paths.tier_marker_path()) {
            if let Some(t) = Self::parse_str(&disk_val) {
                return t;
            }
        }
        Self::Trial
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MonikaHomePaths {
    base_dir: PathBuf,
}

impl MonikaHomePaths {
    pub fn from_base_dir(base_dir: PathBuf) -> Self {
        Self { base_dir }
    }

    pub fn resolve(override_home: Option<PathBuf>) -> Result<Self, String> {
        if let Some(dir) = override_home {
            return Ok(Self { base_dir: dir });
        }
        if let Some(env_home) = std::env::var_os("MONIKA_HOME") {
            let s = env_home.to_string_lossy().trim().to_string();
            if !s.is_empty() {
                return Ok(Self {
                    base_dir: PathBuf::from(s),
                });
            }
        }
        #[cfg(windows)]
        if let Some(local_app) = std::env::var_os("LOCALAPPDATA") {
            let base = PathBuf::from(local_app).join("Monika");
            return Ok(Self { base_dir: base });
        }
        #[cfg(not(windows))]
        {
            if let Some(xdg) = std::env::var_os("XDG_DATA_HOME") {
                let s = xdg.to_string_lossy().trim().to_string();
                if !s.is_empty() {
                    return Ok(Self {
                        base_dir: PathBuf::from(s).join("monika"),
                    });
                }
            }
            if let Some(home) = std::env::var_os("HOME") {
                return Ok(Self {
                    base_dir: PathBuf::from(home).join(".local").join("share").join("monika"),
                });
            }
        }
        Err("Unable to resolve MONIKA_HOME directory".to_string())
    }

    pub fn base_dir(&self) -> &Path {
        &self.base_dir
    }

    pub fn data_dir(&self) -> PathBuf {
        self.base_dir.join("data")
    }

    pub fn logs_dir(&self) -> PathBuf {
        self.base_dir.join("logs")
    }

    pub fn config_dir(&self) -> PathBuf {
        self.base_dir.join("config")
    }

    pub fn pgdata_dir(&self) -> PathBuf {
        self.data_dir().join("pgdata")
    }

    pub fn tls_dir(&self) -> PathBuf {
        self.data_dir().join("tls")
    }

    pub fn node_identity_path(&self) -> PathBuf {
        self.data_dir().join("node_identity.json")
    }

    pub fn tier_marker_path(&self) -> PathBuf {
        self.base_dir.join(".monika_tier")
    }

    pub fn mode_marker_path(&self) -> PathBuf {
        self.base_dir.join(".monika_mode")
    }

    pub fn ensure_layout(&self) -> std::io::Result<()> {
        fs::create_dir_all(self.data_dir())?;
        fs::create_dir_all(self.logs_dir())?;
        fs::create_dir_all(self.config_dir())?;
        fs::create_dir_all(self.tls_dir())?;
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodeIdentity {
    pub node_id: String,
    pub node_tag: String,
    pub label: String,
    pub deployment_mode: String,
    pub created_at: String,
}

fn is_valid_node_id(candidate: &str) -> bool {
    let bytes = candidate.as_bytes();
    bytes.len() == 15
        && bytes.starts_with(b"nd_")
        && bytes[3..].iter().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn utc_iso8601_now() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let days = (secs / 86_400) as i64;
    let sod = secs % 86_400;
    let hour = sod / 3_600;
    let min = (sod % 3_600) / 60;
    let sec = sod % 60;

    // Howard Hinnant civil_from_days algorithm (UTC proleptic Gregorian)
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = y + if m <= 2 { 1 } else { 0 };

    format!("{year:04}-{m:02}-{d:02}T{hour:02}:{min:02}:{sec:02}+00:00")
}

fn default_node_label(mode: DeploymentMode) -> String {
    let host = std::env::var("COMPUTERNAME")
        .or_else(|_| std::env::var("HOSTNAME"))
        .unwrap_or_default();
    let trimmed = host.trim();
    if !trimmed.is_empty() {
        return trimmed.chars().take(24).collect();
    }
    if mode == DeploymentMode::Vps {
        "VPS Node".to_string()
    } else {
        "Local Node".to_string()
    }
}

/// Atomically load or generate `MONIKA_HOME/data/node_identity.json` with 100% Python parity.
pub fn load_or_create_node_identity(
    paths: &MonikaHomePaths,
    mode: DeploymentMode,
) -> Result<NodeIdentity, String> {
    static IDENTITY_LOCK: std::sync::OnceLock<std::sync::Mutex<()>> = std::sync::OnceLock::new();
    let _guard = IDENTITY_LOCK
        .get_or_init(|| std::sync::Mutex::new(()))
        .lock()
        .map_err(|_| "Node identity lock poisoned".to_string())?;

    let id_path = paths.node_identity_path();
    if let Ok(raw) = fs::read_to_string(&id_path) {
        if let Ok(parsed) = serde_json::from_str::<NodeIdentity>(&raw) {
            if is_valid_node_id(&parsed.node_id) {
                return Ok(parsed);
            }
        }
    }

    let mut rand_bytes = [0u8; 6];
    getrandom::getrandom(&mut rand_bytes).map_err(|err| format!("CSPRNG error: {err}"))?;
    let hex_suffix: String = rand_bytes.iter().map(|b| format!("{b:02x}")).collect();
    let node_id = format!("nd_{hex_suffix}");
    let node_tag = hex_suffix[..4].to_string();
    let identity = NodeIdentity {
        node_id,
        node_tag,
        label: default_node_label(mode),
        deployment_mode: mode.as_str().to_string(),
        created_at: utc_iso8601_now(),
    };

    if let Some(parent) = id_path.parent() {
        fs::create_dir_all(parent).map_err(|err| err.to_string())?;
    }
    let json = serde_json::to_string_pretty(&identity).map_err(|err| err.to_string())?;
    let tmp_path = id_path.with_extension(format!("json.{}.{hex_suffix}.tmp", std::process::id()));
    fs::write(&tmp_path, json).map_err(|err| err.to_string())?;
    fs::rename(&tmp_path, &id_path).map_err(|err| err.to_string())?;
    Ok(identity)
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SupervisorStatusSnapshot {
    pub monika_home: String,
    pub deployment_mode: DeploymentMode,
    pub installation_tier: InstallationTier,
    pub node_id: Option<String>,
    pub engine: EngineSnapshot,
    pub postgres: PostgresSnapshot,
    pub tunnel: TunnelSnapshot,
    pub last_error: Option<String>,
}

pub type StatusObserver = Arc<dyn Fn(SupervisorStatusSnapshot) + Send + Sync>;

pub struct AppSupervisors {
    paths: MonikaHomePaths,
    exe_dir: Option<PathBuf>,
    repo_hint: Option<PathBuf>,
    keystore: Arc<KeystoreService>,
    bootstrap_state: Arc<AppBootstrapState>,
    engine: Arc<EngineSupervisor>,
    postgres: Arc<PostgresSupervisor>,
    tunnel: Arc<TunnelSupervisor>,
    lifecycle_lock: AsyncMutex<()>,
    node_id: Arc<RwLock<Option<String>>>,
    last_error: Arc<RwLock<Option<String>>>,
    active_auth: Arc<RwLock<Option<(String, String)>>>,
    status_observer: Arc<RwLock<Option<StatusObserver>>>,
}

impl fmt::Debug for AppSupervisors {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("AppSupervisors")
            .field("snapshot", &self.status_snapshot())
            .finish()
    }
}

impl AppSupervisors {
    pub fn new(
        paths: MonikaHomePaths,
        exe_dir: Option<PathBuf>,
        repo_hint: Option<PathBuf>,
        keystore: Arc<KeystoreService>,
        bootstrap_state: Arc<AppBootstrapState>,
        engine_timing: EngineTimingConfig,
    ) -> Self {
        Self {
            paths,
            exe_dir,
            repo_hint,
            keystore,
            bootstrap_state,
            engine: Arc::new(EngineSupervisor::new(engine_timing)),
            postgres: Arc::new(PostgresSupervisor::os_default()),
            tunnel: Arc::new(TunnelSupervisor::new()),
            lifecycle_lock: AsyncMutex::new(()),
            node_id: Arc::new(RwLock::new(None)),
            last_error: Arc::new(RwLock::new(None)),
            active_auth: Arc::new(RwLock::new(None)),
            status_observer: Arc::new(RwLock::new(None)),
        }
    }

    pub fn paths(&self) -> &MonikaHomePaths {
        &self.paths
    }

    pub fn set_status_observer(self: &Arc<Self>, observer: StatusObserver) {
        if let Ok(mut guard) = self.status_observer.write() {
            *guard = Some(observer);
        }
        let weak_sup = Arc::downgrade(self);
        self.engine.set_state_listener(Arc::new(move |eng_snap| {
            let Some(sup) = weak_sup.upgrade() else {
                return;
            };
            match eng_snap.status {
                EngineStatusKind::Running => {
                    if let Some(port) = eng_snap.port {
                        let auth = sup.active_auth.read().ok().and_then(|g| g.clone());
                        if let Some((local_api_key, node_id)) = auth {
                            sup.bootstrap_state.set(Some(LocalEngineBootstrap {
                                base_url: format!("http://127.0.0.1:{port}"),
                                local_api_key,
                                node_id,
                            }));
                        }
                    }
                }
                EngineStatusKind::Stopped | EngineStatusKind::FailedCircuitOpen => {
                    sup.bootstrap_state.set(None);
                }
                EngineStatusKind::Starting | EngineStatusKind::DegradedRestarting => {}
            }
            if let Some(err) = eng_snap.last_error.as_ref() {
                append_launcher_log(
                    &sup.paths.logs_dir(),
                    "WARN",
                    &format!("Engine state {:?}: {err}", eng_snap.status),
                );
            }
            sup.notify_status_observer();
        }));
    }

    fn notify_status_observer(&self) {
        let snap = self.status_snapshot();
        if let Ok(guard) = self.status_observer.read() {
            if let Some(cb) = guard.as_ref() {
                cb(snap);
            }
        }
    }

    fn set_last_error(&self, err: Option<String>) {
        if let Ok(mut guard) = self.last_error.write() {
            *guard = err;
        }
        self.notify_status_observer();
    }

    pub fn status_snapshot(&self) -> SupervisorStatusSnapshot {
        SupervisorStatusSnapshot {
            monika_home: self.paths.base_dir().display().to_string(),
            deployment_mode: DeploymentMode::resolve(&self.paths),
            installation_tier: InstallationTier::resolve(&self.paths),
            node_id: self.node_id.read().ok().and_then(|g| g.clone()),
            engine: self.engine.snapshot(),
            postgres: self.postgres.snapshot(),
            tunnel: self.tunnel.snapshot(),
            last_error: self.last_error.read().ok().and_then(|g| g.clone()),
        }
    }

    pub async fn start_all(&self) -> Result<(), String> {
        let _guard = self.lifecycle_lock.lock().await;
        self.start_all_locked().await
    }

    async fn start_all_locked(&self) -> Result<(), String> {
        self.set_last_error(None);
        let logs_dir = self.paths.logs_dir();

        let mode = DeploymentMode::resolve(&self.paths);
        let tier = InstallationTier::resolve(&self.paths);
        append_launcher_log(
            &logs_dir,
            "INFO",
            &format!(
                "Supervisor start_all: mode={} tier={} monika_home={}",
                mode.as_str(),
                tier.as_str(),
                self.paths.base_dir().display()
            ),
        );

        if mode == DeploymentMode::RemoteOnly {
            self.bootstrap_state.set(None);
            self.notify_status_observer();
            return Ok(());
        }

        if let Err(err) = self.paths.ensure_layout() {
            let msg = format!("Failed creating MONIKA_HOME layout: {err}");
            append_launcher_log(&logs_dir, "ERROR", &msg);
            self.set_last_error(Some(msg.clone()));
            return Err(msg);
        }

        let identity = match load_or_create_node_identity(&self.paths, mode) {
            Ok(id) => id,
            Err(err) => {
                append_launcher_log(&logs_dir, "ERROR", &err);
                self.set_last_error(Some(err.clone()));
                return Err(err);
            }
        };
        if let Ok(mut guard) = self.node_id.write() {
            *guard = Some(identity.node_id.clone());
        }

        let local_api_key = match self
            .keystore
            .get_or_create_secret(LOCAL_ENGINE_API_KEY_NAME, "mkl_")
        {
            Ok(key) => key,
            Err(err) => {
                let msg = err.to_string();
                append_launcher_log(&logs_dir, "ERROR", &msg);
                self.set_last_error(Some(msg.clone()));
                return Err(msg);
            }
        };
        if let Ok(mut guard) = self.active_auth.write() {
            *guard = Some((local_api_key.clone(), identity.node_id.clone()));
        }

        let database_url = match tier {
            InstallationTier::Trial => {
                self.postgres.mark_disabled_trial();
                self.notify_status_observer();
                None
            }
            InstallationTier::Full => {
                let pg_pw = match self
                    .keystore
                    .get_or_create_secret(LOCAL_PG_PASSWORD_KEY_NAME, "pg_")
                {
                    Ok(pw) => pw,
                    Err(err) => {
                        let msg = err.to_string();
                        append_launcher_log(&logs_dir, "ERROR", &msg);
                        self.set_last_error(Some(msg.clone()));
                        return Err(msg);
                    }
                };
                let pg_bin_override = std::env::var("MONIKA_PG_BIN_DIR").ok();
                let pg_bin = match resolve_postgres_bin_dir(
                    self.exe_dir.as_deref(),
                    pg_bin_override.as_deref(),
                ) {
                    Ok(dir) => dir,
                    Err(err) => {
                        let msg = err.to_string();
                        append_launcher_log(&logs_dir, "ERROR", &msg);
                        self.set_last_error(Some(msg.clone()));
                        return Err(msg);
                    }
                };
                self.notify_status_observer();
                let pg_sup = Arc::clone(&self.postgres);
                let pgdata_dir = self.paths.pgdata_dir();
                let pg_logs_dir = logs_dir.clone();
                let pg_res = tokio::task::spawn_blocking(move || {
                    pg_sup.start(
                        &pg_bin,
                        &pgdata_dir,
                        &pg_logs_dir,
                        &pg_pw,
                        (PG_PORT_START, PG_PORT_END),
                    )
                })
                .await
                .map_err(|err| format!("PostgreSQL supervisor task panicked: {err}"));
                match pg_res {
                    Ok(Ok((pg_port, url))) => {
                        append_launcher_log(
                            &logs_dir,
                            "INFO",
                            &format!("PostgreSQL 16 ready on 127.0.0.1:{pg_port}"),
                        );
                        self.notify_status_observer();
                        Some(url)
                    }
                    Ok(Err(err)) => {
                        let msg = err.to_string();
                        append_launcher_log(&logs_dir, "ERROR", &msg);
                        self.set_last_error(Some(msg.clone()));
                        return Err(msg);
                    }
                    Err(msg) => {
                        append_launcher_log(&logs_dir, "ERROR", &msg);
                        self.set_last_error(Some(msg.clone()));
                        return Err(msg);
                    }
                }
            }
        };

        let ts_status = tunnel_supervisor::probe_tailscale();
        let extra_bind_hosts = if ts_status.connected {
            ts_status.ip.clone()
        } else {
            None
        };

        let py_override = std::env::var("MONIKA_PYTHON_EXE").ok();
        let python_exe = match resolve_python_executable(
            self.exe_dir.as_deref(),
            py_override.as_deref(),
            self.repo_hint.as_deref(),
        ) {
            Ok(p) => p,
            Err(err) => {
                let msg = err.to_string();
                append_launcher_log(&logs_dir, "ERROR", &msg);
                self.set_last_error(Some(msg.clone()));
                return Err(msg);
            }
        };

        let engine_cfg = EngineRunConfig {
            python_exe,
            monika_home: self.paths.base_dir().to_path_buf(),
            logs_dir: logs_dir.clone(),
            local_api_key: local_api_key.clone(),
            node_id: identity.node_id.clone(),
            tier: tier.as_str().to_string(),
            deployment_mode: mode.as_str().to_string(),
            database_url,
            extra_bind_hosts,
            port_range: (ENGINE_PORT_START, ENGINE_PORT_END),
        };

        let engine_port = match self.engine.start_with_config(engine_cfg).await {
            Ok(port) => port,
            Err(err) => {
                let msg = err.to_string();
                append_launcher_log(&logs_dir, "ERROR", &msg);
                self.set_last_error(Some(msg.clone()));
                return Err(msg);
            }
        };

        append_launcher_log(
            &logs_dir,
            "INFO",
            &format!("Monika Engine ready on http://127.0.0.1:{engine_port}"),
        );
        self.bootstrap_state.set(Some(LocalEngineBootstrap {
            base_url: format!("http://127.0.0.1:{engine_port}"),
            local_api_key,
            node_id: identity.node_id.clone(),
        }));
        self.notify_status_observer();

        let cf_token = self
            .keystore
            .get("cloudflare_tunnel_token")
            .ok()
            .flatten()
            .or_else(|| std::env::var("CLOUDFLARE_TUNNEL_TOKEN").ok());
        self.tunnel
            .start_from_state(
                &self.paths.tls_dir(),
                engine_port,
                &identity.node_id,
                cf_token.as_deref(),
            )
            .await;
        self.notify_status_observer();

        Ok(())
    }

    pub async fn restart_all(&self) -> Result<(), String> {
        let _guard = self.lifecycle_lock.lock().await;
        self.graceful_stop_all_locked().await;
        self.start_all_locked().await
    }

    /// Deterministic G39 teardown order: Engine (graceful <=10s) -> Tunnel -> PostgreSQL (`pg_ctl stop -m fast`).
    pub async fn graceful_stop_all(&self) {
        let _guard = self.lifecycle_lock.lock().await;
        self.graceful_stop_all_locked().await;
    }

    async fn graceful_stop_all_locked(&self) {
        let logs_dir = self.paths.logs_dir();
        append_launcher_log(&logs_dir, "INFO", "Supervisor graceful_stop_all invoked");
        self.engine.graceful_stop().await;
        self.tunnel.stop().await;
        let pg_sup = Arc::clone(&self.postgres);
        let _ = tokio::task::spawn_blocking(move || pg_sup.stop()).await;
        self.bootstrap_state.set(None);
        self.notify_status_observer();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn node_identity_creation_is_atomic_valid_and_idempotent() {
        let tmp = tempfile::tempdir().unwrap();
        let paths = MonikaHomePaths::from_base_dir(tmp.path().to_path_buf());
        paths.ensure_layout().unwrap();

        let id1 = load_or_create_node_identity(&paths, DeploymentMode::Local).unwrap();
        assert!(is_valid_node_id(&id1.node_id));
        assert_eq!(id1.node_tag, &id1.node_id[3..7]);
        assert_eq!(id1.deployment_mode, "local");

        let id2 = load_or_create_node_identity(&paths, DeploymentMode::Vps).unwrap();
        assert_eq!(id1, id2);
    }

    #[test]
    fn tier_and_mode_markers_resolve_from_disk_markers() {
        let tmp = tempfile::tempdir().unwrap();
        let paths = MonikaHomePaths::from_base_dir(tmp.path().to_path_buf());
        paths.ensure_layout().unwrap();

        assert_eq!(
            DeploymentMode::resolve_with_env(&paths, None),
            DeploymentMode::Local
        );
        assert_eq!(
            InstallationTier::resolve_with_env(&paths, None),
            InstallationTier::Trial
        );

        fs::write(paths.mode_marker_path(), "remote_only\n").unwrap();
        fs::write(paths.tier_marker_path(), "full\n").unwrap();
        assert_eq!(
            DeploymentMode::resolve_with_env(&paths, None),
            DeploymentMode::RemoteOnly
        );
        assert_eq!(
            InstallationTier::resolve_with_env(&paths, None),
            InstallationTier::Full
        );
        assert_eq!(
            DeploymentMode::resolve_with_env(&paths, Some("vps")),
            DeploymentMode::Vps
        );
    }

    #[tokio::test]
    async fn remote_only_mode_spawns_zero_child_processes_and_returns_none_bootstrap() {
        let tmp = tempfile::tempdir().unwrap();
        let paths = MonikaHomePaths::from_base_dir(tmp.path().to_path_buf());
        paths.ensure_layout().unwrap();
        fs::write(paths.mode_marker_path(), "remote_only").unwrap();

        let ks = Arc::new(KeystoreService::in_memory());
        let boot = Arc::new(AppBootstrapState::default());
        boot.set(Some(LocalEngineBootstrap {
            base_url: "http://127.0.0.1:8000".to_string(),
            local_api_key: "stale".to_string(),
            node_id: "nd_000000000000".to_string(),
        }));

        let sup = AppSupervisors::new(
            paths,
            None,
            None,
            ks,
            boot.clone(),
            EngineTimingConfig::default(),
        );
        sup.start_all().await.unwrap();
        assert_eq!(boot.get(), None);
        let snap = sup.status_snapshot();
        assert_eq!(snap.deployment_mode, DeploymentMode::RemoteOnly);
        assert_eq!(snap.engine.status, engine_supervisor::EngineStatusKind::Stopped);
        assert_eq!(snap.postgres.status, postgres_supervisor::PostgresStatusKind::Stopped);
    }
}
