//! Printers, their capabilities, DEVMODE settings and the system print dialog.

use windows::Win32::Foundation::{GlobalFree, HGLOBAL, HWND};
use windows::Win32::Graphics::Gdi::{
    DEVMODEW, DM_COLLATE, DM_COLOR, DM_COPIES, DM_DUPLEX, DM_FORMNAME, DM_IN_BUFFER, DM_ORIENTATION, DM_OUT_BUFFER,
    DM_PAPERSIZE, DMCOLLATE_TRUE, DEVMODE_COLOR, DEVMODE_DUPLEX, HDC, CreateDCW, DeleteDC,
};
use windows::Win32::Graphics::Printing::{
    ClosePrinter, DocumentPropertiesW, EnumPrintersW, GetDefaultPrinterW, OpenPrinterW, PRINTER_ENUM_CONNECTIONS,
    PRINTER_ENUM_LOCAL, PRINTER_HANDLE, PRINTER_INFO_4W,
};
use windows::Win32::Storage::Xps::{
    DC_COLORDEVICE, DC_COPIES, DC_DUPLEX, DC_PAPERNAMES, DC_PAPERS, DeviceCapabilitiesW,
};
use windows::Win32::System::Memory::{GMEM_MOVEABLE, GlobalAlloc, GlobalLock, GlobalSize, GlobalUnlock};
use windows::Win32::UI::Controls::Dialogs::{
    DEVNAMES, PD_HIDEPRINTTOFILE, PD_NOCURRENTPAGE, PD_NOPAGENUMS, PD_NOSELECTION, PD_RESULT_APPLY,
    PD_RESULT_CANCEL, PD_RESULT_PRINT, PD_RETURNDC, PD_USEDEVMODECOPIESANDCOLLATE, PRINTDLGEXW, PRINTDLGW, CommDlgExtendedError, PrintDlgExW, PrintDlgW,
    START_PAGE_GENERAL,
};
use windows::core::{HSTRING, PCWSTR, PWSTR, w};

use super::settings::{Capabilities, DevSettings, Requested};

fn wide_to_string(wide: &[u16]) -> String {
    let end = wide.iter().position(|c| *c == 0).unwrap_or(wide.len());
    String::from_utf16_lossy(&wide[..end])
}

unsafe fn pwstr_to_string(value: PWSTR) -> String {
    if value.is_null() { String::new() } else { unsafe { value.to_string().unwrap_or_default() } }
}

/// The installed printers (local and network connections), by name.
pub fn list_printers() -> windows::core::Result<Vec<String>> {
    let flags = PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS;
    let (mut needed, mut count) = (0u32, 0u32);
    // The first call only reports the size needed (and fails for that reason).
    let _ = unsafe { EnumPrintersW(flags, PCWSTR::null(), 4, None, &mut needed, &mut count) };
    if needed == 0 {
        return Ok(Vec::new());
    }
    let mut buf = vec![0u64; (needed as usize).div_ceil(8)];
    let bytes = unsafe { std::slice::from_raw_parts_mut(buf.as_mut_ptr() as *mut u8, needed as usize) };
    unsafe { EnumPrintersW(flags, PCWSTR::null(), 4, Some(bytes), &mut needed, &mut count)? };
    let infos = unsafe { std::slice::from_raw_parts(buf.as_ptr() as *const PRINTER_INFO_4W, count as usize) };
    Ok(infos.iter().map(|info| unsafe { pwstr_to_string(info.pPrinterName) }).collect())
}

pub fn default_printer() -> Option<String> {
    let mut len = 0u32;
    let _ = unsafe { GetDefaultPrinterW(None, &mut len) };
    if len == 0 {
        return None;
    }
    let mut buf = vec![0u16; len as usize];
    if unsafe { GetDefaultPrinterW(Some(PWSTR(buf.as_mut_ptr())), &mut len) }.as_bool() {
        Some(wide_to_string(&buf))
    } else {
        None
    }
}

