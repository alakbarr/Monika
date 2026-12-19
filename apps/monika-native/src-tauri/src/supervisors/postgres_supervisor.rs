//! Portable PostgreSQL 16 + `pgvector` supervisor (`5433..5499`, `max_wal_size=512MB`,
//! and Win32 64-bit `CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)` downgrade — G29, G32, G39, G40).

use super::engine_supervisor::allocate_free_loopback_port;
use serde::Serialize;
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};

pub const PG_PORT_START: u16 = 5433;
pub const PG_PORT_END: u16 = 5499;
pub const PG_DATABASE_NAME: &str = "monika_trading";
pub const PG_USERNAME: &str = "monika";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PostgresStatusKind {
    Stopped,
    DisabledTrial,
    Starting,
    Running,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PostgresSnapshot {
    pub status: PostgresStatusKind,
    pub port: Option<u16>,
    pub used_restricted_token: bool,
    pub last_error: Option<String>,
}

impl Default for PostgresSnapshot {
    fn default() -> Self {
        Self {
            status: PostgresStatusKind::Stopped,
            port: None,
            used_restricted_token: false,
            last_error: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PostgresError {
    NoFreePort(String),
    BinaryNotFound(String),
    PrivilegeDowngradeFailed(String),
    CommandFailed(String),
    Io(String),
}

impl fmt::Display for PostgresError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NoFreePort(msg) => write!(f, "No free PostgreSQL port: {msg}"),
            Self::BinaryNotFound(msg) => write!(f, "PostgreSQL binary not found: {msg}"),
            Self::PrivilegeDowngradeFailed(msg) => {
                write!(f, "PostgreSQL privilege downgrade failed (fail-closed): {msg}")
            }
            Self::CommandFailed(msg) => write!(f, "PostgreSQL command failed: {msg}"),
            Self::Io(msg) => write!(f, "PostgreSQL I/O error: {msg}"),
        }
    }
}

impl std::error::Error for PostgresError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PgCommandOutput {
    pub exit_code: i32,
    pub stdout: String,
    pub stderr: String,
    pub used_restricted_token: bool,
}

pub trait PgCommandRunner: Send + Sync {
    fn run_command(
        &self,
        bin: &Path,
        args: &[&str],
        envs: &[(&str, &str)],
        cwd: Option<&Path>,
    ) -> Result<PgCommandOutput, PostgresError>;
}

/// Render hardened `postgresql.conf` adhering strictly to G40 (`max_wal_size=512MB`, loopback only).
pub fn render_postgresql_conf(port: u16) -> String {
    format!(
        "listen_addresses = '127.0.0.1'\n\
         port = {port}\n\
         max_connections = 50\n\
         shared_buffers = 128MB\n\
         max_wal_size = 512MB\n\
         min_wal_size = 80MB\n\
         log_destination = 'stderr'\n\
         logging_collector = on\n\
         log_directory = 'log'\n\
         log_filename = 'postgresql-%a.log'\n\
         log_rotation_age = 1d\n\
         log_truncate_on_rotation = on\n"
    )
}

pub fn render_pg_hba_conf() -> &'static str {
    "# Monika Local-Only SCRAM Authentication\n\
     host    all             all             127.0.0.1/32            scram-sha-256\n\
     host    all             all             ::1/128                 scram-sha-256\n"
}

pub fn resolve_postgres_bin_dir(
    exe_dir: Option<&Path>,
    env_override: Option<&str>,
) -> Result<PathBuf, PostgresError> {
    if let Some(raw) = env_override.map(str::trim).filter(|s| !s.is_empty()) {
        let dir = PathBuf::from(raw);
        let initdb = if cfg!(windows) { "initdb.exe" } else { "initdb" };
        if dir.join(initdb).is_file() {
            return Ok(dir);
        }
        return Err(PostgresError::BinaryNotFound(format!(
            "MONIKA_PG_BIN_DIR missing {initdb}: {}",
            dir.display()
        )));
    }

    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(dir) = exe_dir {
        candidates.push(dir.join("runtime").join("postgres").join("bin"));
    }
    #[cfg(windows)]
    {
        candidates.push(PathBuf::from(r"C:\Program Files\PostgreSQL\16\bin"));
    }

    let initdb_name = if cfg!(windows) { "initdb.exe" } else { "initdb" };
    for cand in &candidates {
        if cand.join(initdb_name).is_file() {
            return Ok(cand.clone());
        }
    }

    let searched: Vec<String> = candidates.iter().map(|p| p.display().to_string()).collect();
    Err(PostgresError::BinaryNotFound(format!(
        "Portable PostgreSQL 16 binaries not found (searched: {})",
        searched.join(", ")
    )))
}

