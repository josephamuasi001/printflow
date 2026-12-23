//! R3: PrintFlow prints the customer's PDF itself, every page, on the
//! printer staff choose, with the customer's settings (paper, colour, sides,
//! copies) applied. Nothing prints without a staff click.
//!
//! The page sends the verified print file it downloaded from the backend as
//! the raw body of `print_pdf`; it is drawn from memory with Windows' own PDF
//! engine (native_print, from the G1 spike) and never written to disk.
//!
//! The rule from G1 stays: nothing is changed silently. Before printing, the
//! printer's capabilities are checked and its driver is given the customer's
//! settings; if the printer cannot do them (no colour, no two-sided, no such
//! paper) or its driver does not accept them, printing is refused with the
//! reason, and staff choose another printer.

use serde::Serialize;
use tauri::ipc::{InvokeBody, Request};

/// The backend's upload limit; a print file is never larger.
const MAX_PDF_BYTES: usize = 100 * 1024 * 1024;
/// Pages are drawn at the printer's resolution, at most this (sharp text,
/// bounded memory: one page at a time).
const MAX_RENDER_DPI: u32 = 300;
const MAX_COPIES: u32 = 10_000;

#[derive(Debug, Serialize)]
pub struct PrinterList {
    pub printers: Vec<String>,
    pub default: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Printed {
    pub printer: String,
    pub job_id: u32,
    pub pages_per_copy: u32,
    pub copies: u32,
    pub pages_sent: u32,
}

/// "A4 · Bond" -> "A4": the first word that names a paper size PrintFlow
/// can set on a printer (A4, A3, Letter).
#[cfg(windows)]
fn paper_from(label: &str) -> Option<crate::native_print::settings::Paper> {
    use crate::native_print::settings::Paper;
    let named = label
        .split(|c: char| c == '·' || c == ',' || c == '(' || c == ')' || c.is_whitespace())
        .find_map(Paper::parse);
    // A stock without a size name is labelled "210 × 297 mm".
    let numbers: Vec<u32> = label
        .split(|c: char| !c.is_ascii_digit())
        .filter_map(|part| part.parse().ok())
        .collect();
    let measured = match numbers.as_slice() {
        [210, 297, ..] | [297, 210, ..] => Some(Paper::A4),
        [297, 420, ..] | [420, 297, ..] => Some(Paper::A3),
        [216, 279, ..] | [279, 216, ..] => Some(Paper::Letter),
        _ => None,
    };
    named.or(if label.contains("mm") { measured } else { None })
}

#[cfg(windows)]
fn requested(
    paper: &str,
    colour: &str,
    sides: &str,
    copies: u32,
    orientation: &str,
) -> Result<crate::native_print::settings::Requested, String> {
    use crate::native_print::settings::{Colour, Requested, Sides};
    let paper = paper_from(paper).ok_or_else(|| {
        format!("PrintFlow can set A4, A3 or Letter paper, not \"{paper}\". Use the Windows print dialog for this file.")
    })?;
    let colour = match colour {
        "colour" => Colour::Colour,
        "black_white" => Colour::BlackWhite,
        _ => return Err("Unknown colour setting.".into()),
    };
    let sides = match sides {
        "single" => Sides::Single,
        "double" => Sides::Double,
        _ => return Err("Unknown sides setting.".into()),
    };
    if !(1..=MAX_COPIES).contains(&copies) {
        return Err("Copies must be between 1 and 10,000.".into());
    }
    Ok(Requested { paper, colour, sides, copies: copies as u16, orientation: orientation_from(orientation)? })
}

/// O3: "automatic" (or nothing), "portrait" or "landscape".
fn orientation_from(text: &str) -> Result<crate::native_print::settings::Orientation, String> {
    use crate::native_print::settings::Orientation;
    match text {
        "" | "automatic" => Ok(Orientation::Automatic),
        "portrait" => Ok(Orientation::Portrait),
        "landscape" => Ok(Orientation::Landscape),
        _ => Err("Unknown orientation setting.".into()),
    }
}

/// Every reason this printer would not print what the customer asked for
/// (empty: it can). Errors: the printer is not installed or cannot be read.
#[cfg(windows)]
fn problems(printer: &str, requested: &crate::native_print::settings::Requested) -> Result<Vec<String>, String> {
    use crate::native_print::{printers, settings};
    let installed = printers::list_printers().map_err(|_| "Windows could not list the printers.".to_string())?;
    if !installed.iter().any(|name| name == printer) {
        return Err("That printer is not installed on this PC.".into());
    }
    let caps = printers::capabilities(printer);
    let to_file = saves_to_file(printer);
    let applies = |d: &settings::Difference| !(to_file && d.setting == "sides");
    let mut found: Vec<String> =
        settings::capability_problems(requested, &caps).into_iter().filter(applies).map(|d| d.message).collect();
    if found.is_empty() {
        let maker = settings::copy_maker(requested, &caps);
        let devmode = printers::prepare_devmode(printer, requested, maker == settings::CopyMaker::Driver)
            .map_err(|_| format!("Windows could not read the settings of {printer}."))?;
        found.extend(
            settings::differences(requested, &devmode.settings(), 1, maker, &caps)
                .into_iter()
                .filter(applies)
                .map(|d| format!("{} The printer's driver did not accept the customer's setting.", d.message)),
        );
    }
    Ok(found)
}

/// Printers that save a file instead of printing on paper (Microsoft Print
/// to PDF, XPS, OneNote, "print to file"): one-sided or two-sided does not
/// apply to them; the pages are kept in order, and a two-sided job still gets
/// its blank page between copies.
#[cfg(windows)]
fn saves_to_file(printer: &str) -> bool {
    use windows::Win32::Graphics::Printing::{ClosePrinter, GetPrinterW, OpenPrinterW, PRINTER_HANDLE, PRINTER_INFO_2W};
    use windows::core::HSTRING;
    let name = HSTRING::from(printer);
    let mut handle = PRINTER_HANDLE::default();
    if unsafe { OpenPrinterW(&name, &mut handle, None) }.is_err() {
        return false;
    }
    let mut needed = 0u32;
    let _ = unsafe { GetPrinterW(handle, 2, None, &mut needed) };
    let mut port = String::new();
    if needed > 0 {
        let mut buf = vec![0u64; (needed as usize).div_ceil(8)];
        let bytes = unsafe { std::slice::from_raw_parts_mut(buf.as_mut_ptr() as *mut u8, needed as usize) };
        if unsafe { GetPrinterW(handle, 2, Some(bytes), &mut needed) }.is_ok() {
            let info = unsafe { &*(buf.as_ptr() as *const PRINTER_INFO_2W) };
            if !info.pPortName.is_null() {
                port = unsafe { info.pPortName.to_string() }.unwrap_or_default();
            }
        }
    }
    let _ = unsafe { ClosePrinter(handle) };
    file_port(&port)
}

/// Ports that write a file rather than reach a printer.
fn file_port(port: &str) -> bool {
    let port = port.trim().to_ascii_uppercase();
    matches!(port.as_str(), "PORTPROMPT:" | "FILE:" | "NUL:" | "XPSPORT:") || port.ends_with(".PDF") || port.ends_with(".XPS")
}

/// Windows' PDF engine is a COM component: every worker thread joins COM first.
#[cfg(windows)]
fn com() {
    use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoInitializeEx};
    // S_FALSE (already joined) is fine; the thread stays in COM.
    let _ = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
}

