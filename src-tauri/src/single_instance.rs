//! Only one PrintFlow at a time (V3).
//!
//! With the print watch PrintFlow keeps running beside the clock when its
//! window is closed, so starting it again from the Start menu is common. A
//! second PrintFlow would start a second backend on the same shop database.
//! Instead, the second start wakes the first (its window comes to the front)
//! and quits.
//!
//! A named Windows event per data folder: the first PrintFlow creates it and
//! waits on it; a later one finds it already there, sets it and quits. Only
//! this Windows user's session can see it ("Local\" names).

use std::path::Path;

#[cfg(windows)]
use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, WAIT_OBJECT_0};
#[cfg(windows)]
use windows_sys::Win32::System::Threading::{CreateEventW, SetEvent, WaitForSingleObject, INFINITE};
#[cfg(windows)]
use windows_sys::Win32::UI::WindowsAndMessaging::{AllowSetForegroundWindow, ASFW_ANY};

pub enum Instance {
    /// This is the only PrintFlow: call `listen` to hear later starts.
    First(Waker),
    /// Another PrintFlow is running and was woken: quit now.
    Second,
}

/// The event's name for a data folder: the same folder always gives the same
/// name, so an installed PrintFlow and a development build on another folder
/// do not stop each other.
pub fn event_name(data_dir: &Path) -> String {
    // FNV-1a over the lowercased path (Windows paths ignore case).
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in data_dir.to_string_lossy().to_lowercase().bytes() {
        hash ^= u64::from(byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("Local\\PrintFlow-{hash:016x}")
}

#[cfg(windows)]
pub struct Waker(HANDLE);

// The handle is only waited on, from one thread.
#[cfg(windows)]
unsafe impl Send for Waker {}

#[cfg(windows)]
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
pub fn claim(data_dir: &Path) -> Instance {
    let name = wide(&event_name(data_dir));
    // Auto-reset: each SetEvent wakes the waiting thread once.
    let handle = unsafe { CreateEventW(std::ptr::null(), 0, 0, name.as_ptr()) };
    let already = unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
    if handle.is_null() {
        // Windows could not make it: run as usual rather than not at all.
        crate::desktop_log::warn("Could not check for another running PrintFlow");
        return Instance::First(Waker(std::ptr::null_mut()));
    }
    if already {
        unsafe {
            // Let the first PrintFlow bring its window to the front.
            AllowSetForegroundWindow(ASFW_ANY);
            SetEvent(handle);
            CloseHandle(handle);
        }
        return Instance::Second;
    }
    Instance::First(Waker(handle))
}

#[cfg(windows)]
impl Waker {
    /// Calls `woken` (on a background thread) each time PrintFlow is started again.
    pub fn listen(self, woken: impl Fn() + Send + 'static) {
        if self.0.is_null() {
            return;
        }
        std::thread::spawn(move || {
            let waker = self;
            while unsafe { WaitForSingleObject(waker.0, INFINITE) } == WAIT_OBJECT_0 {
                woken();
            }
        });
    }
}

#[cfg(not(windows))]
pub struct Waker;

#[cfg(not(windows))]
pub fn claim(_data_dir: &Path) -> Instance {
    Instance::First(Waker)
}

#[cfg(not(windows))]
impl Waker {
    pub fn listen(self, _woken: impl Fn() + Send + 'static) {}
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;
    use std::time::{Duration, Instant};

    #[test]
    fn the_same_folder_gives_the_same_name_whatever_its_case() {
        let a = event_name(Path::new(r"C:\Users\Ama\AppData\Local\com.printflow.app"));
        assert_eq!(a, event_name(Path::new(r"c:\users\ama\appdata\local\COM.PRINTFLOW.APP")));
        assert_ne!(a, event_name(Path::new(r"C:\Temp\printflow-test")));
        assert!(a.starts_with("Local\\PrintFlow-") && a.len() == "Local\\PrintFlow-".len() + 16);
    }

    #[test]
    fn a_second_start_wakes_the_first_and_is_told_to_quit() {
        let folder = std::env::temp_dir().join(format!("printflow-single-instance-{}", std::process::id()));
        let first = match claim(&folder) {
            Instance::First(waker) => waker,
            Instance::Second => panic!("nothing else is running on this folder"),
        };
        let woken = Arc::new(AtomicUsize::new(0));
        let counter = Arc::clone(&woken);
        first.listen(move || {
            counter.fetch_add(1, Ordering::SeqCst);
        });
        for expected in 1..=2 {
            assert!(matches!(claim(&folder), Instance::Second));
            let deadline = Instant::now() + Duration::from_secs(5);
            while woken.load(Ordering::SeqCst) < expected && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(10));
            }
            assert_eq!(woken.load(Ordering::SeqCst), expected);
        }
        // Another folder is another PrintFlow.
        let other = std::env::temp_dir().join(format!("printflow-single-instance-other-{}", std::process::id()));
        assert!(matches!(claim(&other), Instance::First(_)));
    }
}