#[cfg(windows)]
pub mod win32_token {
    use super::PostgresError;
    use std::collections::HashMap;
    use std::ffi::OsString;
    use std::io::Read;
    use std::os::windows::io::{FromRawHandle, RawHandle};
    use std::path::Path;
    use windows_sys::Win32::Foundation::{
        CloseHandle, SetHandleInformation, HANDLE, HANDLE_FLAG_INHERIT, WAIT_TIMEOUT,
    };
    use windows_sys::Win32::Security::{
        CreateRestrictedToken, GetTokenInformation, TokenElevation, DISABLE_MAX_PRIVILEGE,
        SECURITY_ATTRIBUTES, TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_ELEVATION, TOKEN_QUERY,
    };
    use windows_sys::Win32::System::Pipes::{CreatePipe, PeekNamedPipe};
    use windows_sys::Win32::System::Threading::{
        CreateProcessAsUserW, CreateProcessW, GetCurrentProcess, GetExitCodeProcess,
        OpenProcessToken, WaitForSingleObject, CREATE_NO_WINDOW, CREATE_UNICODE_ENVIRONMENT,
        PROCESS_INFORMATION, STARTF_USESTDHANDLES, STARTUPINFOW,
    };

    #[derive(Debug)]
    pub struct OwnedWinHandle(pub HANDLE);