#[cfg(windows)]
fn print_blocking(
    printer: String,
    requested: crate::native_print::settings::Requested,
    job_name: String,
    bytes: Vec<u8>,
    selection: &crate::native_print::job::PageSelection,
    output_file: Option<&std::path::Path>,
) -> Result<Printed, String> {
    use crate::native_print::render::Document;
    use crate::native_print::settings::{Colour, CopyMaker, Sides};
    use crate::native_print::{job, printers, settings};

    com();
    let found = problems(&printer, &requested)?;
    if !found.is_empty() {
        return Err(found.join(" "));
    }
    let document = Document::from_pdf_bytes(&bytes).map_err(|_| "The print file could not be read.".to_string())?;
    let caps = printers::capabilities(&printer);
    let maker = settings::copy_maker(&requested, &caps);
    let devmode = printers::prepare_devmode(&printer, &requested, maker == CopyMaker::Driver)
        .map_err(|_| format!("Windows could not read the settings of {printer}."))?;
    let dc = printers::create_dc(&printer, &devmode).map_err(|_| format!("Windows could not open {printer}."))?;
    // Drivers that make copies themselves get one set of pages; for the
    // others PrintFlow sends the pages once per copy.
    let app_copies = if maker == CopyMaker::Driver { 1 } else { requested.copies as u32 };
    let submitted = job::print_document(
        dc.0,
        &printer,
        &document,
        &job_name,
        output_file,
        app_copies,
        requested.sides == Sides::Double,
        requested.colour == Colour::BlackWhite,
        selection,
        MAX_RENDER_DPI,
    )
    .map_err(stopped)?;
    drop(dc);
    crate::desktop_log::info(&format!(
        "Printed job {} on the chosen printer: {} page(s) per copy, {} copies, {} page(s) sent",
        submitted.job_id, submitted.pages_per_copy, requested.copies, submitted.pages_sent
    ));
    Ok(Printed {
        printer,
        job_id: submitted.job_id,
        pages_per_copy: submitted.pages_per_copy,
        copies: requested.copies as u32,
        pages_sent: submitted.pages_sent,
    })
}

