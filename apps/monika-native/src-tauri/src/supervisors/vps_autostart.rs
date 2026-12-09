//! Windows VPS Session-1 autostart (Task Scheduler `/it` + AutoLogon), headless service
//! fail-closed guard, and Private-Profile-Only LAN firewall helpers (G20, G47).

use serde::Serialize;
use std::fmt;
use std::path::Path;

pub const DEFAULT_TASK_NAME: &str = "MonikaTradingEngine";
pub const DEFAULT_SERVICE_NAME: &str = "MonikaHeadlessEngine";
pub const DEFAULT_FIREWALL_RULE_NAME: &str = "Monika LAN TLS";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum NetworkProfile {
    Private,
    Public,
    Unknown,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AutologonStatus {
    pub enabled: bool,
    pub username: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AutostartError {
    InvalidArgument(String),
    InteractiveSessionRequired(String),
    InvalidPort(String),
    PlatformUnsupported(String),
    CommandFailed(String),
}

impl fmt::Display for AutostartError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidArgument(msg) => write!(f, "Invalid autostart argument: {msg}"),
            Self::InteractiveSessionRequired(msg) => {
                write!(f, "Interactive Windows Session-1 required: {msg}")
            }
            Self::InvalidPort(msg) => write!(f, "Invalid firewall port: {msg}"),
            Self::PlatformUnsupported(msg) => write!(f, "Platform unsupported: {msg}"),
            Self::CommandFailed(msg) => write!(f, "System command failed: {msg}"),
        }
    }
}

impl std::error::Error for AutostartError {}

pub fn validate_safe_arg(value: &str, field: &str) -> Result<String, AutostartError> {
    let trimmed = value.trim();
    if trimmed.is_empty() || trimmed.len() > 260 {
        return Err(AutostartError::InvalidArgument(format!(
            "{field} must be 1..=260 characters"
        )));
    }
    if trimmed.chars().any(|c| {
        c.is_control()
            || matches!(
                c,
                '&' | '|' | ';' | '`' | '<' | '>' | '"' | '$' | '\r' | '\n' | '\0'
            )
    }) {
        return Err(AutostartError::InvalidArgument(format!(
            "{field} contains forbidden shell/control characters"
        )));
    }
    Ok(trimmed.to_string())
}

pub fn validate_identifier_name(name: &str, field: &str) -> Result<String, AutostartError> {
    let clean = validate_safe_arg(name, field)?;
    if clean.len() > 128 {
        return Err(AutostartError::InvalidArgument(format!(
            "{field} exceeds 128 characters"
        )));
    }
    if !clean
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, ' ' | '-' | '_' | '.'))
    {
        return Err(AutostartError::InvalidArgument(format!(
            "{field} must contain only ASCII alphanumeric characters, spaces, '-', '_', or '.'"
        )));
    }
    Ok(clean)
}

/// Fail-closed parser: if ANY active Windows adapter reports `Public`, classify as `Public`.
pub fn parse_windows_network_profiles(stdout: &str) -> NetworkProfile {
    let mut saw_private = false;
    for raw_line in stdout.lines() {
        let cat = raw_line.trim().to_ascii_lowercase();
        if cat.is_empty() {
            continue;
        }
        if cat == "public" {
            return NetworkProfile::Public;
        }
        if cat == "private" || cat == "domainauthenticated" {
            saw_private = true;
        }
    }
    if saw_private {
        NetworkProfile::Private
    } else {
        NetworkProfile::Unknown
    }
}

pub fn detect_windows_network_profile() -> NetworkProfile {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;

        let output = std::process::Command::new("powershell.exe")
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-NetConnectionProfile | Select-Object -ExpandProperty NetworkCategory",
            ])
            .creation_flags(CREATE_NO_WINDOW)
            .output();

        match output {
            Ok(out) if out.status.success() => {
                let text = String::from_utf8_lossy(&out.stdout);
                parse_windows_network_profiles(&text)
            }
            _ => NetworkProfile::Unknown,
        }
    }
    #[cfg(not(windows))]
    {
        NetworkProfile::Unknown
    }
}