/// What the printer's driver says it can do.
pub fn capabilities(printer: &str) -> Capabilities {
    let name = HSTRING::from(printer);
    let cap = |which| unsafe { DeviceCapabilitiesW(&name, PCWSTR::null(), which, None, None) };
    let mut caps = Capabilities {
        printer: printer.to_string(),
        colour: cap(DC_COLORDEVICE) == 1,
        duplex: cap(DC_DUPLEX) == 1,
        max_copies: cap(DC_COPIES).max(0) as u32,
        ..Default::default()
    };
    let count = cap(DC_PAPERS);
    if count > 0 {
        let mut papers = vec![0u16; count as usize];
        unsafe { DeviceCapabilitiesW(&name, PCWSTR::null(), DC_PAPERS, Some(PWSTR(papers.as_mut_ptr())), None) };
        caps.papers = papers.into_iter().map(|code| code as i16).collect();
        // Paper names come as fixed 64-character slots.
        let mut names = vec![0u16; count as usize * 64];
        let got = unsafe {
            DeviceCapabilitiesW(&name, PCWSTR::null(), DC_PAPERNAMES, Some(PWSTR(names.as_mut_ptr())), None)
        };
        if got > 0 {
            caps.paper_names = names.chunks(64).map(wide_to_string).collect();
        }
    }
    caps
}

/// A DEVMODE (printer settings record) held in an 8-byte aligned buffer.
pub struct DevMode {
    buf: Vec<u64>,
}

impl DevMode {
    fn zeroed(len: usize) -> Self {
        DevMode { buf: vec![0u64; len.div_ceil(8).max(std::mem::size_of::<DEVMODEW>().div_ceil(8))] }
    }

    /// Copies a DEVMODE (public part plus the driver's private part).
    ///
    /// # Safety
    /// `ptr` must point to a valid DEVMODEW.
    pub unsafe fn copy_from(ptr: *const DEVMODEW) -> Self {
        let dm = unsafe { &*ptr };
        let len = dm.dmSize as usize + dm.dmDriverExtra as usize;
        let mut out = DevMode::zeroed(len);
        unsafe { std::ptr::copy_nonoverlapping(ptr as *const u8, out.buf.as_mut_ptr() as *mut u8, len) };
        out
    }

    pub fn as_ptr(&self) -> *const DEVMODEW {
        self.buf.as_ptr() as *const DEVMODEW
    }

    fn as_mut_ptr(&mut self) -> *mut DEVMODEW {
        self.buf.as_mut_ptr() as *mut DEVMODEW
    }

    fn dm(&self) -> &DEVMODEW {
        unsafe { &*self.as_ptr() }
    }

    fn dm_mut(&mut self) -> &mut DEVMODEW {
        unsafe { &mut *self.as_mut_ptr() }
    }

    pub fn byte_len(&self) -> usize {
        self.dm().dmSize as usize + self.dm().dmDriverExtra as usize
    }

    /// The settings this DEVMODE marks as set.
    pub fn settings(&self) -> DevSettings {
        read_settings(self.dm())
    }
}

/// Reads the fields PrintFlow cares about, honouring `dmFields`: a field
/// whose bit is clear is reported as unknown, never guessed.
pub fn read_settings(dm: &DEVMODEW) -> DevSettings {
    let fields = dm.dmFields;
    let has = |flag: windows::Win32::Graphics::Gdi::DEVMODE_FIELD_FLAGS| (fields.0 & flag.0) != 0;
    let printer = unsafe { dm.Anonymous1.Anonymous1 };
    let form = wide_to_string(&dm.dmFormName);
    DevSettings {
        device: wide_to_string(&dm.dmDeviceName),
        paper_size: has(DM_PAPERSIZE).then_some(printer.dmPaperSize),
        form_name: (has(DM_FORMNAME) && !form.is_empty()).then_some(form),
        colour: has(DM_COLOR).then_some(dm.dmColor.0),
        duplex: has(DM_DUPLEX).then_some(dm.dmDuplex.0),
        copies: has(DM_COPIES).then_some(printer.dmCopies),
        collate: has(DM_COLLATE).then_some(dm.dmCollate.0),
        orientation: has(DM_ORIENTATION).then_some(printer.dmOrientation),
    }
}