    impl Drop for OwnedWinHandle {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    CloseHandle(self.0);
                }
            }
        }
    }

    pub fn is_process_elevated() -> Result<bool, PostgresError> {
        let mut token_raw: HANDLE = std::ptr::null_mut();
        let ok = unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token_raw) };
        if ok == 0 {
            return Err(PostgresError::PrivilegeDowngradeFailed(format!(
                "OpenProcessToken(TOKEN_QUERY) failed: {}",
                std::io::Error::last_os_error()
            )));
        }
        let _token = OwnedWinHandle(token_raw);

        let mut elevation = TOKEN_ELEVATION { TokenIsElevated: 0 };
        let mut ret_len: u32 = 0;
        let info_ok = unsafe {
            GetTokenInformation(
                token_raw,
                TokenElevation,
                &mut elevation as *mut _ as *mut core::ffi::c_void,
                std::mem::size_of::<TOKEN_ELEVATION>() as u32,
                &mut ret_len,
            )
        };
        if info_ok == 0 {
            return Err(PostgresError::PrivilegeDowngradeFailed(format!(
                "GetTokenInformation(TokenElevation) failed: {}",
                std::io::Error::last_os_error()
            )));
        }
        Ok(elevation.TokenIsElevated != 0)
    }

    /// Create a Windows 64-bit restricted primary token (`DISABLE_MAX_PRIVILEGE`) so
    /// PostgreSQL `initdb`/`pg_ctl` never refuses to run under an Administrator session (G32).
    pub fn create_restricted_token() -> Result<OwnedWinHandle, PostgresError> {
        let mut src_raw: HANDLE = std::ptr::null_mut();
        let desired = TOKEN_QUERY | TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY;
        let open_ok = unsafe { OpenProcessToken(GetCurrentProcess(), desired, &mut src_raw) };
        if open_ok == 0 {
            return Err(PostgresError::PrivilegeDowngradeFailed(format!(
                "OpenProcessToken failed: {}",
                std::io::Error::last_os_error()
            )));
        }
        let _src_token = OwnedWinHandle(src_raw);

        let mut restricted_raw: HANDLE = std::ptr::null_mut();
        let res_ok = unsafe {
            CreateRestrictedToken(
                src_raw,
                DISABLE_MAX_PRIVILEGE,
                0,
                std::ptr::null(),
                0,
                std::ptr::null(),
                0,
                std::ptr::null(),
                &mut restricted_raw,
            )
        };
        if res_ok == 0 || restricted_raw.is_null() {
            return Err(PostgresError::PrivilegeDowngradeFailed(format!(
                "CreateRestrictedToken(DISABLE_MAX_PRIVILEGE) failed: {}",
                std::io::Error::last_os_error()
            )));
        }
        Ok(OwnedWinHandle(restricted_raw))
    }

    fn quote_win_arg(arg: &str) -> String {
        if !arg.is_empty() && !arg.contains([' ', '\t', '"']) {
            return arg.to_string();
        }
        let mut out = String::from("\"");
        let mut backslashes = 0usize;
        for ch in arg.chars() {
            match ch {
                '\\' => backslashes += 1,
                '"' => {
                    for _ in 0..(backslashes * 2 + 1) {
                        out.push('\\');
                    }
                    out.push('"');
                    backslashes = 0;
                }
                _ => {
                    for _ in 0..backslashes {
                        out.push('\\');
                    }
                    backslashes = 0;
                    out.push(ch);
                }
            }
        }
        for _ in 0..(backslashes * 2) {
            out.push('\\');
        }
        out.push('"');
        out
    }

    pub fn build_command_line_utf16(bin: &Path, args: &[&str]) -> Vec<u16> {
        let mut parts = Vec::with_capacity(args.len() + 1);
        parts.push(quote_win_arg(&bin.display().to_string()));
        for a in args {
            parts.push(quote_win_arg(a));
        }
        parts.join(" ").encode_utf16().chain(Some(0)).collect()
    }

    pub fn build_env_block_utf16(overrides: &[(&str, &str)]) -> Vec<u16> {
        let mut map: HashMap<String, (OsString, OsString)> = HashMap::new();
        for (k, v) in std::env::vars_os() {
            map.insert(k.to_string_lossy().to_ascii_uppercase(), (k, v));
        }
        for &(k, v) in overrides {
            map.insert(
                k.to_ascii_uppercase(),
                (OsString::from(k), OsString::from(v)),
            );
        }
        let mut entries: Vec<(OsString, OsString)> = map.into_values().collect();
        entries.sort_by(|a, b| {
            a.0.to_string_lossy()
                .to_ascii_uppercase()
                .cmp(&b.0.to_string_lossy().to_ascii_uppercase())
        });

        let mut block: Vec<u16> = Vec::new();
        for (k, v) in entries {
            use std::os::windows::ffi::OsStrExt;
            block.extend(k.encode_wide());
            block.push(b'=' as u16);
            block.extend(v.encode_wide());
            block.push(0);
        }
        block.push(0);
        block
    }

    fn create_inheritable_pipe() -> Result<(HANDLE, HANDLE), PostgresError> {
        let mut read_h: HANDLE = std::ptr::null_mut();
        let mut write_h: HANDLE = std::ptr::null_mut();
        let sa = SECURITY_ATTRIBUTES {
            nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: std::ptr::null_mut(),
            bInheritHandle: 1,
        };
        let ok = unsafe { CreatePipe(&mut read_h, &mut write_h, &sa, 0) };
        if ok == 0 {
            return Err(PostgresError::CommandFailed(format!(
                "CreatePipe failed: {}",
                std::io::Error::last_os_error()
            )));
        }
        // Parent read end must NOT be inherited so child exit closes write end cleanly.
        let _ = unsafe { SetHandleInformation(read_h, HANDLE_FLAG_INHERIT, 0) };
        Ok((read_h, write_h))
    }

    fn drain_available_pipe(pipe_handle: HANDLE, file: &mut std::fs::File, dst: &mut Vec<u8>) {
        let mut chunk = [0u8; 4096];
        loop {
            let mut avail: u32 = 0;
            let peek_ok = unsafe {
                PeekNamedPipe(
                    pipe_handle,
                    std::ptr::null_mut(),
                    0,
                    std::ptr::null_mut(),
                    &mut avail,
                    std::ptr::null_mut(),
                )
            };
            if peek_ok == 0 || avail == 0 {
                break;
            }
            let to_read = (avail as usize).min(chunk.len());
            match file.read(&mut chunk[..to_read]) {
                Ok(0) | Err(_) => break,
                Ok(n) => dst.extend_from_slice(&chunk[..n]),
            }
        }
    }

    pub fn spawn_and_wait_win32(
        bin: &Path,
        args: &[&str],
        envs: &[(&str, &str)],
        cwd: Option<&Path>,
        use_restricted_token: bool,
    ) -> Result<(i32, String, String), PostgresError> {
        let restricted_token = if use_restricted_token {
            Some(create_restricted_token()?)
        } else {
            None
        };
        let mut cmd_utf16 = build_command_line_utf16(bin, args);
        let env_utf16 = build_env_block_utf16(envs);
        let cwd_utf16: Option<Vec<u16>> = cwd.map(|p| {
            p.display()
                .to_string()
                .encode_utf16()
                .chain(Some(0))
                .collect()
        });

        let (stdout_read, stdout_write) = create_inheritable_pipe()?;
        let (stderr_read, stderr_write) = match create_inheritable_pipe() {
            Ok(pair) => pair,
            Err(err) => {
                unsafe {
                    CloseHandle(stdout_read);
                    CloseHandle(stdout_write);
                }
                return Err(err);
            }
        };

        let mut si: STARTUPINFOW = unsafe { std::mem::zeroed() };
        si.cb = std::mem::size_of::<STARTUPINFOW>() as u32;
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdOutput = stdout_write;
        si.hStdError = stderr_write;
        si.hStdInput = std::ptr::null_mut();
        let mut pi: PROCESS_INFORMATION = unsafe { std::mem::zeroed() };

        let flags = CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT;
        let cwd_ptr = cwd_utf16.as_ref().map_or(std::ptr::null(), |v| v.as_ptr());
        let env_ptr = env_utf16.as_ptr() as *const core::ffi::c_void;

        let ok = unsafe {
            if let Some(tok) = restricted_token.as_ref() {
                CreateProcessAsUserW(
                    tok.0,
                    std::ptr::null(),
                    cmd_utf16.as_mut_ptr(),
                    std::ptr::null(),
                    std::ptr::null(),
                    1,
                    flags,
                    env_ptr,
                    cwd_ptr,
                    &si,
                    &mut pi,
                )
            } else {
                CreateProcessW(
                    std::ptr::null(),
                    cmd_utf16.as_mut_ptr(),
                    std::ptr::null(),
                    std::ptr::null(),
                    1,
                    flags,
                    env_ptr,
                    cwd_ptr,
                    &si,
                    &mut pi,
                )
            }
        };

        // Close parent copies of write ends immediately so pipes do not leak.
        unsafe {
            CloseHandle(stdout_write);
            CloseHandle(stderr_write);
        }

        if ok == 0 {
            unsafe {
                CloseHandle(stdout_read);
                CloseHandle(stderr_read);
            }
            let err = std::io::Error::last_os_error();
            if use_restricted_token {
                return Err(PostgresError::PrivilegeDowngradeFailed(format!(
                    "CreateProcessAsUserW failed for {}: {err}. Create non-admin service account 'monika_pg' if SE_ASSIGNPRIMARYTOKEN is unavailable",
                    bin.display()
                )));
            }
            return Err(PostgresError::CommandFailed(format!(
                "CreateProcessW failed for {}: {err}",
                bin.display()
            )));
        }

        let proc_handle = OwnedWinHandle(pi.hProcess);
        let _thread_handle = OwnedWinHandle(pi.hThread);

        let mut stdout_file = unsafe { std::fs::File::from_raw_handle(stdout_read as RawHandle) };
        let mut stderr_file = unsafe { std::fs::File::from_raw_handle(stderr_read as RawHandle) };
        let mut out_buf = Vec::new();
        let mut err_buf = Vec::new();

        // Poll WaitForSingleObject + PeekNamedPipe so background grandchildren (postgres.exe
        // spawned by pg_ctl.exe) inheriting stdout/stderr handles never deadlock pipe EOF.
        loop {
            let wait_res = unsafe { WaitForSingleObject(proc_handle.0, 25) };
            drain_available_pipe(stdout_read, &mut stdout_file, &mut out_buf);
            drain_available_pipe(stderr_read, &mut stderr_file, &mut err_buf);
            if wait_res != WAIT_TIMEOUT {
                break;
            }
        }

        let mut exit_code: u32 = 1;
        let code_ok = unsafe { GetExitCodeProcess(proc_handle.0, &mut exit_code) };
        let stdout_str = String::from_utf8_lossy(&out_buf).into_owned();
        let stderr_str = String::from_utf8_lossy(&err_buf).into_owned();

        if code_ok == 0 {
            return Err(PostgresError::CommandFailed(format!(
                "GetExitCodeProcess failed: {}",
                std::io::Error::last_os_error()
            )));
        }
        Ok((exit_code as i32, stdout_str, stderr_str))
    }

    pub fn spawn_and_wait_restricted(
        bin: &Path,
        args: &[&str],
        envs: &[(&str, &str)],
        cwd: Option<&Path>,
    ) -> Result<(i32, String, String), PostgresError> {
        spawn_and_wait_win32(bin, args, envs, cwd, true)
    }
}