/// Build `schtasks.exe` arguments for Windows Session-1 interactive logon autostart (`/it` — G20).
pub fn build_session1_task_args(
    task_name: &str,
    exe_path: &Path,
    highest_privilege: bool,
) -> Result<Vec<String>, AutostartError> {
    let clean_name = validate_identifier_name(task_name, "task_name")?;
    let exe_str = exe_path
        .to_str()
        .ok_or_else(|| AutostartError::InvalidArgument("Non-UTF8 executable path".to_string()))?;
    let clean_exe = validate_safe_arg(exe_str, "exe_path")?;
    let run_level = if highest_privilege { "HIGHEST" } else { "LIMITED" };

    Ok(vec![
        "/create".to_string(),
        "/tn".to_string(),
        clean_name,
        "/tr".to_string(),
        format!("\"{clean_exe}\" --autostart"),
        "/sc".to_string(),
        "onlogon".to_string(),
        "/delay".to_string(),
        "0000:10".to_string(),
        "/it".to_string(),
        "/rl".to_string(),
        run_level.to_string(),
        "/f".to_string(),
    ])
}

pub fn build_remove_task_args(task_name: &str) -> Result<Vec<String>, AutostartError> {
    let clean_name = validate_identifier_name(task_name, "task_name")?;
    Ok(vec![
        "/delete".to_string(),
        "/tn".to_string(),
        clean_name,
        "/f".to_string(),
    ])
}

pub fn build_query_task_args(task_name: &str) -> Result<Vec<String>, AutostartError> {
    let clean_name = validate_identifier_name(task_name, "task_name")?;
    Ok(vec!["/query".to_string(), "/tn".to_string(), clean_name])
}

/// Build `sc.exe` arguments for headless Session-0 execution; rejects MT5 GUI workloads fail-closed.
pub fn build_headless_service_args(
    service_name: &str,
    bin_path: &Path,
    requires_mt5_gui: bool,
) -> Result<Vec<String>, AutostartError> {
    if requires_mt5_gui {
        return Err(AutostartError::InteractiveSessionRequired(
            "MT5 GUI terminal cannot run reliably in Windows Session-0; use Session-1 Task Scheduler (/it)"
                .to_string(),
        ));
    }
    let clean_name = validate_identifier_name(service_name, "service_name")?;
    let bin_str = bin_path
        .to_str()
        .ok_or_else(|| AutostartError::InvalidArgument("Non-UTF8 binary path".to_string()))?;
    let clean_bin = validate_safe_arg(bin_str, "bin_path")?;

    Ok(vec![
        "create".to_string(),
        clean_name,
        "binPath=".to_string(),
        format!("\"{clean_bin}\" --headless"),
        "start=".to_string(),
        "auto".to_string(),
    ])
}

/// Build `netsh.exe` arguments strictly locked to `profile=private` for LAN TLS (G47).
pub fn build_private_lan_firewall_args(
    rule_name: &str,
    port: u16,
) -> Result<Vec<String>, AutostartError> {
    if port < 1024 {
        return Err(AutostartError::InvalidPort(format!(
            "Port must be unprivileged (>= 1024), got {port}"
        )));
    }
    let clean_name = validate_identifier_name(rule_name, "rule_name")?;
    Ok(vec![
        "advfirewall".to_string(),
        "firewall".to_string(),
        "add".to_string(),
        "rule".to_string(),
        format!("name={clean_name}"),
        "dir=in".to_string(),
        "action=allow".to_string(),
        "protocol=TCP".to_string(),
        format!("localport={port}"),
        "profile=private".to_string(),
    ])
}

pub fn build_remove_firewall_args(rule_name: &str) -> Result<Vec<String>, AutostartError> {
    let clean_name = validate_identifier_name(rule_name, "rule_name")?;
    Ok(vec![
        "advfirewall".to_string(),
        "firewall".to_string(),
        "delete".to_string(),
        "rule".to_string(),
        format!("name={clean_name}"),
    ])
}