struct Printer(PRINTER_HANDLE);

impl Printer {
    fn open(name: &HSTRING) -> windows::core::Result<Self> {
        let mut handle = PRINTER_HANDLE::default();
        unsafe { OpenPrinterW(name, &mut handle, None)? };
        Ok(Printer(handle))
    }
}

impl Drop for Printer {
    fn drop(&mut self) {
        let _ = unsafe { ClosePrinter(self.0) };
    }
}

/// The printer's own defaults with the customer's settings written over
/// them, then handed back to the driver to validate (DocumentProperties with
/// both buffers). The driver's answer is returned as-is, so that anything the
/// driver refused shows up as a difference rather than being assumed.
pub fn prepare_devmode(printer: &str, requested: &Requested, driver_copies: bool) -> windows::core::Result<DevMode> {
    let name = HSTRING::from(printer);
    let handle = Printer::open(&name)?;
    let size = unsafe { DocumentPropertiesW(None, handle.0, &name, None, None, 0) };
    if size <= 0 {
        return Err(windows::core::Error::from_thread());
    }
    let mut defaults = DevMode::zeroed(size as usize);
    let got = unsafe {
        DocumentPropertiesW(None, handle.0, &name, Some(defaults.as_mut_ptr()), None, DM_OUT_BUFFER.0)
    };
    if got < 0 {
        return Err(windows::core::Error::from_thread());
    }

    {
        let dm = defaults.dm_mut();
        dm.dmFields |= DM_PAPERSIZE | DM_COLOR | DM_DUPLEX | DM_COPIES | DM_COLLATE;
        // The paper is chosen by code; a stale form name must not win over it.
        dm.dmFields.0 &= !DM_FORMNAME.0;
        dm.dmColor = DEVMODE_COLOR(requested.dm_colour());
        dm.dmDuplex = DEVMODE_DUPLEX(requested.dm_duplex());
        dm.dmCollate = DMCOLLATE_TRUE;
        let page = unsafe { &mut dm.Anonymous1.Anonymous1 };
        page.dmPaperSize = requested.paper.dm_code();
        page.dmCopies = if driver_copies { requested.copies as i16 } else { 1 };
    }

    let mut merged = DevMode::zeroed(size as usize);
    let got = unsafe {
        DocumentPropertiesW(
            None,
            handle.0,
            &name,
            Some(merged.as_mut_ptr()),
            Some(defaults.as_ptr()),
            DM_IN_BUFFER.0 | DM_OUT_BUFFER.0,
        )
    };
    if got < 0 {
        return Err(windows::core::Error::from_thread());
    }
    Ok(merged)
}

/// Copies bytes into a movable global memory block (what the dialog wants).
fn global_from(bytes: &[u8]) -> windows::core::Result<HGLOBAL> {
    let handle = unsafe { GlobalAlloc(GMEM_MOVEABLE, bytes.len())? };
    let ptr = unsafe { GlobalLock(handle) };
    if ptr.is_null() {
        let _ = unsafe { GlobalFree(Some(handle)) };
        return Err(windows::core::Error::from_thread());
    }
    unsafe {
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), ptr as *mut u8, bytes.len());
        let _ = GlobalUnlock(handle);
    }
    Ok(handle)
}