#[derive(Debug, Default)]
pub struct OsPgCommandRunner;

impl PgCommandRunner for OsPgCommandRunner {
    fn run_command(
        &self,
        bin: &Path,
        args: &[&str],
        envs: &[(&str, &str)],
        cwd: Option<&Path>,
    ) -> Result<PgCommandOutput, PostgresError> {
        #[cfg(windows)]
        {
            let elevated = win32_token::is_process_elevated()?;
            let (code, stdout, stderr) =
                win32_token::spawn_and_wait_win32(bin, args, envs, cwd, elevated)?;
            return Ok(PgCommandOutput {
                exit_code: code,
                stdout,
                stderr,
                used_restricted_token: elevated,
            });
        }

        #[cfg(not(windows))]
        {
            let mut cmd = std::process::Command::new(bin);
            cmd.args(args);
            for &(k, v) in envs {
                cmd.env(k, v);
            }
            if let Some(dir) = cwd {
                cmd.current_dir(dir);
            }
            let output = cmd.output().map_err(|err| {
                PostgresError::CommandFailed(format!("{}: {err}", bin.display()))
            })?;
            Ok(PgCommandOutput {
                exit_code: output.status.code().unwrap_or(1),
                stdout: String::from_utf8_lossy(&output.stdout).into_owned(),
                stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
                used_restricted_token: false,
            })
        }
    }
}

struct TempPasswordFile(PathBuf);

