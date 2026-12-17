//! Tauri v2 application entrypoint for Monika Desktop & Mobile shells.

pub mod commands;
pub mod diagnostics;
pub mod keystore;
pub mod mobile;
pub mod pinned_transport;
pub mod pinned_ws;
#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub mod supervisors;
pub mod tray;

use commands::AppBootstrapState;
use keystore::KeystoreService;
use mobile::remote_bridge::MobileBridgeRuntime;
use pinned_transport::ensure_crypto_provider_installed;
use pinned_ws::PinnedWsManager;
use std::sync::Arc;
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use tray::TrayStateMachine;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
use std::path::PathBuf;
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use supervisors::{
    engine_supervisor::{EngineStatusKind, EngineTimingConfig},
    AppSupervisors, DeploymentMode, MonikaHomePaths,
};
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use tauri::{Emitter, Manager, RunEvent, WindowEvent};
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use tauri_plugin_opener::OpenerExt;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
fn resolve_dev_repo_hint(exe_dir: Option<&std::path::Path>) -> Option<PathBuf> {
    if let Some(dir) = exe_dir {
        for ancestor in dir.ancestors() {
            if ancestor.join("pyproject.toml").is_file() {
                return Some(ancestor.to_path_buf());
            }
        }
    }
    #[cfg(debug_assertions)]
    {
        let manifest_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .and_then(|p| p.parent())
            .and_then(|p| p.parent())
            .map(PathBuf::from);
        return manifest_root.filter(|p| p.join("pyproject.toml").is_file());
    }
    #[cfg(not(debug_assertions))]
    {
        None
    }
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
fn format_tray_status_label(snap: &supervisors::SupervisorStatusSnapshot) -> String {
    if snap.deployment_mode == DeploymentMode::RemoteOnly {
        return "Mode: Remote Saja".to_string();
    }
    match snap.engine.status {
        EngineStatusKind::Running => match snap.engine.port {
            Some(p) => format!("Engine: Aktif (Port {p})"),
            None => "Engine: Aktif".to_string(),
        },
        EngineStatusKind::Starting => "Engine: Memulai…".to_string(),
        EngineStatusKind::DegradedRestarting => "Engine: Memulihkan…".to_string(),
        EngineStatusKind::FailedCircuitOpen => "Engine: Gangguan (Buka App)".to_string(),
        EngineStatusKind::Stopped => {
            if snap.last_error.is_some() || snap.postgres.last_error.is_some() {
                "Engine: Gagal Start".to_string()
            } else {
                "Engine: Berhenti".to_string()
            }
        }
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    let monika_paths = {
        let fallback_logs = std::env::temp_dir().join("Monika").join("logs");
        match MonikaHomePaths::resolve(None) {
            Ok(paths) => {
                diagnostics::install_panic_hook(paths.logs_dir());
                paths
            }
            Err(err) => {
                diagnostics::install_panic_hook(fallback_logs.clone());
                let msg = format!("Failed to resolve MONIKA_HOME directory: {err}");
                diagnostics::append_launcher_log(&fallback_logs, "FATAL", &msg);
                diagnostics::show_fatal_startup_dialog("Monika — Startup Error", &msg);
                std::process::exit(1);
            }
        }
    };

    ensure_crypto_provider_installed();

    let keystore = Arc::new(KeystoreService::os_default());
    let bootstrap_state = Arc::new(AppBootstrapState::default());
    let mobile_runtime = Arc::new(MobileBridgeRuntime::new());
    let ws_manager = Arc::new(PinnedWsManager::new());
    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    let tray_state = Arc::new(TrayStateMachine::new(true));

    let builder = tauri::Builder::default();

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    let builder = {
        let tray_for_instance = tray_state.clone();
        builder.plugin(tauri_plugin_single_instance::init(move |app, _argv, _cwd| {
            tray::show_and_focus_main_window(app, &tray_for_instance);
        }))
    };

    let builder = builder
        .plugin(mobile::remote_bridge::init(mobile_runtime.clone()))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_store::Builder::new().build())
        .plugin(tauri_plugin_http::init())
        .plugin(tauri_plugin_websocket::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_os::init())
        .manage(keystore.clone())
        .manage(bootstrap_state.clone())
        .manage(mobile_runtime)
        .manage(ws_manager);

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    {
        let exe_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(PathBuf::from));
        let repo_hint = resolve_dev_repo_hint(exe_dir.as_deref());
        let supervisors = Arc::new(AppSupervisors::new(
            monika_paths.clone(),
            exe_dir,
            repo_hint,
            keystore,
            bootstrap_state.clone(),
            EngineTimingConfig::default(),
        ));

        let tray_for_close = tray_state.clone();
        let tray_for_setup = tray_state.clone();
        let sup_for_setup = supervisors.clone();
        let sup_for_exit = supervisors.clone();
        let logs_dir_for_boot = monika_paths.logs_dir();

        let app_res = builder
            .plugin(tauri_plugin_shell::init())
            .plugin(tauri_plugin_updater::Builder::new().build())
            .manage(tray_state)
            .manage(supervisors)
            .on_window_event(move |window, event| {
                if window.label() == "main" {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        if tray_for_close.on_close_requested() == tray::CloseAction::HideToTray {
                            api.prevent_close();
                            let _ = window.hide();
                        }
                    }
                }
            })
            .setup(move |app| {
                let sup_for_quit = sup_for_setup.clone();
                let quit_handler: tray::QuitHandler<tauri::Wry> = Arc::new(move |app_handle| {
                    let handle = app_handle.clone();
                    let sup = sup_for_quit.clone();
                    if let Some(window) = handle.get_webview_window("main") {
                        let _ = window.hide();
                    }
                    tauri::async_runtime::spawn(async move {
                        sup.graceful_stop_all().await;
                        handle.exit(0);
                    });
                });
                let sup_for_restart = sup_for_setup.clone();
                let restart_handler: tray::TrayActionHandler<tauri::Wry> =
                    Arc::new(move |_app_handle| {
                        let sup = sup_for_restart.clone();
                        tauri::async_runtime::spawn(async move {
                            let _ = sup.restart_all().await;
                        });
                    });
                let sup_for_logs = sup_for_setup.clone();
                let logs_handler: tray::TrayActionHandler<tauri::Wry> =
                    Arc::new(move |app_handle| {
                        let logs_path = sup_for_logs.paths().logs_dir();
                        let _ = std::fs::create_dir_all(&logs_path);
                        let _ = app_handle
                            .opener()
                            .open_path(logs_path.display().to_string(), None::<&str>);
                    });

                let tray_handles = tray::setup_tray(
                    app,
                    tray_for_setup.clone(),
                    quit_handler,
                    restart_handler,
                    logs_handler,
                )?;

                let app_handle = app.handle().clone();
                let status_item = tray_handles.status_item;
                let boot_ref = bootstrap_state.clone();
                sup_for_setup.set_status_observer(Arc::new(move |snap| {
                    let _ = status_item.set_text(format_tray_status_label(&snap));
                    let _ = app_handle.emit("monika://supervisor-status", &snap);
                    if let Some(boot) = boot_ref.get() {
                        let _ = app_handle.emit("monika://bootstrap-ready", &boot);
                    }
                }));

                let sup_for_boot = sup_for_setup.clone();
                let boot_logs_dir = logs_dir_for_boot.clone();
                tauri::async_runtime::spawn(async move {
                    if let Err(err) = sup_for_boot.start_all().await {
                        diagnostics::append_launcher_log(
                            &boot_logs_dir,
                            "ERROR",
                            &format!("Desktop supervisor start_all failed: {err}"),
                        );
                    }
                });
                Ok(())
            })
            .invoke_handler(tauri::generate_handler![
                commands::keystore_get,
                commands::keystore_set,
                commands::keystore_delete,
                commands::get_local_engine_bootstrap,
                commands::pinned_fetch,
                commands::pinned_ws_connect,
                commands::pinned_ws_send,
                commands::pinned_ws_close,
                commands::share_or_save_file,
                commands::mobile_parse_pairing_qr,
                commands::mobile_probe_failover,
                commands::mobile_check_session_lock,
                commands::mobile_lock_session,
                commands::mobile_unlock_session,
                commands::mobile_send_local_notification,
                commands::get_supervisor_status,
                commands::restart_local_supervisors,
                commands::open_logs_dir,
                commands::prepare_for_update,
                commands::configure_vps_autostart,
                commands::ensure_private_lan_firewall,
            ])
            .build(tauri::generate_context!());

        let app = match app_res {
            Ok(a) => a,
            Err(err) => {
                let err_str = format!("Failed building Monika desktop shell: {err}");
                diagnostics::append_launcher_log(&monika_paths.logs_dir(), "FATAL", &err_str);
                diagnostics::show_fatal_startup_dialog(
                    "Monika — Startup Error",
                    &format!(
                        "Monika gagal memulai antarmuka desktop.\n\nDetail: {err}\n\nLog diagnostik:\n{}",
                        monika_paths.logs_dir().join("launcher.log").display()
                    ),
                );
                std::process::exit(1);
            }
        };

        let exit_ran = Arc::new(std::sync::atomic::AtomicBool::new(false));
        app.run(move |_handle, event| {
            if let RunEvent::Exit = event {
                if !exit_ran.swap(true, std::sync::atomic::Ordering::AcqRel) {
                    tauri::async_runtime::block_on(sup_for_exit.graceful_stop_all());
                }
            }
        });
        return;
    };

    #[cfg(any(target_os = "android", target_os = "ios"))]
    builder
        .plugin(tauri_plugin_biometric::init())
        .plugin(tauri_plugin_barcode_scanner::init())
        .invoke_handler(tauri::generate_handler![
            commands::keystore_get,
            commands::keystore_set,
            commands::keystore_delete,
            commands::get_local_engine_bootstrap,
            commands::pinned_fetch,
            commands::pinned_ws_connect,
            commands::pinned_ws_send,
            commands::pinned_ws_close,
            commands::share_or_save_file,
            commands::mobile_parse_pairing_qr,
            commands::mobile_probe_failover,
            commands::mobile_check_session_lock,
            commands::mobile_lock_session,
            commands::mobile_unlock_session,
            commands::mobile_send_local_notification,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Monika mobile shell");
}

#[cfg(test)]
mod tests {
    #[test]
    fn tauri_conf_deserializes_valid_updater_and_binary_name_contract() {
        let raw = include_str!("../tauri.conf.json");
        let root: serde_json::Value =
            serde_json::from_str(raw).expect("tauri.conf.json must be valid JSON");
        assert_eq!(root["mainBinaryName"], "Monika");
        let updater_cfg: tauri_plugin_updater::Config =
            serde_json::from_value(root["plugins"]["updater"].clone())
                .expect("plugins.updater must deserialize cleanly for tauri-plugin-updater");
        assert!(updater_cfg.endpoints.is_empty());

        let csp = root["app"]["security"]["csp"].as_str().unwrap_or_default();
        assert!(
            !csp.split_ascii_whitespace().any(|tok| tok.trim_end_matches(';') == "https:"),
            "CSP must not allow wildcard https:"
        );
        assert!(
            !csp.split_ascii_whitespace().any(|tok| tok.trim_end_matches(';') == "wss:"),
            "CSP must not allow wildcard wss:"
        );

        let cap_raw = include_str!("../capabilities/desktop.json");
        let cap: serde_json::Value =
            serde_json::from_str(cap_raw).expect("capabilities/desktop.json must be valid JSON");
        let perms = cap["permissions"].as_array().expect("desktop permissions must be array");
        assert!(!perms.iter().any(|p| p == "http:default" || p == "websocket:default"));
        assert!(perms.iter().any(|p| p["identifier"] == "fs:scope" && p["deny"].is_array()));
    }
}