/// A DEVNAMES block naming the printer: offsets are in UTF-16 units from the
/// block's start, followed by "winspool", the device name and an empty port.
fn devnames_for(printer: &str) -> Vec<u16> {
    let header = std::mem::size_of::<DEVNAMES>() / 2;
    let driver: Vec<u16> = "winspool".encode_utf16().chain([0]).collect();
    let device: Vec<u16> = printer.encode_utf16().chain([0]).collect();
    let mut out = vec![0u16; header];
    out[0] = header as u16;
    out[1] = (header + driver.len()) as u16;
    out[2] = (header + driver.len() + device.len()) as u16;
    out.extend(driver);
    out.extend(device);
    out.push(0); // empty port name
    out
}

fn devnames_device(handle: HGLOBAL) -> Option<String> {
    if handle.is_invalid() {
        return None;
    }
    let ptr = unsafe { GlobalLock(handle) } as *const u16;
    if ptr.is_null() {
        return None;
    }
    let size = unsafe { GlobalSize(handle) } / 2;
    let words = unsafe { std::slice::from_raw_parts(ptr, size) };
    let name = wide_to_string(&words[words[1] as usize..]);
    let _ = unsafe { GlobalUnlock(handle) };
    Some(name)
}

/// A device context for the printer the operator chose; deleted on drop.
pub struct PrinterDc(pub HDC);

impl Drop for PrinterDc {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            let _ = unsafe { DeleteDC(self.0) };
        }
    }
}

pub enum DialogOutcome {
    Cancelled,
    /// The "Apply" button: settings kept, nothing printed.
    Applied,
    Print {
        printer: String,
        devmode: DevMode,
        /// Copies the dialog left for the application to make itself.
        dialog_copies: u32,
        dc: PrinterDc,
    },
}

/// A device context on `printer` with exactly `devmode` (used by "Reapply":
/// the customer's settings, validated by the chosen printer's driver).
pub fn create_dc(printer: &str, devmode: &DevMode) -> windows::core::Result<PrinterDc> {
    let name = HSTRING::from(printer);
    let dc = unsafe { CreateDCW(w!("WINSPOOL"), &name, PCWSTR::null(), Some(devmode.as_ptr())) };
    if dc.is_invalid() {
        return Err(windows::core::Error::from_thread());
    }
    Ok(PrinterDc(dc))
}

/// Reads the printer name and DEVMODE a dialog left in its handles, then
/// frees both (the dialog may have replaced the ones it was given).
fn take_dialog_handles(dev_mode: HGLOBAL, dev_names: HGLOBAL) -> (Option<String>, Option<DevMode>) {
    let chosen = devnames_device(dev_names);
    let returned = if dev_mode.is_invalid() {
        None
    } else {
        let ptr = unsafe { GlobalLock(dev_mode) } as *const DEVMODEW;
        let copy = (!ptr.is_null()).then(|| unsafe { DevMode::copy_from(ptr) });
        let _ = unsafe { GlobalUnlock(dev_mode) };
        copy
    };
    for handle in [dev_mode, dev_names] {
        if !handle.is_invalid() {
            let _ = unsafe { GlobalFree(Some(handle)) };
        }
    }
    (chosen, returned)
}

/// Which Windows print dialog to open. On current Windows 11 builds,
/// PrintDlgEx shows the modern "Windows Print" dialog; PrintDlg shows the
/// classic one (if Windows still does).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DialogKind {
    Modern,
    Classic,
}

