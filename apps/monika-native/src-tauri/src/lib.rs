//! Tauri v2 application entrypoint for Monika Desktop & Mobile shells.

pub mod commands;
pub mod keystore;
pub mod pinned_transport;
pub mod tray;

use commands::AppBootstrapState;
use keystore::KeystoreService;
use pinned_transport::ensure_crypto_provider_installed;
use std::sync::Arc;
use tray::TrayStateMachine;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
use tauri::WindowEvent;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    ensure_crypto_provider_installed();

    let keystore = Arc::new(KeystoreService::os_default());
    let bootstrap_state = Arc::new(AppBootstrapState::default());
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
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_store::Builder::new().build())
        .plugin(tauri_plugin_http::init())
        .plugin(tauri_plugin_websocket::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_os::init())
        .manage(keystore)
        .manage(bootstrap_state);

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    let builder = {
        let tray_for_close = tray_state.clone();
        let tray_for_setup = tray_state.clone();
        builder
            .plugin(tauri_plugin_shell::init())
            .plugin(tauri_plugin_updater::Builder::new().build())
            .manage(tray_state)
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
                let quit_handler: tray::QuitHandler<tauri::Wry> = Arc::new(|app_handle| {
                    app_handle.exit(0);
                });
                tray::setup_tray(app, tray_for_setup.clone(), quit_handler)?;
                Ok(())
            })
    };

    #[cfg(any(target_os = "android", target_os = "ios"))]
    let builder = builder
        .plugin(tauri_plugin_biometric::init())
        .plugin(tauri_plugin_barcode_scanner::init());

    builder
        .invoke_handler(tauri::generate_handler![
            commands::keystore_get,
            commands::keystore_set,
            commands::keystore_delete,
            commands::get_local_engine_bootstrap,
            commands::pinned_fetch,
            commands::share_or_save_file,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Monika native shell");
}