impl Drop for TempPasswordFile {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

pub struct PostgresSupervisor {
    runner: Arc<dyn PgCommandRunner>,
    snapshot: Arc<RwLock<PostgresSnapshot>>,
    active_pgdata: Arc<RwLock<Option<PathBuf>>>,
    active_bin_dir: Arc<RwLock<Option<PathBuf>>>,
    lifecycle_lock: Mutex<()>,
}

impl fmt::Debug for PostgresSupervisor {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("PostgresSupervisor")
            .field("snapshot", &self.snapshot())
            .finish()
    }
}

impl PostgresSupervisor {
    pub fn os_default() -> Self {
        Self::with_runner(Arc::new(OsPgCommandRunner))
    }

    pub fn with_runner(runner: Arc<dyn PgCommandRunner>) -> Self {
        Self {
            runner,
            snapshot: Arc::new(RwLock::new(PostgresSnapshot::default())),
            active_pgdata: Arc::new(RwLock::new(None)),
            active_bin_dir: Arc::new(RwLock::new(None)),
            lifecycle_lock: Mutex::new(()),
        }
    }

    pub fn snapshot(&self) -> PostgresSnapshot {
        self.snapshot
            .read()
            .map(|guard| guard.clone())
            .unwrap_or_default()
    }

    pub fn mark_disabled_trial(&self) {
        if let Ok(mut guard) = self.snapshot.write() {
            *guard = PostgresSnapshot {
                status: PostgresStatusKind::DisabledTrial,
                port: None,
                used_restricted_token: false,
                last_error: None,
            };
        }
    }

    fn set_snapshot(&self, next: PostgresSnapshot) {
        if let Ok(mut guard) = self.snapshot.write() {
            *guard = next;
        }
    }

    pub fn build_database_url(port: u16, password: &str) -> String {
        format!("postgresql+asyncpg://{PG_USERNAME}:{password}@127.0.0.1:{port}/{PG_DATABASE_NAME}")
    }

    fn exe_path(bin_dir: &Path, stem: &str) -> PathBuf {
        #[cfg(windows)]
        {
            bin_dir.join(format!("{stem}.exe"))
        }
        #[cfg(not(windows))]
        {
            bin_dir.join(stem)
        }
    }

    fn ensure_clean_pgdata_before_start(
        &self,
        pg_bin_dir: &Path,
        pgdata_dir: &Path,
    ) -> Result<(), PostgresError> {
        let pg_version = pgdata_dir.join("PG_VERSION");
        if !pg_version.is_file() {
            return Ok(());
        }
        let pg_ctl = Self::exe_path(pg_bin_dir, "pg_ctl");
        let pgdata_str = pgdata_dir.display().to_string();
        let status_out = self.runner.run_command(
            &pg_ctl,
            &["-D", &pgdata_str, "status"],
            &[],
            Some(pg_bin_dir),
        )?;
        if status_out.exit_code == 0 {
            let stop_out = self.runner.run_command(
                &pg_ctl,
                &["-D", &pgdata_str, "-m", "fast", "-w", "-t", "15", "stop"],
                &[],
                Some(pg_bin_dir),
            )?;
            if stop_out.exit_code != 0 {
                return Err(PostgresError::CommandFailed(format!(
                    "Failed stopping active PostgreSQL before restart (exit {}): {}",
                    stop_out.exit_code, stop_out.stderr
                )));
            }
        } else {
            let stale_pid = pgdata_dir.join("postmaster.pid");
            if stale_pid.is_file() {
                let _ = fs::remove_file(&stale_pid);
            }
        }
        Ok(())
    }

    pub fn start(
        &self,
        pg_bin_dir: &Path,
        pgdata_dir: &Path,
        logs_dir: &Path,
        password: &str,
        port_range: (u16, u16),
    ) -> Result<(u16, String), PostgresError> {
        let _guard = self
            .lifecycle_lock
            .lock()
            .map_err(|_| PostgresError::Io("Postgres lifecycle lock poisoned".to_string()))?;
        let max_attempts = 3usize;
        let mut last_err: Option<PostgresError> = None;
        for attempt in 0..max_attempts {
            let port = allocate_free_loopback_port(port_range.0, port_range.1)
                .map_err(|err| PostgresError::NoFreePort(err.to_string()))?;

            self.set_snapshot(PostgresSnapshot {
                status: PostgresStatusKind::Starting,
                port: Some(port),
                used_restricted_token: false,
                last_error: None,
            });

            match self.start_inner(pg_bin_dir, pgdata_dir, logs_dir, password, port) {
                Ok((used_restricted, url)) => {
                    self.set_snapshot(PostgresSnapshot {
                        status: PostgresStatusKind::Running,
                        port: Some(port),
                        used_restricted_token: used_restricted,
                        last_error: None,
                    });
                    return Ok((port, url));
                }
                Err(err) => {
                    let msg = err.to_string().to_ascii_lowercase();
                    let is_port_conflict = msg.contains("address already in use")
                        || msg.contains("could not bind")
                        || msg.contains("port") && msg.contains("in use");
                    last_err = Some(err);
                    if is_port_conflict && attempt + 1 < max_attempts {
                        continue;
                    }
                    break;
                }
            }
        }
        let err = last_err.unwrap_or_else(|| PostgresError::Io("Postgres failed to start".to_string()));
        self.set_snapshot(PostgresSnapshot {
            status: PostgresStatusKind::Failed,
            port: None,
            used_restricted_token: false,
            last_error: Some(err.to_string()),
        });
        Err(err)
    }

