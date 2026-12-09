//! Tauri v2 application entrypoint for Monika Desktop & Mobile shells.

pub mod commands;
pub mod keystore;
pub mod mobile;
pub mod pinned_transport;
#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub mod supervisors;
pub mod tray;

use commands::AppBootstrapState;
use keystore::KeystoreService;
use mobile::remote_bridge::MobileBridgeRuntime;
use pinned_transport::ensure_crypto_provider_installed;
use std::sync::Arc;
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use tray::TrayStateMachine;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
use std::path::PathBuf;
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use supervisors::{engine_supervisor::EngineTimingConfig, AppSupervisors, MonikaHomePaths};
#[cfg(not(any(target_os = "android", target_os = "ios")))]
use tauri::{Manager, WindowEvent};

#[cfg(not(any(target_os = "android", target_os = "ios")))]
fn resolve_dev_repo_hint(exe_dir: Option<&std::path::Path>) -> Option<PathBuf> {
    if let Some(dir) = exe_dir {
        for ancestor in dir.ancestors() {
            if ancestor.join("pyproject.toml").is_file() {
                return Some(ancestor.to_path_buf());
            }
        }
    }
    let manifest_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(|p| p.parent())
        .and_then(|p| p.parent())
        .map(PathBuf::from);
    manifest_root.filter(|p| p.join("pyproject.toml").is_file())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    ensure_crypto_provider_installed();

    let keystore = Arc::new(KeystoreService::os_default());
    let bootstrap_state = Arc::new(AppBootstrapState::default());
    let mobile_runtime = Arc::new(MobileBridgeRuntime::new());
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
        .manage(mobile_runtime);

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    let builder = {
        let exe_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(PathBuf::from));
        let repo_hint = resolve_dev_repo_hint(exe_dir.as_deref());
        let monika_paths = MonikaHomePaths::resolve(None)
            .expect("Failed to resolve MONIKA_HOME directory");
        let supervisors = Arc::new(AppSupervisors::new(
            monika_paths,
            exe_dir,
            repo_hint,
            keystore,
            bootstrap_state,
            EngineTimingConfig::default(),
        ));

        let tray_for_close = tray_state.clone();
        let tray_for_setup = tray_state.clone();
        let sup_for_setup = supervisors.clone();

        builder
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
                let sup_for_boot = sup_for_setup.clone();
                tauri::async_runtime::spawn(async move {
                    let _ = sup_for_boot.start_all().await;
                });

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
                tray::setup_tray(app, tray_for_setup.clone(), quit_handler)?;
                Ok(())
            })
            .invoke_handler(tauri::generate_handler![
                commands::keystore_get,
                commands::keystore_set,
                commands::keystore_delete,
                commands::get_local_engine_bootstrap,
                commands::pinned_fetch,
                commands::share_or_save_file,
                commands::mobile_parse_pairing_qr,
                commands::mobile_probe_failover,
                commands::mobile_check_session_lock,
                commands::mobile_lock_session,
                commands::mobile_unlock_session,
                commands::mobile_send_local_notification,
                commands::get_supervisor_status,
                commands::prepare_for_update,
                commands::configure_vps_autostart,
                commands::ensure_private_lan_firewall,
            ])
    };

    #[cfg(any(target_os = "android", target_os = "ios"))]
    let builder = builder
        .plugin(tauri_plugin_biometric::init())
        .plugin(tauri_plugin_barcode_scanner::init())
        .invoke_handler(tauri::generate_handler![
            commands::keystore_get,
            commands::keystore_set,
            commands::keystore_delete,
            commands::get_local_engine_bootstrap,
            commands::pinned_fetch,
            commands::share_or_save_file,
            commands::mobile_parse_pairing_qr,
            commands::mobile_probe_failover,
            commands::mobile_check_session_lock,
            commands::mobile_lock_session,
            commands::mobile_unlock_session,
            commands::mobile_send_local_notification,
        ]);

    builder
        .run(tauri::generate_context!())
        .expect("error while running Monika native shell");
}
