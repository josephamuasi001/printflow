//! Native printing through the Windows print dialog, prefilled with the
//! customer's settings (Guided workflow G1 spike).
//!
//! Not connected to the app's print flow yet: nothing here is registered as
//! a Tauri command. The `print_spike` example (src-tauri/examples) drives it
//! so it can be tested on real printers in isolation.
//!
//! The flow:
//! 1. `printers::prepare_devmode` writes the customer's settings over the
//!    printer's defaults and lets the driver validate them.
//! 2. `printers::show_dialog` opens the system dialog (PrintDlgEx) with
//!    those settings; the operator chooses the printer.
//! 3. `check` compares the chosen printer's capabilities and the settings
//!    the dialog returned with the request. Any difference blocks printing.
//! 4. `job::print_document` draws the pages on the dialog's device context
//!    and `job::snapshot`/`job::watch` follow the job in the spooler.

pub mod job;
pub mod printers;
pub mod render;
pub mod settings;

use windows::Win32::Foundation::HWND;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DestroyWindow, SetForegroundWindow, WS_EX_TOOLWINDOW, WS_POPUP, WS_VISIBLE,
};
use windows::core::w;

use settings::{Capabilities, CopyMaker, DevSettings, Difference, Requested};

/// Every reason the chosen printer and its settings would not give the
/// customer what they asked for (empty: safe to print).
pub fn check(
    requested: &Requested,
    caps: &Capabilities,
    returned: &DevSettings,
    dialog_copies: u32,
    maker: CopyMaker,
) -> Vec<Difference> {
    let mut found = settings::capability_problems(requested, caps);
    for difference in settings::differences(requested, returned, dialog_copies, maker, caps) {
        if !found.iter().any(|known| known.setting == difference.setting) {
            found.push(difference);
        }
    }
    found
}

/// A tiny window to own the dialog when there is no app window (the spike
/// runs from a console). The app will pass its own main window instead.
pub struct OwnerWindow(pub HWND);

impl OwnerWindow {
    pub fn create() -> windows::core::Result<Self> {
        let hwnd = unsafe {
            CreateWindowExW(
                WS_EX_TOOLWINDOW,
                w!("STATIC"),
                w!("PrintFlow print test"),
                WS_POPUP | WS_VISIBLE,
                0,
                0,
                1,
                1,
                None,
                None,
                None,
                None,
            )?
        };
        let _ = unsafe { SetForegroundWindow(hwnd) };
        Ok(OwnerWindow(hwnd))
    }
}

impl Drop for OwnerWindow {
    fn drop(&mut self) {
        let _ = unsafe { DestroyWindow(self.0) };
    }
}