    fn start_inner(
        &self,
        pg_bin_dir: &Path,
        pgdata_dir: &Path,
        logs_dir: &Path,
        password: &str,
        port: u16,
    ) -> Result<(bool, String), PostgresError> {
        fs::create_dir_all(pgdata_dir).map_err(|err| PostgresError::Io(err.to_string()))?;
        fs::create_dir_all(logs_dir).map_err(|err| PostgresError::Io(err.to_string()))?;

        self.ensure_clean_pgdata_before_start(pg_bin_dir, pgdata_dir)?;

        let mut used_restricted = false;
        let pg_version = pgdata_dir.join("PG_VERSION");
        if !pg_version.is_file() {
            let mut nonce = [0u8; 8];
            let _ = getrandom::getrandom(&mut nonce);
            let pw_path = logs_dir.join(format!(
                ".pgpass_init_{:016x}.tmp",
                u64::from_le_bytes(nonce)
            ));
            fs::write(&pw_path, password).map_err(|err| PostgresError::Io(err.to_string()))?;
            let _pw_guard = TempPasswordFile(pw_path.clone());

            let initdb = Self::exe_path(pg_bin_dir, "initdb");
            let pgdata_str = pgdata_dir.display().to_string();
            let pw_str = pw_path.display().to_string();
            let out = self.runner.run_command(
                &initdb,
                &[
                    "-D",
                    &pgdata_str,
                    "-U",
                    PG_USERNAME,
                    "-A",
                    "scram-sha-256",
                    "--encoding=UTF8",
                    "--locale=C",
                    "--pwfile",
                    &pw_str,
                ],
                &[],
                Some(pg_bin_dir),
            )?;
            used_restricted |= out.used_restricted_token;
            if out.exit_code != 0 {
                return Err(PostgresError::CommandFailed(format!(
                    "initdb exited {}: {}",
                    out.exit_code, out.stderr
                )));
            }
        }

        let write_atomic = |target: &Path, content: &str| -> Result<(), PostgresError> {
            let mut nonce = [0u8; 8];
            let _ = getrandom::getrandom(&mut nonce);
            let tmp = target.with_extension(format!(
                "tmp.{}.{:016x}",
                std::process::id(),
                u64::from_le_bytes(nonce)
            ));
            fs::write(&tmp, content).map_err(|err| PostgresError::Io(err.to_string()))?;
            if let Err(err) = fs::rename(&tmp, target) {
                let _ = fs::remove_file(&tmp);
                return Err(PostgresError::Io(err.to_string()));
            }
            Ok(())
        };
        write_atomic(&pgdata_dir.join("postgresql.conf"), &render_postgresql_conf(port))?;
        write_atomic(&pgdata_dir.join("pg_hba.conf"), &render_pg_hba_conf())?;

        let pg_ctl = Self::exe_path(pg_bin_dir, "pg_ctl");
        let pgdata_str = pgdata_dir.display().to_string();
        let pg_log_str = logs_dir.join("postgres_service.log").display().to_string();
        let start_out = self.runner.run_command(
            &pg_ctl,
            &[
                "-D",
                &pgdata_str,
                "-l",
                &pg_log_str,
                "-w",
                "-t",
                "30",
                "start",
            ],
            &[],
            Some(pg_bin_dir),
        )?;
        used_restricted |= start_out.used_restricted_token;
        if start_out.exit_code != 0 {
            return Err(PostgresError::CommandFailed(format!(
                "pg_ctl start exited {}: {}",
                start_out.exit_code, start_out.stderr
            )));
        }

        if let Ok(mut g) = self.active_pgdata.write() {
            *g = Some(pgdata_dir.to_path_buf());
        }
        if let Ok(mut g) = self.active_bin_dir.write() {
            *g = Some(pg_bin_dir.to_path_buf());
        }

        let psql = Self::exe_path(pg_bin_dir, "psql");
        let port_str = port.to_string();
        let db_check_out = self.runner.run_command(
            &psql,
            &[
                "-w",
                "-h",
                "127.0.0.1",
                "-p",
                &port_str,
                "-U",
                PG_USERNAME,
                "-d",
                "postgres",
                "-tAc",
                "SELECT 1 FROM pg_database WHERE datname='monika_trading'",
            ],
            &[("PGPASSWORD", password)],
            Some(pg_bin_dir),
        )?;
        used_restricted |= db_check_out.used_restricted_token;
        if db_check_out.exit_code != 0 {
            return Err(PostgresError::CommandFailed(format!(
                "psql db probe exited {}: {}",
                db_check_out.exit_code, db_check_out.stderr
            )));
        }
        if db_check_out.stdout.trim() != "1" {
            let create_out = self.runner.run_command(
                &psql,
                &[
                    "-w",
                    "-h",
                    "127.0.0.1",
                    "-p",
                    &port_str,
                    "-U",
                    PG_USERNAME,
                    "-d",
                    "postgres",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    "CREATE DATABASE monika_trading;",
                ],
                &[("PGPASSWORD", password)],
                Some(pg_bin_dir),
            )?;
            if create_out.exit_code != 0 {
                return Err(PostgresError::CommandFailed(format!(
                    "CREATE DATABASE exited {}: {}",
                    create_out.exit_code, create_out.stderr
                )));
            }
        }

        let vec_out = self.runner.run_command(
            &psql,
            &[
                "-w",
                "-h",
                "127.0.0.1",
                "-p",
                &port_str,
                "-U",
                PG_USERNAME,
                "-d",
                PG_DATABASE_NAME,
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "CREATE EXTENSION IF NOT EXISTS vector;",
            ],
            &[("PGPASSWORD", password)],
            Some(pg_bin_dir),
        )?;
        if vec_out.exit_code != 0 {
            return Err(PostgresError::CommandFailed(format!(
                "CREATE EXTENSION vector exited {}: {}",
                vec_out.exit_code, vec_out.stderr
            )));
        }

        Ok((used_restricted, Self::build_database_url(port, password)))
    }

