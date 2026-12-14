//! Small log file for the desktop shell: <app data>/logs/desktop.log.
//!
//! The backend has its own log (backend.log). This one records what the Tauri
//! side sees: starting/stopping the backend, startup failures and the
//! backend's last error output when it fails before its own logging is ready.
//!
//! Never pass the API token to these functions.

use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

use windows_sys::Win32::Foundation::SYSTEMTIME;
use windows_sys::Win32::System::SystemInformation::GetLocalTime;

const FILE_NAME: &str = "desktop.log";
/// When the log is bigger than this at startup, it is moved to desktop.log.1.
const MAX_BYTES: u64 = 5 * 1024 * 1024;

static LOG_FILE: OnceLock<Mutex<File>> = OnceLock::new();

/// Open the log file. If this fails, messages still go to stderr.
pub fn init(log_dir: &Path) -> std::io::Result<PathBuf> {
    fs::create_dir_all(log_dir)?;
    let path = log_dir.join(FILE_NAME);
    if fs::metadata(&path).map(|m| m.len() > MAX_BYTES).unwrap_or(false) {
        let _ = fs::rename(&path, log_dir.join(format!("{FILE_NAME}.1")));
    }
    let file = OpenOptions::new().create(true).append(true).open(&path)?;
    let _ = LOG_FILE.set(Mutex::new(file));
    Ok(path)
}

fn timestamp() -> String {
    let mut t = SYSTEMTIME::default();
    // SAFETY: GetLocalTime only writes into the struct we pass.
    unsafe { GetLocalTime(&mut t) };
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02},{:03}",
        t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond, t.wMilliseconds
    )
}

pub fn write(level: &str, message: &str) {
    // Same layout as backend.log so the two files are easy to compare.
    let line = format!("{} {:<8} [desktop] {}\n", timestamp(), level, message);
    if cfg!(debug_assertions) {
        eprint!("{line}");
    }
    if let Some(file) = LOG_FILE.get() {
        let mut file = file.lock().unwrap_or_else(|e| e.into_inner());
        let _ = file.write_all(line.as_bytes());
    }
}

pub fn info(message: &str) {
    write("INFO", message);
}

pub fn warn(message: &str) {
    write("WARNING", message);
}

pub fn error(message: &str) {
    write("ERROR", message);
}