#[cfg(windows)]
fn stopped(e: crate::native_print::job::PrintError) -> String {
    if e.stage == "page_range" {
        return format!("The print file does not have the pages this job asks for ({}). Check the order line's pages.", e.detail);
    }
    format!("Printing stopped ({}). Check the printer and its Windows queue.", e.stage.replace('_', " "))
}

/// Header values are ASCII; the page percent-encodes printer names.
fn percent_decode(value: &str) -> Option<String> {
    let bytes = value.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            let hex = std::str::from_utf8(bytes.get(i + 1..i + 3)?).ok()?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out).ok()
}

/// "PrintFlow-<print attempt id>": the name the job has in the Windows queue.
fn valid_job_name(name: &str) -> bool {
    name.len() <= 80
        && name.starts_with("PrintFlow-")
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

async fn blocking<T: Send + 'static>(work: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(work)
        .await
        .map_err(|_| "The printing task stopped unexpectedly.".to_string())?
}

#[tauri::command]
pub async fn list_printers() -> Result<PrinterList, String> {
    #[cfg(windows)]
    {
        use crate::native_print::printers;
        blocking(|| {
            let printers = printers::list_printers().map_err(|_| "Windows could not list the printers.".to_string())?;
            Ok(PrinterList { default: printers::default_printer(), printers })
        })
        .await
    }
    #[cfg(not(windows))]
    Err("Printing needs Windows.".into())
}

/// Reasons `printer` cannot print with these settings (empty: it can).
#[tauri::command]
pub async fn check_printer(
    printer: String,
    paper: String,
    colour: String,
    sides: String,
    copies: u32,
    orientation: Option<String>,
) -> Result<Vec<String>, String> {
    #[cfg(windows)]
    {
        blocking(move || {
            com();
            let requested = requested(&paper, &colour, &sides, copies, orientation.as_deref().unwrap_or(""))?;
            problems(&printer, &requested)
        })
        .await
    }
    #[cfg(not(windows))]
    {
        let _ = (printer, paper, colour, sides, copies, orientation);
        Err("Printing needs Windows.".into())
    }
}