    pub fn stop(&self) -> Result<(), PostgresError> {
        let _guard = self
            .lifecycle_lock
            .lock()
            .map_err(|_| PostgresError::Io("Postgres lifecycle lock poisoned".to_string()))?;
        let pgdata = self.active_pgdata.read().ok().and_then(|g| g.clone());
        let bin_dir = self.active_bin_dir.read().ok().and_then(|g| g.clone());
        if let (Some(pgdata_dir), Some(bin)) = (pgdata, bin_dir) {
            let pg_ctl = Self::exe_path(&bin, "pg_ctl");
            let pgdata_str = pgdata_dir.display().to_string();
            let out = self.runner.run_command(
                &pg_ctl,
                &["-D", &pgdata_str, "-m", "fast", "-w", "-t", "15", "stop"],
                &[],
                Some(&bin),
            )?;
            if out.exit_code != 0 {
                // RC-22: Preserve active_pgdata/active_bin_dir so callers can retry stopping.
                return Err(PostgresError::CommandFailed(format!(
                    "pg_ctl stop exited {}: {}",
                    out.exit_code, out.stderr
                )));
            }
        }
        if let Ok(mut g) = self.active_pgdata.write() {
            *g = None;
        }
        if let Ok(mut g) = self.active_bin_dir.write() {
            *g = None;
        }
        self.set_snapshot(PostgresSnapshot {
            status: PostgresStatusKind::Stopped,
            port: None,
            used_restricted_token: false,
            last_error: None,
        });
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    struct RecordedPgCall {
        bin_name: String,
        args: Vec<String>,
        envs: Vec<(String, String)>,
    }

    #[derive(Default)]
    struct MockPgRunner {
        calls: Mutex<Vec<RecordedPgCall>>,
    }

    impl PgCommandRunner for MockPgRunner {
        fn run_command(
            &self,
            bin: &Path,
            args: &[&str],
            envs: &[(&str, &str)],
            _cwd: Option<&Path>,
        ) -> Result<PgCommandOutput, PostgresError> {
            let bin_name = bin
                .file_name()
                .map(|s| s.to_string_lossy().into_owned())
                .unwrap_or_default();
            let args_vec: Vec<String> = args.iter().map(|s| (*s).to_string()).collect();
            let envs_vec: Vec<(String, String)> = envs
                .iter()
                .map(|(k, v)| ((*k).to_string(), (*v).to_string()))
                .collect();

            if bin_name.starts_with("initdb") {
                if let Some(idx) = args_vec.iter().position(|a| a == "-D") {
                    let pgdata = PathBuf::from(&args_vec[idx + 1]);
                    fs::write(pgdata.join("PG_VERSION"), "16\n").unwrap();
                }
            }

            self.calls.lock().unwrap().push(RecordedPgCall {
                bin_name,
                args: args_vec,
                envs: envs_vec,
            });
            Ok(PgCommandOutput {
                exit_code: 0,
                stdout: String::new(),
                stderr: String::new(),
                used_restricted_token: true,
            })
        }
    }

    #[test]
    fn postgres_conf_locks_loopback_and_wal_size_512mb() {
        let conf = render_postgresql_conf(5442);
        assert!(conf.contains("listen_addresses = '127.0.0.1'"));
        assert!(!conf.contains("0.0.0.0"));
        assert!(conf.contains("port = 5442"));
        assert!(conf.contains("max_wal_size = 512MB"));
        assert!(conf.contains("log_rotation_age = 1d"));
        assert!(conf.contains("log_truncate_on_rotation = on"));

        let hba = render_pg_hba_conf();
        assert!(hba.contains("127.0.0.1/32"));
        assert!(hba.contains("scram-sha-256"));
    }

    #[test]
    fn postgres_supervisor_lifecycle_initializes_creates_vector_and_cleans_pwfile() {
        let tmp = tempfile::tempdir().unwrap();
        let pg_bin = tmp.path().join("pg_bin");
        let pgdata = tmp.path().join("pgdata");
        let logs = tmp.path().join("logs");
        fs::create_dir_all(&pg_bin).unwrap();

        let runner = Arc::new(MockPgRunner::default());
        let sup = PostgresSupervisor::with_runner(runner.clone());

        let (port, url) = sup
            .start(&pg_bin, &pgdata, &logs, "pg_secret_pw", (5433, 5499))
            .unwrap();
        assert!((5433..=5499).contains(&port));
        assert_eq!(
            url,
            format!("postgresql+asyncpg://monika:pg_secret_pw@127.0.0.1:{port}/monika_trading")
        );
        assert_eq!(sup.snapshot().status, PostgresStatusKind::Running);
        assert!(sup.snapshot().used_restricted_token);

        // Temp password file must be cleaned up immediately
        let leftover_tmp: Vec<_> = fs::read_dir(&logs)
            .unwrap()
            .filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().contains(".pgpass_init_"))
            .collect();
        assert!(leftover_tmp.is_empty());

        // postgresql.conf & pg_hba.conf must exist with right port
        let conf_disk = fs::read_to_string(pgdata.join("postgresql.conf")).unwrap();
        assert!(conf_disk.contains(&format!("port = {port}")));
        assert!(pgdata.join("pg_hba.conf").is_file());

        sup.stop().unwrap();
        assert_eq!(sup.snapshot().status, PostgresStatusKind::Stopped);

        let calls = runner.calls.lock().unwrap();
        assert!(calls[0].bin_name.starts_with("initdb"));
        assert!(calls[1].bin_name.starts_with("pg_ctl"));
        assert!(calls[1].args.contains(&"start".to_string()));
        assert!(calls
            .iter()
            .any(|c| c.args.iter().any(|a| a.contains("CREATE EXTENSION IF NOT EXISTS vector"))));
        assert!(calls.iter().any(|c| {
            c.bin_name.starts_with("psql")
                && c.envs
                    .contains(&("PGPASSWORD".to_string(), "pg_secret_pw".to_string()))
                && !c.args.iter().any(|a| a.contains("pg_secret_pw"))
        }));
        let last = calls.last().unwrap();
        assert!(last.bin_name.starts_with("pg_ctl"));
        assert!(last.args.contains(&"stop".to_string()));
        assert!(last.args.contains(&"fast".to_string()));
    }

