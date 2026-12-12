//! Launcher diagnostics: bounded log writer (`launcher.log`), secret redaction,
//! panic hook, and native Windows fatal startup dialog (never fail silently).

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_LAUNCHER_LOG_BYTES: u64 = 5 * 1024 * 1024;
const SECRET_PREFIXES: [&str; 7] = ["mkl_", "mkd_", "pg_", "Bearer ", "bearer ", "AIza", "sk-"];

static LOG_WRITE_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
static PANIC_HOOK_INSTALLED: OnceLock<PathBuf> = OnceLock::new();

fn write_lock() -> &'static Mutex<()> {
    LOG_WRITE_LOCK.get_or_init(|| Mutex::new(()))
}

/// Redact high-entropy secrets/tokens before persisting diagnostics to `launcher.log`.
pub fn redact_sensitive_text(input: &str) -> String {
    let mut output = input.to_string();
    for prefix in SECRET_PREFIXES {
        let mut search_from = 0usize;
        while let Some(rel_pos) = output[search_from..].find(prefix) {
            let pos = search_from + rel_pos;
            let tail = &output[pos + prefix.len()..];
            let token_len = tail
                .find(|c: char| {
                    c.is_whitespace() || matches!(c, ',' | ';' | '"' | '\'' | ')' | '&' | '=')
                })
                .unwrap_or(tail.len());
            let end = pos + prefix.len() + token_len;
            output.replace_range(pos..end, "[REDACTED]");
            search_from = (pos + "[REDACTED]".len()).min(output.len());
        }
    }
    output
}

fn rotate_if_oversized(log_path: &Path, max_bytes: u64) {
    let Ok(meta) = fs::metadata(log_path) else {
        return;
    };
    if meta.len() < max_bytes {
        return;
    }
    let backup = log_path.with_extension("log.1");
    let _ = fs::remove_file(&backup);
    let _ = fs::rename(log_path, &backup);
}

fn epoch_secs_string() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

pub fn append_launcher_log_with_cap(
    logs_dir: &Path,
    level: &str,
    message: &str,
    max_bytes: u64,
) {
    let _guard = write_lock().lock();
    if fs::create_dir_all(logs_dir).is_err() {
        return;
    }
    let log_path = logs_dir.join("launcher.log");
    rotate_if_oversized(&log_path, max_bytes);

    let clean_msg = redact_sensitive_text(message).replace(['\r', '\n'], " ");
    let line = format!("[{}] [{}] {}\n", epoch_secs_string(), level, clean_msg);
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&log_path) {
        let _ = file.write_all(line.as_bytes());
    }
}

pub fn append_launcher_log(logs_dir: &Path, level: &str, message: &str) {
    append_launcher_log_with_cap(logs_dir, level, message, MAX_LAUNCHER_LOG_BYTES);
}

#[cfg(windows)]
pub fn show_fatal_startup_dialog(title: &str, body: &str) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK};

    let title_w: Vec<u16> = title.encode_utf16().chain(Some(0)).collect();
    let body_w: Vec<u16> = body.encode_utf16().chain(Some(0)).collect();
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            body_w.as_ptr(),
            title_w.as_ptr(),
            MB_OK | MB_ICONERROR,
        );
    }
}

#[cfg(not(windows))]
pub fn show_fatal_startup_dialog(title: &str, body: &str) {
    eprintln!("[FATAL] {title}: {body}");
}

/// Install a process-wide panic hook writing redacted panic details to `launcher.log`
/// and surfacing a Windows MessageBox so GUI-subsystem crashes never exit silently.
pub fn install_panic_hook(logs_dir: PathBuf) {
    let mut installed_now = false;
    PANIC_HOOK_INSTALLED.get_or_init(|| {
        installed_now = true;
        logs_dir.clone()
    });
    if !installed_now {
        return;
    }

    let prev = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let msg = if let Some(s) = info.payload().downcast_ref::<&str>() {
            (*s).to_string()
        } else if let Some(s) = info.payload().downcast_ref::<String>() {
            s.clone()
        } else {
            "Unknown panic".to_string()
        };
        let loc = info
            .location()
            .map(|l| format!("{}:{}:{}", l.file(), l.line(), l.column()))
            .unwrap_or_else(|| "<unknown>".to_string());
        let full = format!("PANIC at {loc}: {msg}");
        append_launcher_log(&logs_dir, "PANIC", &full);

        #[cfg(all(windows, not(test)))]
        {
            let log_file = logs_dir.join("launcher.log");
            let user_msg = format!(
                "Monika mengalami kesalahan startup fatal dan tidak dapat melanjutkan.\n\nDetail: {}\n\nLog diagnostik disimpan di:\n{}",
                redact_sensitive_text(&msg),
                log_file.display()
            );
            show_fatal_startup_dialog("Monika — Startup Error", &user_msg);
        }

        prev(info);
    }));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn launcher_log_redacts_secrets_and_rotates_on_size_limit() {
        let tmp = tempfile::tempdir().unwrap();
        let logs = tmp.path().join("logs");

        append_launcher_log_with_cap(
            &logs,
            "ERROR",
            "Auth failed token=mkl_supersecret123 pg=pg_secretpass Bearer abc.def",
            200,
        );
        let first = fs::read_to_string(logs.join("launcher.log")).unwrap();
        assert!(!first.contains("mkl_supersecret123"));
        assert!(!first.contains("pg_secretpass"));
        assert!(!first.contains("abc.def"));
        assert!(first.contains("[REDACTED]"));

        // Second write pushes file past 100 bytes; third write rotates to launcher.log.1
        append_launcher_log_with_cap(&logs, "INFO", &"x".repeat(120), 100);
        append_launcher_log_with_cap(&logs, "INFO", "after-rotate", 100);
        assert!(logs.join("launcher.log").is_file());
        assert!(logs.join("launcher.log.1").is_file());
    }
}