/// The print file and the customer's settings, as the page sends them: the
/// PDF is the raw body; headers: x-printer (percent-encoded), x-paper
/// (percent-encoded), x-colour, x-sides, x-copies, x-job-name, and for a part
/// of a file with some pages in colour (K4) x-pages and x-grey-pages, and
/// (O3) x-orientation when the customer chose Portrait or Landscape.
struct PrintRequest {
    printer: String,
    paper: String,
    colour: String,
    sides: String,
    copies: u32,
    orientation: String,
    job_name: String,
    bytes: Vec<u8>,
    selection: crate::native_print::job::PageSelection,
}

const MAX_PAGE_NUMBER: u32 = 100_000;

/// "1,3,7-9" (pages from 1, ascending, as the backend saved them) -> page
/// indexes from 0. Anything else is refused rather than guessed.
fn page_list(text: &str) -> Result<Vec<u32>, String> {
    let refused = || "Invalid page list.".to_string();
    if text.is_empty() || text.len() > 2000 {
        return Err(refused());
    }
    let mut pages: Vec<u32> = Vec::new();
    for part in text.split(',') {
        let (first, last) = match part.split_once('-') {
            Some((a, b)) => (a.parse::<u32>().map_err(|_| refused())?, b.parse::<u32>().map_err(|_| refused())?),
            None => {
                let page = part.parse::<u32>().map_err(|_| refused())?;
                (page, page)
            }
        };
        if first < 1 || last < first || last > MAX_PAGE_NUMBER || pages.last().is_some_and(|&previous| first - 1 <= previous) {
            return Err(refused());
        }
        pages.extend((first..=last).map(|page| page - 1));
    }
    Ok(pages)
}

fn read_request(request: &Request<'_>) -> Result<PrintRequest, String> {
    let InvokeBody::Raw(body) = request.body() else {
        return Err("The print file was not sent.".into());
    };
    if body.is_empty() || body.len() > MAX_PDF_BYTES || !body.starts_with(b"%PDF-") {
        return Err("The print file is not a PDF.".into());
    }
    let header = |name: &str| -> Result<String, String> {
        request
            .headers()
            .get(name)
            .and_then(|value| value.to_str().ok())
            .map(str::to_string)
            .ok_or_else(|| format!("Missing {name}."))
    };
    let job_name = header("x-job-name")?;
    if !valid_job_name(&job_name) {
        return Err("Invalid job name.".into());
    }
    Ok(PrintRequest {
        printer: percent_decode(&header("x-printer")?).ok_or("Invalid printer name.")?,
        paper: percent_decode(&header("x-paper")?).ok_or("Invalid paper.")?,
        colour: header("x-colour")?,
        sides: header("x-sides")?,
        copies: header("x-copies")?.parse().map_err(|_| "Invalid copies.".to_string())?,
        orientation: header("x-orientation").unwrap_or_default(),
        job_name,
        bytes: body.clone(),
        selection: crate::native_print::job::PageSelection {
            pages: header("x-pages").ok().map(|text| page_list(&text)).transpose()?,
            grey: header("x-grey-pages").ok().map(|text| page_list(&text)).transpose()?.unwrap_or_default(),
            orientation: orientation_from(&header("x-orientation").unwrap_or_default())?,
        },
    })
}

/// Prints the PDF on `x-printer` with the customer's settings, straight away
/// (the staff member pressed Print in PrintFlow).
#[tauri::command]
pub async fn print_pdf(request: Request<'_>) -> Result<Printed, String> {
    let print = read_request(&request)?;
    #[cfg(windows)]
    {
        let requested = requested(&print.paper, &print.colour, &print.sides, print.copies, &print.orientation)?;
        blocking(move || print_blocking(print.printer, requested, print.job_name, print.bytes, &print.selection, None)).await
    }
    #[cfg(not(windows))]
    {
        let _ = print;
        Err("Printing needs Windows.".into())
    }
}

/// What happened in the Windows print dialog.
#[derive(Debug, Serialize)]
#[serde(tag = "result", rename_all = "snake_case")]
pub enum DialogResult {
    /// Closed without printing.
    Cancelled,
    /// The dialog's settings differ from the customer's: nothing printed.
    Blocked { printer: String, problems: Vec<String> },
    Printed(Printed),
}

