//! The one-time Windows setup for the print watch (V3).
//!
//! Windows' "run as administrator" prompt starts the backend as the setup
//! helper (backend/app/services/print_watch/setup.py). The Owner/Admin must
//! approve the prompt; PrintFlow never asks for, sees or stores an
//! administrator password. The helper writes what it changed to a file in
//! the shop's data folder; the running backend checks it against Windows and
//! records it (within a minute).

use std::ffi::OsStr;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use tauri::{AppHandle, Manager, State};

use crate::backend::BackendManager;

const SETUP_TIMEOUT: Duration = Duration::from_secs(300);

/// What happened, for the screen (V4).
#[derive(Debug, serde::Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum SetupOutcome {
    /// The helper ran and changed what it could (the backend records the details).
    Done,
    /// It ran but something could not be changed (see the recorded setup).
    DoneWithProblems,
    /// The administrator prompt was answered "No".
    Declined,
}

/// One argument quoted the way Windows programs read their command line.
pub fn quote(argument: &OsStr) -> String {
    let text = argument.to_string_lossy();
    if !text.is_empty() && !text.contains([' ', '\t', '"']) {
        return text.into_owned();
    }
    let mut quoted = String::from("\"");
    let mut backslashes = 0;
    for c in text.chars() {
        match c {
            '\\' => backslashes += 1,
            '"' => {
                quoted.push_str(&"\\".repeat(backslashes * 2 + 1));
                quoted.push('"');
                backslashes = 0;
            }
            _ => {
                quoted.push_str(&"\\".repeat(backslashes));
                quoted.push(c);
                backslashes = 0;
            }
        }
    }
    quoted.push_str(&"\\".repeat(backslashes * 2));
    quoted.push('"');
    quoted
}

#[cfg(windows)]
fn run_as_administrator(program: &OsStr, arguments: &str, folder: Option<&Path>, owner: isize) -> Result<SetupOutcome, String> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_CANCELLED, WAIT_OBJECT_0};
    use windows_sys::Win32::System::Threading::{GetExitCodeProcess, WaitForSingleObject};
    use windows_sys::Win32::UI::Shell::{ShellExecuteExW, SEE_MASK_NOASYNC, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW};
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_HIDE;

    fn wide(text: &OsStr) -> Vec<u16> {
        text.encode_wide().chain(std::iter::once(0)).collect()
    }
    let verb = wide(OsStr::new("runas"));
    let file = wide(program);
    let parameters = wide(OsStr::new(arguments));
    let directory = folder.map(|path| wide(path.as_os_str()));
    let mut info: SHELLEXECUTEINFOW = unsafe { std::mem::zeroed() };
    info.cbSize = std::mem::size_of::<SHELLEXECUTEINFOW>() as u32;
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC;
    info.hwnd = owner as _;
    info.lpVerb = verb.as_ptr();
    info.lpFile = file.as_ptr();
    info.lpParameters = parameters.as_ptr();
    info.lpDirectory = directory.as_ref().map_or(std::ptr::null(), |d| d.as_ptr());
    info.nShow = SW_HIDE;
    if unsafe { ShellExecuteExW(&mut info) } == 0 {
        let error = unsafe { GetLastError() };
        if error == ERROR_CANCELLED {
            return Ok(SetupOutcome::Declined);
        }
        return Err(format!("Windows could not start the setup (error {error})."));
    }
    if info.hProcess.is_null() {
        return Err("Windows started the setup but PrintFlow cannot follow it.".into());
    }
    let finished = unsafe { WaitForSingleObject(info.hProcess, SETUP_TIMEOUT.as_millis() as u32) } == WAIT_OBJECT_0;
    let mut code = 0u32;
    let read = unsafe { GetExitCodeProcess(info.hProcess, &mut code) } != 0;
    unsafe { CloseHandle(info.hProcess) };
    match (finished, read, code) {
        (true, true, 0) => Ok(SetupOutcome::Done),
        (true, true, 1) => Ok(SetupOutcome::DoneWithProblems),
        (false, _, _) => Err("The setup did not finish in time.".into()),
        _ => Err(format!("The setup stopped unexpectedly (code {code}).")),
    }
}

#[cfg(not(windows))]
fn run_as_administrator(_program: &OsStr, _arguments: &str, _folder: Option<&Path>, _owner: isize) -> Result<SetupOutcome, String> {
    Err("The print watch setup is for Windows.".into())
}

/// Start the one-time setup with Windows' administrator prompt and wait for it.
#[tauri::command]
pub async fn print_watch_setup(app: AppHandle, manager: State<'_, Arc<BackendManager>>) -> Result<SetupOutcome, String> {
    let (command, result) = manager.print_watch_setup_command()?;
    if let Some(folder) = result.parent() {
        std::fs::create_dir_all(folder).map_err(|error| format!("Could not prepare the shop's data folder: {error}"))?;
    }
    let program = command.get_program().to_os_string();
    let arguments: Vec<String> = command.get_args().map(quote).collect();
    let folder = command.get_current_dir().map(Path::to_path_buf);
    // The prompt belongs to PrintFlow's window, so it comes to the front.
    #[cfg(windows)]
    let owner = app.get_webview_window("main").and_then(|window| window.hwnd().ok()).map_or(0, |hwnd| hwnd.0 as isize);
    #[cfg(not(windows))]
    let owner = {
        let _ = &app;
        0
    };
    crate::desktop_log::info("Print watch setup: asking Windows for administrator approval");
    let outcome = tauri::async_runtime::spawn_blocking(move || run_as_administrator(&program, &arguments.join(" "), folder.as_deref(), owner))
        .await
        .map_err(|error| error.to_string())??;
    crate::desktop_log::info(&format!("Print watch setup: {outcome:?}"));
    Ok(outcome)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arguments_are_quoted_as_windows_programs_read_them() {
        assert_eq!(quote(OsStr::new("--print-watch-setup")), "--print-watch-setup");
        assert_eq!(
            quote(OsStr::new(r"C:\Users\Ama Mensah\AppData\Local\com.printflow.app\data\print-watch-setup.json")),
            r#""C:\Users\Ama Mensah\AppData\Local\com.printflow.app\data\print-watch-setup.json""#
        );
        assert_eq!(quote(OsStr::new("")), r#""""#);
        assert_eq!(quote(OsStr::new(r"C:\a b\")), r#""C:\a b\\""#);
        assert_eq!(quote(OsStr::new(r#"say "hi""#)), r#""say \"hi\"""#);
    }
}