/// Build interactive launch args for Sysinternals `Autologon64.exe` (never passes plaintext passwords in argv).
pub fn build_sysinternals_autologon_args(
    username: &str,
    domain: Option<&str>,
) -> Result<Vec<String>, AutostartError> {
    let clean_user = validate_safe_arg(username, "username")?;
    let mut args = vec!["/accepteula".to_string(), clean_user];
    if let Some(dom) = domain.map(str::trim).filter(|s| !s.is_empty()) {
        args.push(validate_safe_arg(dom, "domain")?);
    }
    Ok(args)
}

#[cfg(windows)]
fn read_winlogon_string(
    hkey: windows_sys::Win32::System::Registry::HKEY,
    value_name: &str,
) -> Option<String> {
    use windows_sys::Win32::Foundation::ERROR_SUCCESS;
    use windows_sys::Win32::System::Registry::{RegQueryValueExW, REG_SZ};

    let wide_name: Vec<u16> = value_name.encode_utf16().chain(Some(0)).collect();
    let mut val_type: u32 = 0;
    let mut byte_len: u32 = 0;
    let status = unsafe {
        RegQueryValueExW(
            hkey,
            wide_name.as_ptr(),
            std::ptr::null(),
            &mut val_type,
            std::ptr::null_mut(),
            &mut byte_len,
        )
    };
    if status != ERROR_SUCCESS || val_type != REG_SZ || byte_len == 0 || byte_len > 2048 {
        return None;
    }

    let mut buf = vec![0u8; byte_len as usize];
    let status2 = unsafe {
        RegQueryValueExW(
            hkey,
            wide_name.as_ptr(),
            std::ptr::null(),
            &mut val_type,
            buf.as_mut_ptr(),
            &mut byte_len,
        )
    };
    if status2 != ERROR_SUCCESS {
        return None;
    }
    let words: Vec<u16> = buf[..byte_len as usize]
        .chunks_exact(2)
        .map(|chunk| u16::from_le_bytes([chunk[0], chunk[1]]))
        .take_while(|&w| w != 0)
        .collect();
    Some(String::from_utf16_lossy(&words))
}

/// Read-only inspection of Windows AutoLogon status from Winlogon Registry key.
pub fn read_autologon_status() -> AutologonStatus {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Foundation::ERROR_SUCCESS;
        use windows_sys::Win32::System::Registry::{
            RegCloseKey, RegOpenKeyExW, HKEY_LOCAL_MACHINE, KEY_READ,
        };

        let subkey: Vec<u16> = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"
            .encode_utf16()
            .chain(Some(0))
            .collect();
        let mut hkey: windows_sys::Win32::System::Registry::HKEY = std::ptr::null_mut();
        let status = unsafe { RegOpenKeyExW(HKEY_LOCAL_MACHINE, subkey.as_ptr(), 0, KEY_READ, &mut hkey) };
        if status != ERROR_SUCCESS || hkey.is_null() {
            return AutologonStatus {
                enabled: false,
                username: None,
            };
        }
        let auto_val = read_winlogon_string(hkey, "AutoAdminLogon").unwrap_or_default();
        let username = read_winlogon_string(hkey, "DefaultUserName").filter(|u| !u.trim().is_empty());
        unsafe {
            RegCloseKey(hkey);
        }
        AutologonStatus {
            enabled: auto_val.trim() == "1",
            username,
        }
    }
    #[cfg(not(windows))]
    {
        AutologonStatus {
            enabled: false,
            username: None,
        }
    }
}

pub fn run_system_tool(program: &str, args: &[String]) -> Result<(), AutostartError> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;

        let output = std::process::Command::new(program)
            .args(args)
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .map_err(|err| AutostartError::CommandFailed(format!("{program}: {err}")))?;
        if output.status.success() {
            Ok(())
        } else {
            let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
            let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
            let msg = if stderr.is_empty() { stdout } else { stderr };
            Err(AutostartError::CommandFailed(format!(
                "{program} exited with {:?}: {msg}",
                output.status.code()
            )))
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (program, args);
        Err(AutostartError::PlatformUnsupported(
            "Windows VPS autostart and firewall tools require Windows".to_string(),
        ))
    }
}

