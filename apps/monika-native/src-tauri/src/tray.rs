//! System tray state machine and desktop Close-to-Tray integration (G29, G39).

use std::sync::atomic::{AtomicBool, Ordering};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CloseAction {
    HideToTray,
    AllowClose,
}

/// Pure, thread-safe state machine governing Close-to-Tray vs explicit Quit transitions.
#[derive(Debug, Default)]
pub struct TrayStateMachine {
    quitting: AtomicBool,
    window_visible: AtomicBool,
}

impl TrayStateMachine {
    pub fn new(initially_visible: bool) -> Self {
        Self {
            quitting: AtomicBool::new(false),
            window_visible: AtomicBool::new(initially_visible),
        }
    }

    pub fn is_quitting(&self) -> bool {
        self.quitting.load(Ordering::Acquire)
    }

    pub fn is_window_visible(&self) -> bool {
        self.window_visible.load(Ordering::Acquire)
    }

    pub fn request_quit(&self) {
        self.quitting.store(true, Ordering::Release);
    }

    pub fn mark_shown(&self) {
        self.window_visible.store(true, Ordering::Release);
    }

    pub fn on_close_requested(&self) -> CloseAction {
        if self.is_quitting() {
            CloseAction::AllowClose
        } else {
            self.window_visible.store(false, Ordering::Release);
            CloseAction::HideToTray
        }
    }
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub fn show_and_focus_main_window<R: tauri::Runtime>(
    app: &tauri::AppHandle<R>,
    tray_state: &TrayStateMachine,
) {
    use tauri::Manager;
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
        tray_state.mark_shown();
    }
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub type TrayActionHandler<R> = std::sync::Arc<dyn Fn(&tauri::AppHandle<R>) + Send + Sync>;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub type QuitHandler<R> = TrayActionHandler<R>;

#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub struct TrayHandles<R: tauri::Runtime> {
    pub status_item: tauri::menu::MenuItem<R>,
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
pub fn setup_tray<R: tauri::Runtime>(
    app: &tauri::App<R>,
    tray_state: std::sync::Arc<TrayStateMachine>,
    on_quit: QuitHandler<R>,
    on_restart: TrayActionHandler<R>,
    on_open_logs: TrayActionHandler<R>,
) -> tauri::Result<TrayHandles<R>> {
    use tauri::menu::{MenuBuilder, MenuItem, PredefinedMenuItem};
    use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
    use tauri::Manager;

    let open_item = MenuItem::with_id(app, "open", "Buka Monika", true, None::<&str>)?;
    let status_item = MenuItem::with_id(
        app,
        "status",
        "Engine: Memulai…",
        false,
        None::<&str>,
    )?;
    let restart_item = MenuItem::with_id(app, "restart", "Restart Engine Lokal", true, None::<&str>)?;
    let logs_item = MenuItem::with_id(app, "logs", "Buka Folder Log", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItem::with_id(app, "quit", "Keluar Monika", true, None::<&str>)?;

    let menu = MenuBuilder::new(app)
        .items(&[
            &open_item,
            &status_item,
            &restart_item,
            &logs_item,
            &separator,
            &quit_item,
        ])
        .build()?;

    let tray_icon = tauri::image::Image::from_bytes(include_bytes!("../icons/32x32.png"))?;

    let state_for_menu = tray_state.clone();
    let state_for_click = tray_state;
    let quit_cb = on_quit;
    let restart_cb = on_restart;
    let logs_cb = on_open_logs;

    TrayIconBuilder::with_id("monika-tray")
        .icon(tray_icon)
        .menu(&menu)
        .tooltip("Monika Trading Intelligence")
        .show_menu_on_left_click(false)
        .on_menu_event(move |app_handle, event| match event.id().as_ref() {
            "open" => show_and_focus_main_window(app_handle, &state_for_menu),
            "restart" => restart_cb(app_handle),
            "logs" => logs_cb(app_handle),
            "quit" => {
                state_for_menu.request_quit();
                quit_cb(app_handle);
            }
            _ => {}
        })
        .on_tray_icon_event(move |tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_and_focus_main_window(tray.app_handle(), &state_for_click);
            }
        })
        .build(app)?;

    let _ = app.app_handle();
    Ok(TrayHandles { status_item })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn close_hides_to_tray_until_quit_is_requested() {
        let machine = TrayStateMachine::new(true);
        assert!(machine.is_window_visible());
        assert!(!machine.is_quitting());

        assert_eq!(machine.on_close_requested(), CloseAction::HideToTray);
        assert!(!machine.is_window_visible());

        machine.mark_shown();
        assert!(machine.is_window_visible());

        machine.request_quit();
        assert!(machine.is_quitting());
        assert_eq!(machine.on_close_requested(), CloseAction::AllowClose);
    }
}