/// The backup: the Windows print dialog opens pre-filled with the customer's
/// settings on `x-printer`. Staff may choose another printer there; what the
/// dialog returns is checked, and any setting that differs from the
/// customer's blocks printing (no "print as shown" override). PrintFlow then
/// prints the real PDF itself.
#[tauri::command]
pub async fn print_pdf_with_dialog(window: tauri::WebviewWindow, request: Request<'_>) -> Result<DialogResult, String> {
    let print = read_request(&request)?;
    #[cfg(windows)]
    {
        let requested = requested(&print.paper, &print.colour, &print.sides, print.copies, &print.orientation)?;
        let owner = window.hwnd().map(|hwnd| hwnd.0 as isize).unwrap_or(0);
        // The dialog needs a single-threaded COM apartment, so it gets a
        // thread of its own (pool threads join the multi-threaded one).
        blocking(move || {
            std::thread::spawn(move || {
                dialog_blocking(owner, print.printer, requested, print.job_name, print.bytes, print.selection)
            })
                .join()
                .map_err(|_| "The printing task stopped unexpectedly.".to_string())?
        })
        .await
    }
    #[cfg(not(windows))]
    {
        let _ = (window, print);
        Err("Printing needs Windows.".into())
    }
}

#[cfg(windows)]
fn dialog_blocking(
    owner: isize,
    printer: String,
    requested: crate::native_print::settings::Requested,
    job_name: String,
    bytes: Vec<u8>,
    selection: crate::native_print::job::PageSelection,
) -> Result<DialogResult, String> {
    use crate::native_print::printers::{self, DialogOutcome};
    use crate::native_print::render::Document;
    use crate::native_print::settings::{self, Colour, CopyMaker, Sides};
    use crate::native_print::{check, job};
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx};

    let _ = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
    let document = Document::from_pdf_bytes(&bytes).map_err(|_| "The print file could not be read.".to_string())?;
    let caps = printers::capabilities(&printer);
    let maker = settings::copy_maker(&requested, &caps);
    let driver_copies = maker == CopyMaker::Driver;
    let devmode = printers::prepare_devmode(&printer, &requested, driver_copies)
        .map_err(|_| format!("Windows could not read the settings of {printer}."))?;
    let initial_copies = if driver_copies { 1 } else { requested.copies as u32 };
    let outcome = printers::show_dialog(HWND(owner as *mut _), &printer, &devmode, initial_copies, driver_copies)
        .map_err(|_| "The Windows print dialog could not be opened.".to_string())?;
    let (chosen, returned, dialog_copies, dc) = match outcome {
        DialogOutcome::Cancelled | DialogOutcome::Applied => return Ok(DialogResult::Cancelled),
        DialogOutcome::Print { printer, devmode, dialog_copies, dc } => (printer, devmode, dialog_copies, dc),
    };
    let chosen_caps = printers::capabilities(&chosen);
    let returned_settings = returned.settings();
    let to_file = saves_to_file(&chosen);
    let problems: Vec<_> = check(&requested, &chosen_caps, &returned_settings, dialog_copies, maker)
        .into_iter()
        .filter(|d| !(to_file && d.setting == "sides"))
        .collect();
    if !problems.is_empty() {
        drop(dc);
        return Ok(DialogResult::Blocked { printer: chosen, problems: problems.into_iter().map(|d| d.message).collect() });
    }
    let (copies, app_copies) = settings::planned_copies(maker, &requested, &returned_settings, dialog_copies);
    let submitted = job::print_document(
        dc.0,
        &chosen,
        &document,
        &job_name,
        None,
        app_copies,
        requested.sides == Sides::Double,
        requested.colour == Colour::BlackWhite,
        &selection,
        MAX_RENDER_DPI,
    )
    .map_err(stopped)?;
    drop(dc);
    crate::desktop_log::info(&format!(
        "Printed job {} through the Windows print dialog: {} page(s) per copy, {} copies, {} page(s) sent",
        submitted.job_id, submitted.pages_per_copy, copies, submitted.pages_sent
    ));
    Ok(DialogResult::Printed(Printed {
        printer: chosen,
        job_id: submitted.job_id,
        pages_per_copy: submitted.pages_per_copy,
        copies,
        pages_sent: submitted.pages_sent,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_decoded() {
        assert_eq!(percent_decode("HP%20LaserJet%20%C3%A9").as_deref(), Some("HP LaserJet é"));
        assert_eq!(percent_decode("bad%2"), None);
    }

    #[test]
    fn file_ports_are_recognised() {
        assert!(file_port("PORTPROMPT:"));
        assert!(file_port("nul:"));
        assert!(file_port("C:\\out\\a.pdf"));
        assert!(!file_port("USB001"));
        assert!(!file_port("IP_192.168.1.20"));
        assert!(!file_port("SHRFAX:"));
    }

    #[test]
    fn page_lists_become_indexes() {
        assert_eq!(page_list("1,3,7-9").unwrap(), vec![0, 2, 6, 7, 8]);
        assert_eq!(page_list("12").unwrap(), vec![11]);
        for bad in ["", "0", "3-1", "a", "1,,2", "1, 2", "4,2", "2,2", "1-3,3", "100001"] {
            assert!(page_list(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn job_names_are_checked() {
        assert!(valid_job_name("PrintFlow-01a297e7-c124-756c-b611-4a7b6efd91b4"));
        assert!(!valid_job_name("PrintFlow-..\\x"));
        assert!(!valid_job_name("Other"));
    }

    #[cfg(windows)]
    #[test]
    fn paper_comes_from_the_label() {
        use crate::native_print::settings::Paper;
        assert_eq!(paper_from("A4 · Bond"), Some(Paper::A4));
        assert_eq!(paper_from("A3"), Some(Paper::A3));
        assert_eq!(paper_from("A4 · A4"), Some(Paper::A4));
        assert_eq!(paper_from("210 × 297 mm · Bond"), Some(Paper::A4));
        assert_eq!(paper_from("300 × 450 mm · Card"), None);
    }

    #[cfg(windows)]
    #[test]
    fn settings_are_validated() {
        assert!(requested("A4 · Bond", "colour", "double", 2, "").is_ok());
        assert!(requested("A4", "purple", "double", 2, "").is_err());
        assert!(requested("A4", "colour", "triple", 2, "").is_err());
        assert!(requested("A4", "colour", "single", 0, "").is_err());
        assert!(requested("Banner", "colour", "single", 1, "").is_err());
        assert!(requested("A4", "colour", "double", 1, "landscape").unwrap().short_edge());
        assert!(!requested("A4", "colour", "double", 1, "portrait").unwrap().short_edge());
        assert!(requested("A4", "colour", "double", 1, "sideways").is_err());
    }

    /// Prints a real PDF from memory to "Microsoft Print to PDF" and leaves
    /// the result for counting. Run by hand:
    /// PRINTFLOW_TEST_PDF=in.pdf PRINTFLOW_TEST_OUT=out.pdf
    /// cargo test --lib prints_every_page -- --ignored
    #[cfg(windows)]
    #[test]
    #[ignore]
    fn prints_every_page() {
        let input = std::env::var("PRINTFLOW_TEST_PDF").expect("PRINTFLOW_TEST_PDF");
        let output = std::env::var("PRINTFLOW_TEST_OUT").expect("PRINTFLOW_TEST_OUT");
        let bytes = std::fs::read(input).unwrap();
        let requested = requested("A4 · Bond", "black_white", "double", 2, "").unwrap();
        let problems = problems("Microsoft Print to PDF", &requested).unwrap();
        assert!(problems.is_empty(), "{problems:?}");
        let printed = print_blocking(
            "Microsoft Print to PDF".into(),
            requested,
            "PrintFlow-test".into(),
            bytes,
            &Default::default(),
            Some(std::path::Path::new(&output)),
        )
        .unwrap();
        println!("{printed:?}");
    }
}