    #[cfg(windows)]
    #[test]
    fn win32_64bit_restricted_token_primitives_succeed_without_error() {
        let _elevated = win32_token::is_process_elevated().expect("TokenElevation query failed");
        let restricted = win32_token::create_restricted_token()
            .expect("CreateRestrictedToken(DISABLE_MAX_PRIVILEGE) failed");
        assert!(!restricted.0.is_null());

        let cmd_utf16 = win32_token::build_command_line_utf16(
            Path::new(r"C:\Program Files\PostgreSQL\16\bin\pg_ctl.exe"),
            &["-D", r"C:\Users\My User\pgdata", "start"],
        );
        let cmd_str = String::from_utf16_lossy(&cmd_utf16[..cmd_utf16.len() - 1]);
        assert!(cmd_str.contains(r#""C:\Program Files\PostgreSQL\16\bin\pg_ctl.exe""#));
        assert!(cmd_str.contains(r#""C:\Users\My User\pgdata""#));

        let comspec = std::env::var("ComSpec").unwrap_or_else(|_| r"C:\Windows\System32\cmd.exe".to_string());
        let (code, stdout, stderr) = win32_token::spawn_and_wait_win32(
            Path::new(&comspec),
            &["/C", "echo monika_pipe_ok"],
            &[],
            None,
            false,
        )
        .expect("spawn_and_wait_win32 failed");
        assert_eq!(code, 0);
        assert!(stdout.contains("monika_pipe_ok"));
        assert!(stderr.is_empty());
    }
}
