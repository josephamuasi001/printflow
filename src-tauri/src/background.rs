//! PrintFlow keeps watching prints in the background (V3).
//!
//! - **Beside the clock.** Closing the window only hides it; PrintFlow (and
//!   with it the print watch) keeps running, shown by its icon beside the
//!   clock. Clicking the icon opens the window again; its menu can close
//!   PrintFlow for real, which the print watch records ("PrintFlow was
//!   closed").
//! - **Starts with Windows.** An installed PrintFlow puts itself in this
//!   Windows user's start-up list (HKCU\...\Run), started with
//!   `--background`: watching from sign-in, window hidden until opened.
//!   Development builds never touch the start-up list. Turning it off in Task
//!   Manager's Startup apps is respected (Windows keeps that choice apart).

use std::path::Path;

use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Runtime, Window, WindowEvent};

pub const BACKGROUND_FLAG: &str = "--background";
const MAIN_WINDOW: &str = "main";
#[cfg_attr(debug_assertions, allow(dead_code))] // used by installed builds only
const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg_attr(debug_assertions, allow(dead_code))] // used by installed builds only
const RUN_VALUE: &str = "PrintFlow";

/// Was PrintFlow started by Windows at sign-in (window stays hidden)?
pub fn started_in_background() -> bool {
    std::env::args().skip(1).any(|arg| arg == BACKGROUND_FLAG)
}

/// Show the window and bring it to the front.
pub fn show_main<R: Runtime>(app: &AppHandle<R>) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// Closing the window hides it: PrintFlow keeps watching prints.
pub fn on_window_event<R: Runtime>(window: &Window<R>, event: &WindowEvent) {
    if let WindowEvent::CloseRequested { api, .. } = event {
        if window.label() == MAIN_WINDOW {
            api.prevent_close();
            let _ = window.hide();
        }
    }
}

/// The icon beside the clock, with "Open PrintFlow" and "Close PrintFlow".
pub fn install_tray<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "Open PrintFlow", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Close PrintFlow (stops watching prints)", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &quit])?;
    let mut tray = TrayIconBuilder::with_id("printflow")
        .tooltip("PrintFlow - watching prints")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => show_main(app),
            "quit" => {
                crate::desktop_log::info("PrintFlow closed from the icon beside the clock");
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                show_main(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

/// The start-up command: the program, quoted, then `--background`.
#[cfg_attr(debug_assertions, allow(dead_code))] // used by installed builds only
pub fn start_up_command(exe: &Path) -> String {
    format!("\"{}\" {BACKGROUND_FLAG}", exe.display())
}

#[cfg_attr(debug_assertions, allow(dead_code))] // used by installed builds only
#[cfg(windows)]
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg_attr(debug_assertions, allow(dead_code))] // used by installed builds only
/// Write `value` = `data` (text) under HKEY_CURRENT_USER\`key`.
#[cfg(windows)]
fn set_user_text(key: &str, value: &str, data: &str) -> Result<(), String> {
    use windows_sys::Win32::System::Registry::{RegSetKeyValueW, HKEY_CURRENT_USER, REG_SZ};
    let (key, value, data) = (wide(key), wide(value), wide(data));
    let bytes = u32::try_from(data.len() * 2).map_err(|_| "too long".to_string())?;
    let status = unsafe { RegSetKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), value.as_ptr(), REG_SZ, data.as_ptr().cast(), bytes) };
    if status == 0 { Ok(()) } else { Err(format!("Windows error {status}")) }
}

#[cfg_attr(debug_assertions, allow(dead_code))] // used by installed builds only
/// Put PrintFlow in this user's start-up list (installed PrintFlow only).
#[cfg(windows)]
pub fn start_with_windows() {
    let exe = match std::env::current_exe() {
        Ok(exe) => exe,
        Err(error) => {
            crate::desktop_log::warn(&format!("Could not find PrintFlow's own program for start-up: {error}"));
            return;
        }
    };
    match set_user_text(RUN_KEY, RUN_VALUE, &start_up_command(&exe)) {
        Ok(()) => crate::desktop_log::info("PrintFlow starts with Windows"),
        Err(error) => crate::desktop_log::warn(&format!("Could not add PrintFlow to the Windows start-up list: {error}")),
    }
}

#[cfg(not(windows))]
pub fn start_with_windows() {}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    use windows_sys::Win32::System::Registry::{RegDeleteTreeW, RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_SZ};

    fn read_user_text(key: &str, value: &str) -> Option<String> {
        let (key, value) = (wide(key), wide(value));
        let mut buffer = vec![0u16; 1024];
        let mut bytes = (buffer.len() * 2) as u32;
        let status = unsafe {
            RegGetValueW(HKEY_CURRENT_USER, key.as_ptr(), value.as_ptr(), RRF_RT_REG_SZ, std::ptr::null_mut(), buffer.as_mut_ptr().cast(), &mut bytes)
        };
        if status != 0 {
            return None;
        }
        let length = buffer.iter().position(|&c| c == 0).unwrap_or(buffer.len());
        Some(String::from_utf16_lossy(&buffer[..length]))
    }

    #[test]
    fn the_start_up_command_quotes_the_program_and_starts_hidden() {
        let exe = Path::new(r"C:\Program Files\PrintFlow\printflow.exe");
        assert_eq!(start_up_command(exe), r#""C:\Program Files\PrintFlow\printflow.exe" --background"#);
    }

    #[test]
    fn a_start_up_entry_is_written_where_windows_reads_it() {
        // A throwaway key, never the real start-up list.
        let key = format!(r"Software\PrintFlow-test-{}", std::process::id());
        let command = start_up_command(Path::new(r"C:\Program Files\PrintFlow\printflow.exe"));
        set_user_text(&key, RUN_VALUE, &command).unwrap();
        assert_eq!(read_user_text(&key, RUN_VALUE).as_deref(), Some(command.as_str()));
        set_user_text(&key, RUN_VALUE, "changed").unwrap();
        assert_eq!(read_user_text(&key, RUN_VALUE).as_deref(), Some("changed"));
        let wide_key = wide(&key);
        assert_eq!(unsafe { RegDeleteTreeW(HKEY_CURRENT_USER, wide_key.as_ptr()) }, 0);
        assert_eq!(read_user_text(&key, RUN_VALUE), None);
    }
}