pub fn install_session1_autostart(
    exe_path: &Path,
    highest_privilege: bool,
) -> Result<Vec<String>, AutostartError> {
    let args = build_session1_task_args(DEFAULT_TASK_NAME, exe_path, highest_privilege)?;
    run_system_tool("schtasks.exe", &args)?;
    Ok(args)
}

pub fn ensure_private_lan_firewall_rule(port: u16) -> Result<Vec<String>, AutostartError> {
    if detect_windows_network_profile() == NetworkProfile::Public {
        return Err(AutostartError::CommandFailed(
            "Refusing to add LAN firewall rule while an active Windows network adapter is Public"
                .to_string(),
        ));
    }
    let args = build_private_lan_firewall_args(DEFAULT_FIREWALL_RULE_NAME, port)?;
    run_system_tool("netsh.exe", &args)?;
    Ok(args)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn network_profile_parser_is_fail_closed_on_any_public_adapter() {
        assert_eq!(parse_windows_network_profiles("Private\r\n"), NetworkProfile::Private);
        assert_eq!(
            parse_windows_network_profiles("DomainAuthenticated\nPrivate\n"),
            NetworkProfile::Private
        );
        assert_eq!(
            parse_windows_network_profiles("Private\nPublic\n"),
            NetworkProfile::Public
        );
        assert_eq!(parse_windows_network_profiles(""), NetworkProfile::Unknown);
        assert_eq!(
            parse_windows_network_profiles("UnexpectedValue"),
            NetworkProfile::Unknown
        );
    }

    #[test]
    fn session1_task_builder_enforces_interactive_it_and_rejects_injection() {
        let exe = PathBuf::from(r"C:\Users\Owner\AppData\Local\Programs\Monika\Monika.exe");
        let args = build_session1_task_args(DEFAULT_TASK_NAME, &exe, true).unwrap();
        assert!(args.contains(&"/it".to_string()));
        assert!(args.contains(&"onlogon".to_string()));
        assert!(args.contains(&"0000:10".to_string()));
        assert!(args.contains(&"HIGHEST".to_string()));
        assert!(args
            .iter()
            .any(|a| a.contains("Monika.exe\" --autostart")));

        let bad_exe = PathBuf::from(r"C:\bad\Monika.exe & calc.exe");
        assert!(matches!(
            build_session1_task_args(DEFAULT_TASK_NAME, &bad_exe, false),
            Err(AutostartError::InvalidArgument(_))
        ));
        assert!(matches!(
            build_session1_task_args("bad;name", &exe, false),
            Err(AutostartError::InvalidArgument(_))
        ));
    }

    #[test]
    fn headless_service_rejects_mt5_gui_and_accepts_pure_headless() {
        let exe = PathBuf::from(r"C:\Monika\Monika.exe");
        assert!(matches!(
            build_headless_service_args(DEFAULT_SERVICE_NAME, &exe, true),
            Err(AutostartError::InteractiveSessionRequired(_))
        ));

        let ok = build_headless_service_args(DEFAULT_SERVICE_NAME, &exe, false).unwrap();
        assert_eq!(ok[0], "create");
        assert!(ok.iter().any(|s| s.contains("--headless")));
    }

    #[test]
    fn firewall_rule_locks_profile_private_only_and_guards_ports() {
        assert!(matches!(
            build_private_lan_firewall_args(DEFAULT_FIREWALL_RULE_NAME, 80),
            Err(AutostartError::InvalidPort(_))
        ));
        let args = build_private_lan_firewall_args(DEFAULT_FIREWALL_RULE_NAME, 8443).unwrap();
        assert!(args.contains(&"localport=8443".to_string()));
        assert!(args.contains(&"profile=private".to_string()));
        assert!(!args.iter().any(|a| a.contains("public") || a.contains("any")));
    }

    #[test]
    fn autologon_registry_probe_and_arg_builder_work_safely() {
        let args = build_sysinternals_autologon_args("trader_vps", Some("WORKGROUP")).unwrap();
        assert_eq!(args, vec!["/accepteula", "trader_vps", "WORKGROUP"]);
        assert!(build_sysinternals_autologon_args("bad|user", None).is_err());

        // Read-only HKLM Winlogon query must never panic
        let _status = read_autologon_status();
    }
}
