//! Python engine process supervisor: port auto-fallback `8000..8099`, Windows Job Object
//! lifetime binding, bounded exponential restarts (5x/5m), and graceful shutdown (G17, G29, G39).

use reqwest::Client;
use serde::Serialize;
use std::collections::VecDeque;
use std::fmt;
use std::fs::OpenOptions;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};
use tokio::process::{Child, Command};
use tokio::sync::{Mutex as AsyncMutex, Notify};

pub const ENGINE_PORT_START: u16 = 8000;
pub const ENGINE_PORT_END: u16 = 8099;
pub const DEFAULT_MAX_RESTARTS: usize = 5;
pub const DEFAULT_RESTART_WINDOW_SECS: u64 = 300;
pub const DEFAULT_READY_TIMEOUT_SECS: u64 = 180;
pub const DEFAULT_GRACEFUL_STOP_TIMEOUT_SECS: u64 = 10;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EngineStatusKind {
    Stopped,
    Starting,
    Running,
    DegradedRestarting,
    FailedCircuitOpen,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct EngineSnapshot {
    pub status: EngineStatusKind,
    pub port: Option<u16>,
    pub pid: Option<u32>,
    pub restart_count_in_window: usize,
    pub last_error: Option<String>,
}

impl Default for EngineSnapshot {
    fn default() -> Self {
        Self {
            status: EngineStatusKind::Stopped,
            port: None,
            pid: None,
            restart_count_in_window: 0,
            last_error: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct EngineTimingConfig {
    pub ready_timeout: Duration,
    pub poll_interval: Duration,
    pub graceful_stop_timeout: Duration,
    pub restart_window: Duration,
    pub max_restarts: usize,
    pub base_backoff: Duration,
}

impl Default for EngineTimingConfig {
    fn default() -> Self {
        Self {
            ready_timeout: Duration::from_secs(DEFAULT_READY_TIMEOUT_SECS),
            poll_interval: Duration::from_millis(250),
            graceful_stop_timeout: Duration::from_secs(DEFAULT_GRACEFUL_STOP_TIMEOUT_SECS),
            restart_window: Duration::from_secs(DEFAULT_RESTART_WINDOW_SECS),
            max_restarts: DEFAULT_MAX_RESTARTS,
            base_backoff: Duration::from_secs(1),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EngineError {
    NoFreePort(String),
    PythonNotFound(String),
    SpawnFailed(String),
    StartupTimeout(String),
    ExitedBeforeReady(String),
}

impl fmt::Display for EngineError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NoFreePort(msg) => write!(f, "No free loopback port available: {msg}"),
            Self::PythonNotFound(msg) => write!(f, "Python runtime not found: {msg}"),
            Self::SpawnFailed(msg) => write!(f, "Failed to spawn Monika engine: {msg}"),
            Self::StartupTimeout(msg) => write!(f, "Monika engine readiness timeout: {msg}"),
            Self::ExitedBeforeReady(msg) => {
                write!(f, "Monika engine exited before becoming ready: {msg}")
            }
        }
    }
}

impl std::error::Error for EngineError {}

/// Scan loopback range `start..=end` and return the first bindable port.
pub fn allocate_free_loopback_port(start: u16, end: u16) -> Result<u16, EngineError> {
    if start == 0 || start > end {
        return Err(EngineError::NoFreePort(format!(
            "Invalid port range {start}..={end}"
        )));
    }
    for port in start..=end {
        if let Ok(listener) = TcpListener::bind(("127.0.0.1", port)) {
            drop(listener);
            return Ok(port);
        }
    }
    Err(EngineError::NoFreePort(format!(
        "All ports in 127.0.0.1:{start}..={end} are in use"
    )))
}

/// Resolve Python interpreter (`MONIKA_PYTHON_EXE` -> bundled `runtime/python` -> dev `venv`).
pub fn resolve_python_executable(
    exe_dir: Option<&Path>,
    env_override: Option<&str>,
    repo_hint: Option<&Path>,
) -> Result<PathBuf, EngineError> {
    if let Some(raw) = env_override.map(str::trim).filter(|s| !s.is_empty()) {
        let p = PathBuf::from(raw);
        if p.is_file() {
            return Ok(p);
        }
        return Err(EngineError::PythonNotFound(format!(
            "MONIKA_PYTHON_EXE points to missing file: {}",
            p.display()
        )));
    }

    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(dir) = exe_dir {
        #[cfg(windows)]
        candidates.push(dir.join("runtime").join("python").join("python.exe"));
        #[cfg(not(windows))]
        candidates.push(dir.join("runtime").join("python").join("bin").join("python3"));
    }

    if let Some(repo) = repo_hint {
        #[cfg(windows)]
        candidates.push(repo.join("venv").join("Scripts").join("python.exe"));
        #[cfg(not(windows))]
        candidates.push(repo.join("venv").join("bin").join("python"));
    }

    for cand in &candidates {
        if cand.is_file() {
            return Ok(cand.clone());
        }
    }

    let searched: Vec<String> = candidates
        .iter()
        .map(|p| p.display().to_string())
        .collect();
    Err(EngineError::PythonNotFound(format!(
        "Searched: {}",
        searched.join(", ")
    )))
}

/// Sliding-window crash budget (default 5 restarts in 300s) with exponential backoff.
#[derive(Debug, Clone)]
pub struct RestartBudget {
    max_restarts: usize,
    window: Duration,
    base_backoff: Duration,
    history: VecDeque<Instant>,
}

impl RestartBudget {
    pub fn new(max_restarts: usize, window: Duration, base_backoff: Duration) -> Self {
        Self {
            max_restarts,
            window,
            base_backoff,
            history: VecDeque::new(),
        }
    }

    pub fn prune(&mut self, now: Instant) {
        while let Some(&front) = self.history.front() {
            if now.saturating_duration_since(front) >= self.window {
                self.history.pop_front();
            } else {
                break;
            }
        }
    }

    pub fn record_crash_at(&mut self, now: Instant) -> Option<Duration> {
        self.prune(now);
        if self.history.len() >= self.max_restarts {
            return None;
        }
        let attempt_idx = self.history.len() as u32;
        self.history.push_back(now);
        let factor = 1u32.checked_shl(attempt_idx.min(10)).unwrap_or(1024);
        Some(self.base_backoff.saturating_mul(factor))
    }

    pub fn count_in_window(&mut self, now: Instant) -> usize {
        self.prune(now);
        self.history.len()
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EngineLaunchSpec {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub envs: Vec<(String, String)>,
    pub remove_envs: Vec<String>,
    pub working_dir: PathBuf,
}

impl EngineLaunchSpec {
    #[allow(clippy::too_many_arguments)]
    pub fn build(
        python_exe: PathBuf,
        monika_home: &Path,
        logs_dir: &Path,
        port: u16,
        local_api_key: &str,
        tier: &str,
        deployment_mode: &str,
        database_url: Option<&str>,
        extra_bind_hosts: Option<&str>,
    ) -> Self {
        let mut envs = vec![
            (
                "MONIKA_HOME".to_string(),
                monika_home.display().to_string(),
            ),
            ("DASHBOARD_HOST".to_string(), "127.0.0.1".to_string()),
            ("DASHBOARD_PORT".to_string(), port.to_string()),
            ("DASHBOARD_API_KEY".to_string(), local_api_key.to_string()),
            ("MONIKA_TIER".to_string(), tier.to_string()),
            (
                "MONIKA_DEPLOYMENT_MODE".to_string(),
                deployment_mode.to_string(),
            ),
            ("PYTHONUTF8".to_string(), "1".to_string()),
            ("PYTHONIOENCODING".to_string(), "utf-8".to_string()),
            ("PYTHONNOUSERSITE".to_string(), "1".to_string()),
            (
                "MONIKA_LOGS_DIR".to_string(),
                logs_dir.display().to_string(),
            ),
        ];

        let mut remove_envs = vec![
            "PYTHONPATH".to_string(),
            "PYTHONHOME".to_string(),
            "PYTHONUSERBASE".to_string(),
            "VIRTUAL_ENV".to_string(),
        ];

        if let Some(db_url) = database_url.map(str::trim).filter(|s| !s.is_empty()) {
            envs.push(("DATABASE_URL".to_string(), db_url.to_string()));
        } else {
            remove_envs.push("DATABASE_URL".to_string());
        }
        if let Some(extra) = extra_bind_hosts.map(str::trim).filter(|s| !s.is_empty()) {
            envs.push(("DASHBOARD_EXTRA_BIND_HOSTS".to_string(), extra.to_string()));
        }

        // `monika run` reads DASHBOARD_PORT from env; `-s` prevents user site-packages leakage.
        let args = vec![
            "-s".to_string(),
            "-m".to_string(),
            "monika.interfaces.cli.main".to_string(),
            "run".to_string(),
            "--allow-onboarding".to_string(),
        ];

        Self {
            program: python_exe,
            args,
            envs,
            remove_envs,
            working_dir: monika_home.to_path_buf(),
        }
    }
}

#[cfg(windows)]
#[derive(Debug)]
struct WindowsChildJob(windows_sys::Win32::Foundation::HANDLE);

#[cfg(windows)]
unsafe impl Send for WindowsChildJob {}
#[cfg(windows)]
unsafe impl Sync for WindowsChildJob {}

#[cfg(windows)]
impl Drop for WindowsChildJob {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                windows_sys::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

#[cfg(windows)]
fn attach_child_to_kill_on_close_job(child: &Child) -> Option<WindowsChildJob> {
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    let raw_proc = child.raw_handle()?;
    let job = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
    if job.is_null() {
        return None;
    }

    let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    let set_ok = unsafe {
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const core::ffi::c_void,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        )
    };
    if set_ok == 0 {
        unsafe {
            windows_sys::Win32::Foundation::CloseHandle(job);
        }
        return None;
    }

    let assigned = unsafe {
        AssignProcessToJobObject(job, raw_proc as windows_sys::Win32::Foundation::HANDLE)
    };
    if assigned == 0 {
        unsafe {
            windows_sys::Win32::Foundation::CloseHandle(job);
        }
        return None;
    }
    Some(WindowsChildJob(job))
}

#[derive(Debug, Clone)]
pub struct EngineRunConfig {
    pub python_exe: PathBuf,
    pub monika_home: PathBuf,
    pub logs_dir: PathBuf,
    pub local_api_key: String,
    pub node_id: String,
    pub tier: String,
    pub deployment_mode: String,
    pub database_url: Option<String>,
    pub extra_bind_hosts: Option<String>,
    pub port_range: (u16, u16),
}

struct RunningChild {
    child: Child,
    port: u16,
    #[cfg(windows)]
    _job: Option<WindowsChildJob>,
}

pub type EngineStateCallback = Arc<dyn Fn(EngineSnapshot) + Send + Sync>;

const MAX_ENGINE_LOG_BYTES: u64 = 10 * 1024 * 1024;

pub struct EngineSupervisor {
    timing: EngineTimingConfig,
    http_client: Client,
    snapshot: Arc<RwLock<EngineSnapshot>>,
    running: Arc<AsyncMutex<Option<RunningChild>>>,
    stop_requested: Arc<std::sync::atomic::AtomicBool>,
    stop_notify: Arc<Notify>,
    budget: Arc<Mutex<RestartBudget>>,
    active_config: Arc<RwLock<Option<EngineRunConfig>>>,
    watchdog_handle: Arc<AsyncMutex<Option<tokio::task::JoinHandle<()>>>>,
    lifecycle_lock: Arc<AsyncMutex<()>>,
    state_listener: Arc<RwLock<Option<EngineStateCallback>>>,
}

impl fmt::Debug for EngineSupervisor {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EngineSupervisor")
            .field("snapshot", &self.snapshot())
            .finish()
    }
}

impl EngineSupervisor {
    pub fn new(timing: EngineTimingConfig) -> Self {
        let http_client = Client::builder()
            .timeout(Duration::from_secs(3))
            .build()
            .unwrap_or_else(|_| Client::new());
        let budget = RestartBudget::new(
            timing.max_restarts,
            timing.restart_window,
            timing.base_backoff,
        );
        Self {
            timing,
            http_client,
            snapshot: Arc::new(RwLock::new(EngineSnapshot::default())),
            running: Arc::new(AsyncMutex::new(None)),
            stop_requested: Arc::new(std::sync::atomic::AtomicBool::new(false)),
            stop_notify: Arc::new(Notify::new()),
            budget: Arc::new(Mutex::new(budget)),
            active_config: Arc::new(RwLock::new(None)),
            watchdog_handle: Arc::new(AsyncMutex::new(None)),
            lifecycle_lock: Arc::new(AsyncMutex::new(())),
            state_listener: Arc::new(RwLock::new(None)),
        }
    }

    pub fn set_state_listener(&self, callback: EngineStateCallback) {
        if let Ok(mut guard) = self.state_listener.write() {
            *guard = Some(callback);
        }
    }

    pub fn snapshot(&self) -> EngineSnapshot {
        self.snapshot
            .read()
            .map(|guard| guard.clone())
            .unwrap_or_default()
    }

    fn set_snapshot(&self, next: EngineSnapshot) {
        if let Ok(mut guard) = self.snapshot.write() {
            *guard = next.clone();
        }
        if let Ok(guard) = self.state_listener.read() {
            if let Some(cb) = guard.as_ref() {
                cb(next);
            }
        }
    }

    fn rotate_log_if_needed(log_path: &Path) {
        if let Ok(meta) = std::fs::metadata(log_path) {
            if meta.len() >= MAX_ENGINE_LOG_BYTES {
                let backup = log_path.with_extension("log.1");
                let _ = std::fs::remove_file(&backup);
                let _ = std::fs::rename(log_path, &backup);
            }
        }
    }

    fn spawn_spec(spec: &EngineLaunchSpec, logs_dir: &Path) -> Result<Child, EngineError> {
        let _ = std::fs::create_dir_all(logs_dir);
        let _ = std::fs::create_dir_all(&spec.working_dir);
        let log_path = logs_dir.join("engine_native.log");
        Self::rotate_log_if_needed(&log_path);

        let mut cmd = Command::new(&spec.program);
        cmd.args(&spec.args);
        cmd.current_dir(&spec.working_dir);
        cmd.env_clear();
        for (k, v) in std::env::vars_os() {
            let upper = k.to_string_lossy().to_ascii_uppercase();
            if spec
                .remove_envs
                .iter()
                .any(|rem| rem.eq_ignore_ascii_case(&upper))
            {
                continue;
            }
            cmd.env(k, v);
        }
        for (k, v) in &spec.envs {
            cmd.env(k, v);
        }
        cmd.kill_on_drop(false);
        cmd.stdin(std::process::Stdio::null());

        if let Ok(stdout_file) = OpenOptions::new().create(true).append(true).open(&log_path) {
            if let Ok(stderr_file) = stdout_file.try_clone() {
                cmd.stdout(stdout_file);
                cmd.stderr(stderr_file);
            }
        }

        #[cfg(windows)]
        {
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        cmd.spawn()
            .map_err(|err| EngineError::SpawnFailed(format!("{}: {err}", spec.program.display())))
    }

    async fn wait_until_ready(&self, port: u16) -> Result<(), EngineError> {
        let ping_url = format!("http://127.0.0.1:{port}/api/v1/ping");
        let deadline = Instant::now() + self.timing.ready_timeout;

        loop {
            if self
                .stop_requested
                .load(std::sync::atomic::Ordering::Acquire)
            {
                return Err(EngineError::ExitedBeforeReady(
                    "Shutdown requested during startup".to_string(),
                ));
            }

            {
                let mut guard = self.running.lock().await;
                if let Some(rc) = guard.as_mut() {
                    if let Ok(Some(status)) = rc.child.try_wait() {
                        *guard = None;
                        return Err(EngineError::ExitedBeforeReady(format!(
                            "Process exited with {status} before /api/v1/ping became ready"
                        )));
                    }
                } else {
                    return Err(EngineError::ExitedBeforeReady(
                        "Child handle vanished".to_string(),
                    ));
                }
            }

            if let Ok(resp) = self.http_client.get(&ping_url).send().await {
                if resp.status().is_success() {
                    return Ok(());
                }
            }

            if Instant::now() >= deadline {
                return Err(EngineError::StartupTimeout(format!(
                    "{ping_url} did not return 200 within {:?}",
                    self.timing.ready_timeout
                )));
            }
            tokio::select! {
                _ = tokio::time::sleep(self.timing.poll_interval) => {}
                _ = self.stop_notify.notified() => {
                    if self.stop_requested.load(std::sync::atomic::Ordering::Acquire) {
                        return Err(EngineError::StartupTimeout("Engine stop requested during startup".to_string()));
                    }
                }
            }
        }
    }

    pub async fn start_with_config(self: &Arc<Self>, cfg: EngineRunConfig) -> Result<u16, EngineError> {
        let _lc = self.lifecycle_lock.lock().await;
        self.stop_requested
            .store(false, std::sync::atomic::Ordering::Release);
        if let Ok(mut guard) = self.active_config.write() {
            *guard = Some(cfg.clone());
        }

        let port = self.spawn_once(&cfg).await?;

        let mut wh = self.watchdog_handle.lock().await;
        if let Some(prev) = wh.take() {
            if !prev.is_finished() {
                prev.abort();
            }
        }
        let sup = Arc::clone(self);
        *wh = Some(tokio::spawn(async move {
            sup.watchdog_loop().await;
        }));
        Ok(port)
    }

    async fn spawn_once(&self, cfg: &EngineRunConfig) -> Result<u16, EngineError> {
        let port = allocate_free_loopback_port(cfg.port_range.0, cfg.port_range.1)?;
        self.set_snapshot(EngineSnapshot {
            status: EngineStatusKind::Starting,
            port: Some(port),
            pid: None,
            restart_count_in_window: self
                .budget
                .lock()
                .map(|mut b| b.count_in_window(Instant::now()))
                .unwrap_or(0),
            last_error: None,
        });

        let spec = EngineLaunchSpec::build(
            cfg.python_exe.clone(),
            &cfg.monika_home,
            &cfg.logs_dir,
            port,
            &cfg.local_api_key,
            &cfg.tier,
            &cfg.deployment_mode,
            cfg.database_url.as_deref(),
            cfg.extra_bind_hosts.as_deref(),
        );
        let child = Self::spawn_spec(&spec, &cfg.logs_dir)?;
        let pid = child.id();
        #[cfg(windows)]
        let job = attach_child_to_kill_on_close_job(&child);

        {
            let mut guard = self.running.lock().await;
            // RC-09: Kill any previous child before replacing to prevent zombie orphans.
            if let Some(mut prev_rc) = guard.take() {
                let _ = prev_rc.child.kill().await;
                let _ = prev_rc.child.wait().await;
            }
            *guard = Some(RunningChild {
                child,
                port,
                #[cfg(windows)]
                _job: job,
            });
        }

        if let Err(err) = self.wait_until_ready(port).await {
            let err_msg = err.to_string();
            let mut guard = self.running.lock().await;
            if let Some(mut rc) = guard.take() {
                let _ = rc.child.kill().await;
                let _ = rc.child.wait().await;
            }
            self.set_snapshot(EngineSnapshot {
                status: EngineStatusKind::Stopped,
                port: None,
                pid: None,
                restart_count_in_window: self
                    .budget
                    .lock()
                    .map(|mut b| b.count_in_window(Instant::now()))
                    .unwrap_or(0),
                last_error: Some(err_msg),
            });
            return Err(err);
        }

        if self.stop_requested.load(std::sync::atomic::Ordering::Acquire) {
            let mut guard = self.running.lock().await;
            if let Some(mut rc) = guard.take() {
                let _ = rc.child.kill().await;
                let _ = rc.child.wait().await;
            }
            self.set_snapshot(EngineSnapshot {
                status: EngineStatusKind::Stopped,
                port: None,
                pid: None,
                restart_count_in_window: 0,
                last_error: None,
            });
            return Err(EngineError::StartupTimeout("Engine stopped before ready snapshot".to_string()));
        }

        self.set_snapshot(EngineSnapshot {
            status: EngineStatusKind::Running,
            port: Some(port),
            pid,
            restart_count_in_window: self
                .budget
                .lock()
                .map(|mut b| b.count_in_window(Instant::now()))
                .unwrap_or(0),
            last_error: None,
        });
        Ok(port)
    }

    async fn watchdog_loop(self: Arc<Self>) {
        loop {
            tokio::select! {
                _ = self.stop_notify.notified() => {
                    if self.stop_requested.load(std::sync::atomic::Ordering::Acquire) {
                        break;
                    }
                }
                _ = tokio::time::sleep(Duration::from_millis(500)) => {
                    if self.stop_requested.load(std::sync::atomic::Ordering::Acquire) {
                        break;
                    }
                    let exited = {
                        let mut guard = self.running.lock().await;
                        if let Some(rc) = guard.as_mut() {
                            match rc.child.try_wait() {
                                Ok(Some(status)) => {
                                    *guard = None;
                                    Some(format!("Engine exited unexpectedly with {status}"))
                                }
                                Ok(None) => None,
                                Err(err) => Some(format!("Engine wait error: {err}")),
                            }
                        } else {
                            None
                        }
                    };

                    if let Some(reason) = exited {
                        if self.stop_requested.load(std::sync::atomic::Ordering::Acquire) {
                            break;
                        }
                        let backoff = self
                            .budget
                            .lock()
                            .ok()
                            .and_then(|mut b| b.record_crash_at(Instant::now()));

                        let count = self
                            .budget
                            .lock()
                            .map(|mut b| b.count_in_window(Instant::now()))
                            .unwrap_or(0);

                        match backoff {
                            None => {
                                self.set_snapshot(EngineSnapshot {
                                    status: EngineStatusKind::FailedCircuitOpen,
                                    port: None,
                                    pid: None,
                                    restart_count_in_window: count,
                                    last_error: Some(format!("{reason}; restart circuit opened")),
                                });
                                break;
                            }
                            Some(delay) => {
                                self.set_snapshot(EngineSnapshot {
                                    status: EngineStatusKind::DegradedRestarting,
                                    port: None,
                                    pid: None,
                                    restart_count_in_window: count,
                                    last_error: Some(reason),
                                });
                                tokio::select! {
                                    _ = tokio::time::sleep(delay) => {}
                                    _ = self.stop_notify.notified() => {
                                        if self.stop_requested.load(std::sync::atomic::Ordering::Acquire) {
                                            break;
                                        }
                                    }
                                }
                                let maybe_cfg = self.active_config.read().ok().and_then(|g| g.clone());
                                if let Some(cfg) = maybe_cfg {
                                    let _ = self.spawn_once(&cfg).await;
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    /// Graceful stop (`G39`): POST `/api/v1/actions/shutdown` then wait up to 10s before hard kill.
    pub async fn graceful_stop(&self) {
        // RC-09: Latch stop_requested + notify BEFORE awaiting lifecycle_lock so startup aborts immediately.
        self.stop_requested
            .store(true, std::sync::atomic::Ordering::Release);
        self.stop_notify.notify_waiters();

        let _lc = self.lifecycle_lock.lock().await;
        if let Some(handle) = self.watchdog_handle.lock().await.take() {
            if !handle.is_finished() {
                handle.abort();
            }
            let _ = handle.await;
        }

        let cfg_opt = self.active_config.read().ok().and_then(|g| g.clone());
        let mut guard = self.running.lock().await;
        if let Some(mut rc) = guard.take() {
            let shutdown_url = format!("http://127.0.0.1:{}/api/v1/actions/shutdown", rc.port);
            let mut req = self.http_client.post(&shutdown_url);
            if let Some(cfg) = cfg_opt {
                req = req
                    .header("X-API-Key", cfg.local_api_key)
                    .header("X-Monika-Target-Node-Id", cfg.node_id);
            }
            let _ = req.send().await;

            let wait_res = tokio::time::timeout(
                self.timing.graceful_stop_timeout,
                rc.child.wait(),
            )
            .await;

            if wait_res.is_err() {
                let _ = rc.child.kill().await;
                let _ = rc.child.wait().await;
            }
        }

        self.set_snapshot(EngineSnapshot {
            status: EngineStatusKind::Stopped,
            port: None,
            pid: None,
            restart_count_in_window: 0,
            last_error: None,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    #[test]
    fn port_scanner_skips_busy_ports_and_fails_closed_when_exhausted() {
        let base_listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let busy_port = base_listener.local_addr().unwrap().port();
        assert!(matches!(
            allocate_free_loopback_port(busy_port, busy_port),
            Err(EngineError::NoFreePort(_))
        ));
        if busy_port < u16::MAX - 16 {
            let next = allocate_free_loopback_port(busy_port, busy_port + 16).unwrap();
            assert!(next > busy_port && next <= busy_port + 16);
        }
    }

    #[test]
    fn restart_budget_enforces_exponential_backoff_and_5_in_5m_circuit_breaker() {
        let mut budget = RestartBudget::new(
            DEFAULT_MAX_RESTARTS,
            Duration::from_secs(300),
            Duration::from_secs(1),
        );
        let t0 = Instant::now();
        let expected_secs = [1, 2, 4, 8, 16];
        for (i, &sec) in expected_secs.iter().enumerate() {
            let delay = budget.record_crash_at(t0 + Duration::from_secs(i as u64));
            assert_eq!(delay, Some(Duration::from_secs(sec)));
        }
        // 6th crash within 300s opens circuit fail-closed
        assert_eq!(budget.record_crash_at(t0 + Duration::from_secs(60)), None);

        // At t0+301s, t0+0s and t0+1s have expired, leaving 3 crashes -> next delay 2^3 = 8s
        let partial = budget.record_crash_at(t0 + Duration::from_secs(301));
        assert_eq!(partial, Some(Duration::from_secs(8)));

        // Once all prior crashes age past 300s, backoff resets to 1s
        let reset = budget.record_crash_at(t0 + Duration::from_secs(602));
        assert_eq!(reset, Some(Duration::from_secs(1)));
    }

    #[test]
    fn engine_launch_spec_uses_dashboard_port_env_and_never_passes_port_cli_flag() {
        let tmp = tempfile::tempdir().unwrap();
        let py = tmp.path().join("python.exe");
        let spec = EngineLaunchSpec::build(
            py,
            tmp.path(),
            &tmp.path().join("logs"),
            8017,
            "mkl_test_123",
            "full",
            "vps",
            Some("postgresql+asyncpg://monika:pw@127.0.0.1:5433/monika_trading"),
            Some("100.88.1.2"),
        );

        assert!(!spec.args.iter().any(|a| a == "--port"));
        assert_eq!(
            spec.args,
            vec!["-s", "-m", "monika.interfaces.cli.main", "run", "--allow-onboarding"]
        );
        assert!(spec
            .envs
            .contains(&("PYTHONNOUSERSITE".to_string(), "1".to_string())));
        assert!(spec.remove_envs.iter().any(|k| k == "PYTHONPATH"));
        assert!(!spec.remove_envs.iter().any(|k| k == "DATABASE_URL"));
        assert_eq!(spec.working_dir, tmp.path().to_path_buf());
        assert!(spec
            .envs
            .contains(&("DASHBOARD_PORT".to_string(), "8017".to_string())));
        assert!(spec
            .envs
            .contains(&("DASHBOARD_HOST".to_string(), "127.0.0.1".to_string())));
        assert!(spec
            .envs
            .contains(&("DASHBOARD_API_KEY".to_string(), "mkl_test_123".to_string())));
        assert!(spec
            .envs
            .contains(&("DASHBOARD_EXTRA_BIND_HOSTS".to_string(), "100.88.1.2".to_string())));
    }

    #[test]
    fn resolve_python_executable_prefers_env_override_and_fails_closed_when_missing() {
        let tmp = tempfile::tempdir().unwrap();
        let exe_dir = tmp.path().join("bin");
        let runtime_py = if cfg!(windows) {
            exe_dir.join("runtime").join("python").join("python.exe")
        } else {
            exe_dir.join("runtime").join("python").join("bin").join("python3")
        };
        std::fs::create_dir_all(runtime_py.parent().unwrap()).unwrap();
        std::fs::write(&runtime_py, b"stub").unwrap();

        let found = resolve_python_executable(Some(&exe_dir), None, None).unwrap();
        assert_eq!(found, runtime_py);

        let missing_override = tmp.path().join("does_not_exist.exe");
        assert!(matches!(
            resolve_python_executable(Some(&exe_dir), missing_override.to_str(), None),
            Err(EngineError::PythonNotFound(_))
        ));
    }

    #[tokio::test]
    async fn graceful_stop_dispatches_shutdown_post_with_owner_headers() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();

        let server_handle = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 4096];
            let n = sock.read(&mut buf).await.unwrap();
            let req_text = String::from_utf8_lossy(&buf[..n]).to_string();
            let resp = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok";
            let _ = sock.write_all(resp.as_bytes()).await;
            let _ = sock.shutdown().await;
            req_text
        });

        let sup = EngineSupervisor::new(EngineTimingConfig {
            graceful_stop_timeout: Duration::from_millis(200),
            ..Default::default()
        });
        let tmp = tempfile::tempdir().unwrap();

        // Spawn a quick sleeping process bound to `port`
        #[cfg(windows)]
        let child = Command::new("cmd")
            .args(["/C", "timeout /t 10 /nobreak >nul"])
            .spawn()
            .unwrap();
        #[cfg(not(windows))]
        let child = Command::new("sleep").args(["10"]).spawn().unwrap();

        if let Ok(mut guard) = sup.active_config.write() {
            *guard = Some(EngineRunConfig {
                python_exe: PathBuf::from("python"),
                monika_home: tmp.path().to_path_buf(),
                logs_dir: tmp.path().join("logs"),
                local_api_key: "mkl_shutdown_secret".to_string(),
                node_id: "nd_0123456789ab".to_string(),
                tier: "trial".to_string(),
                deployment_mode: "local".to_string(),
                database_url: None,
                extra_bind_hosts: None,
                port_range: (port, port),
            });
        }
        {
            let mut guard = sup.running.lock().await;
            *guard = Some(RunningChild {
                child,
                port,
                #[cfg(windows)]
                _job: None,
            });
        }

        sup.graceful_stop().await;
        let captured = server_handle.await.unwrap();
        let lower = captured.to_ascii_lowercase();
        assert!(captured.starts_with("POST /api/v1/actions/shutdown HTTP/1.1"));
        assert!(lower.contains("x-api-key: mkl_shutdown_secret"));
        assert!(lower.contains("x-monika-target-node-id: nd_0123456789ab"));
        assert_eq!(sup.snapshot().status, EngineStatusKind::Stopped);
    }
}