/// Opens the classic print dialog (PrintDlg) on `printer`, prefilled.
pub fn show_classic_dialog(
    owner: HWND,
    printer: &str,
    devmode: &DevMode,
    initial_copies: u32,
    driver_copies: bool,
) -> windows::core::Result<DialogOutcome> {
    let dm_bytes = unsafe { std::slice::from_raw_parts(devmode.as_ptr() as *const u8, devmode.byte_len()) };
    let names = devnames_for(printer);
    let names_bytes = unsafe { std::slice::from_raw_parts(names.as_ptr() as *const u8, names.len() * 2) };

    let mut pd: PRINTDLGW = unsafe { std::mem::zeroed() };
    pd.lStructSize = std::mem::size_of::<PRINTDLGW>() as u32;
    pd.hwndOwner = owner;
    pd.hDevMode = global_from(dm_bytes)?;
    pd.hDevNames = global_from(names_bytes)?;
    pd.Flags = PD_RETURNDC | PD_NOPAGENUMS | PD_NOSELECTION | PD_HIDEPRINTTOFILE;
    if driver_copies {
        pd.Flags |= PD_USEDEVMODECOPIESANDCOLLATE;
    }
    pd.nCopies = initial_copies.min(u16::MAX as u32) as u16;

    let pressed_print = unsafe { PrintDlgW(&mut pd) }.as_bool();
    let (chosen, returned) = take_dialog_handles(pd.hDevMode, pd.hDevNames);
    let dc = PrinterDc(pd.hDC);
    if !pressed_print {
        let code = unsafe { CommDlgExtendedError() };
        return if code.0 == 0 {
            Ok(DialogOutcome::Cancelled)
        } else {
            Err(windows::core::Error::new(windows::core::HRESULT(0x8004_0000u32 as i32 | code.0 as i32), "print dialog error"))
        };
    }
    match (chosen, returned) {
        (Some(printer), Some(devmode)) => Ok(DialogOutcome::Print {
            printer,
            devmode,
            dialog_copies: (pd.nCopies as u32).max(1),
            dc,
        }),
        _ => Err(windows::core::Error::from_thread()),
    }
}

/// Opens the modern system print dialog (PrintDlgEx) on `printer`, prefilled with
/// `devmode`. The operator chooses the printer and presses Print or Cancel.
pub fn show_dialog(
    owner: HWND,
    printer: &str,
    devmode: &DevMode,
    initial_copies: u32,
    driver_copies: bool,
) -> windows::core::Result<DialogOutcome> {
    let dm_bytes = unsafe { std::slice::from_raw_parts(devmode.as_ptr() as *const u8, devmode.byte_len()) };
    let names = devnames_for(printer);
    let names_bytes = unsafe { std::slice::from_raw_parts(names.as_ptr() as *const u8, names.len() * 2) };

    let mut pd: PRINTDLGEXW = unsafe { std::mem::zeroed() };
    pd.lStructSize = std::mem::size_of::<PRINTDLGEXW>() as u32;
    pd.hwndOwner = owner;
    pd.hDevMode = global_from(dm_bytes)?;
    pd.hDevNames = global_from(names_bytes)?;
    pd.Flags = PD_RETURNDC | PD_NOPAGENUMS | PD_NOSELECTION | PD_NOCURRENTPAGE | PD_HIDEPRINTTOFILE;
    if driver_copies {
        pd.Flags |= PD_USEDEVMODECOPIESANDCOLLATE;
    }
    pd.nCopies = initial_copies;
    pd.nStartPage = START_PAGE_GENERAL;

    let result = unsafe { PrintDlgExW(&mut pd) };

    let (chosen, returned) = take_dialog_handles(pd.hDevMode, pd.hDevNames);
    let dc = PrinterDc(pd.hDC);
    result?;

    match pd.dwResultAction {
        PD_RESULT_PRINT => match (chosen, returned) {
            (Some(printer), Some(devmode)) => Ok(DialogOutcome::Print {
                printer,
                devmode,
                dialog_copies: pd.nCopies.max(1),
                dc,
            }),
            _ => Err(windows::core::Error::from_thread()),
        },
        PD_RESULT_APPLY => Ok(DialogOutcome::Applied),
        PD_RESULT_CANCEL => Ok(DialogOutcome::Cancelled),
        _ => Ok(DialogOutcome::Cancelled),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn devnames_offsets_point_at_each_name() {
        let block = devnames_for("Shop Printer");
        let at = |offset: u16| wide_to_string(&block[offset as usize..]);
        assert_eq!(at(block[0]), "winspool");
        assert_eq!(at(block[1]), "Shop Printer");
        assert_eq!(at(block[2]), "");
    }
}
