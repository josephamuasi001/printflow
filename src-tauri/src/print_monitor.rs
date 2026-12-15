use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use serde::Serialize;
use tauri::State;

#[derive(Default)]
pub struct PrintMonitor {
    sessions: Mutex<HashMap<String, MonitorSession>>,
}

struct MonitorSession {
    stop: Arc<AtomicBool>,
    result: Arc<Mutex<Option<SpoolerSubmission>>>,
    thread: JoinHandle<()>,
}

#[derive(Clone, Serialize)]
pub struct SpoolerSubmission {
    pub printer_name: String,
    pub job_id: u32,
}

#[tauri::command]
pub fn start_print_monitor(
    attempt_id: String,
    monitor: State<'_, PrintMonitor>,
) -> Result<(), String> {
    if !valid_attempt_id(&attempt_id) {
        return Err("Invalid print attempt id".to_string());
    }
    let mut sessions = monitor
        .sessions
        .lock()
        .map_err(|_| "Print monitor is unavailable".to_string())?;
    if sessions.contains_key(&attempt_id) {
        return Err("A print monitor is already running for this attempt".to_string());
    }

    let stop = Arc::new(AtomicBool::new(false));
    let result = Arc::new(Mutex::new(None));
    let thread_stop = Arc::clone(&stop);
    let thread_result = Arc::clone(&result);
    let thread_attempt = attempt_id.clone();
    let thread = thread::Builder::new()
        .name("printflow-spooler-monitor".to_string())
        .spawn(move || {
            for _ in 0..1_500 {
                if thread_stop.load(Ordering::Relaxed) {
                    break;
                }
                #[cfg(windows)]
                if let Some(submission) = windows_spooler::find_submission(&thread_attempt) {
                    if let Ok(mut found) = thread_result.lock() {
                        *found = Some(submission);
                    }
                    break;
                }
                thread::sleep(Duration::from_millis(200));
            }
        })
        .map_err(|_| "Could not start the Windows print monitor".to_string())?;

    sessions.insert(
        attempt_id,
        MonitorSession {
            stop,
            result,
            thread,
        },
    );
    Ok(())
}

#[tauri::command]
pub fn finish_print_monitor(
    attempt_id: String,
    monitor: State<'_, PrintMonitor>,
) -> Result<Option<SpoolerSubmission>, String> {
    let session = monitor
        .sessions
        .lock()
        .map_err(|_| "Print monitor is unavailable".to_string())?
        .remove(&attempt_id)
        .ok_or_else(|| "No print monitor was started for this attempt".to_string())?;
    session.stop.store(true, Ordering::Relaxed);
    session
        .thread
        .join()
        .map_err(|_| "The Windows print monitor did not stop cleanly".to_string())?;
    session
        .result
        .lock()
        .map_err(|_| "Print monitor result is unavailable".to_string())
        .map(|result| result.clone())
}

fn valid_attempt_id(value: &str) -> bool {
    value.len() == 36
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() || byte == b'-')
}

#[cfg(windows)]
mod windows_spooler {
    use std::ptr::{null, null_mut};
    use std::slice;

    use windows_sys::Win32::Graphics::Printing::{
        ClosePrinter, EnumJobsW, EnumPrintersW, OpenPrinterW, JOB_INFO_1W,
        PRINTER_ENUM_CONNECTIONS, PRINTER_ENUM_LOCAL, PRINTER_HANDLE, PRINTER_INFO_1W,
    };

    use super::SpoolerSubmission;

    pub fn find_submission(attempt_id: &str) -> Option<SpoolerSubmission> {
        let printers = enumerate_printers();
        for printer_name in printers {
            if let Some(job) = find_job(&printer_name, attempt_id) {
                return Some(job);
            }
        }
        None
    }

    fn enumerate_printers() -> Vec<String> {
        let mut needed = 0;
        let mut returned = 0;
        let flags = PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS;
        unsafe {
            EnumPrintersW(flags, null(), 1, null_mut(), 0, &mut needed, &mut returned);
            if needed == 0 {
                return Vec::new();
            }
            let mut buffer = vec![0_u8; needed as usize];
            if EnumPrintersW(
                flags,
                null(),
                1,
                buffer.as_mut_ptr(),
                needed,
                &mut needed,
                &mut returned,
            ) == 0
            {
                return Vec::new();
            }
            let rows =
                slice::from_raw_parts(buffer.as_ptr().cast::<PRINTER_INFO_1W>(), returned as usize);
            rows.iter()
                .filter_map(|row| wide_string(row.pName))
                .collect()
        }
    }

    fn find_job(printer_name: &str, attempt_id: &str) -> Option<SpoolerSubmission> {
        let wide_name: Vec<u16> = printer_name.encode_utf16().chain(Some(0)).collect();
        let mut printer = PRINTER_HANDLE::default();
        unsafe {
            if OpenPrinterW(wide_name.as_ptr(), &mut printer, null()) == 0 {
                return None;
            }
            let mut needed = 0;
            let mut returned = 0;
            EnumJobsW(
                printer,
                0,
                256,
                1,
                null_mut(),
                0,
                &mut needed,
                &mut returned,
            );
            if needed == 0 {
                ClosePrinter(printer);
                return None;
            }
            let mut buffer = vec![0_u8; needed as usize];
            if EnumJobsW(
                printer,
                0,
                256,
                1,
                buffer.as_mut_ptr(),
                needed,
                &mut needed,
                &mut returned,
            ) == 0
            {
                ClosePrinter(printer);
                return None;
            }
            let rows =
                slice::from_raw_parts(buffer.as_ptr().cast::<JOB_INFO_1W>(), returned as usize);
            let target = attempt_id.to_ascii_lowercase();
            let found = rows.iter().find_map(|job| {
                let document = wide_string(job.pDocument)?;
                if !document.to_ascii_lowercase().contains(&target) {
                    return None;
                }
                Some(SpoolerSubmission {
                    printer_name: wide_string(job.pPrinterName)
                        .unwrap_or_else(|| printer_name.to_string()),
                    job_id: job.JobId,
                })
            });
            ClosePrinter(printer);
            found
        }
    }

    unsafe fn wide_string(pointer: *mut u16) -> Option<String> {
        if pointer.is_null() {
            return None;
        }
        let mut length = 0;
        while length < 32_768 && unsafe { *pointer.add(length) } != 0 {
            length += 1;
        }
        if length == 32_768 {
            return None;
        }
        let value = unsafe { slice::from_raw_parts(pointer, length) };
        Some(String::from_utf16_lossy(value))
    }
}
