//! Sends pages to the printer the operator chose, and reads the job back
//! from the Windows print queue (spooler).

use std::path::Path;
use std::time::{Duration, Instant};

use serde::Serialize;
use windows::Win32::Foundation::GetLastError;
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAPINFO, BITMAPINFOHEADER, DIB_RGB_COLORS, GetDeviceCaps, HALFTONE, HDC, HORZRES, LOGPIXELSX,
    LOGPIXELSY, PHYSICALHEIGHT, PHYSICALOFFSETX, PHYSICALOFFSETY, PHYSICALWIDTH, SRCCOPY, SetBrushOrgEx,
    SetStretchBltMode, StretchDIBits, VERTRES,
};
use windows::Win32::Graphics::Printing::{
    ClosePrinter, GetJobW, JOB_INFO_2W, JOB_STATUS_BLOCKED_DEVQ, JOB_STATUS_COMPLETE, JOB_STATUS_DELETED,
    JOB_STATUS_ERROR, JOB_STATUS_OFFLINE, JOB_STATUS_PAPEROUT, JOB_STATUS_PAUSED, JOB_STATUS_PRINTED,
    JOB_STATUS_PRINTING, JOB_STATUS_SPOOLING, JOB_STATUS_USER_INTERVENTION, OpenPrinterW, PRINTER_HANDLE,
};
use windows::Win32::Storage::Xps::{AbortDoc, DOCINFOW, EndDoc, EndPage, StartDocW, StartPage};
use windows::core::{HSTRING, PCWSTR};

use super::printers::read_settings;
use super::settings::Orientation;
use super::render::{Bitmap, Document};
use super::settings::DevSettings;

/// The printer's page, in its own device pixels.
#[derive(Clone, Copy, Debug, Serialize)]
pub struct PageMetrics {
    pub dpi_x: i32,
    pub dpi_y: i32,
    pub physical_w: i32,
    pub physical_h: i32,
    pub offset_x: i32,
    pub offset_y: i32,
    pub printable_w: i32,
    pub printable_h: i32,
}

pub fn page_metrics(dc: HDC) -> PageMetrics {
    let cap = |index| unsafe { GetDeviceCaps(Some(dc), index) };
    PageMetrics {
        dpi_x: cap(LOGPIXELSX),
        dpi_y: cap(LOGPIXELSY),
        physical_w: cap(PHYSICALWIDTH),
        physical_h: cap(PHYSICALHEIGHT),
        offset_x: cap(PHYSICALOFFSETX),
        offset_y: cap(PHYSICALOFFSETY),
        printable_w: cap(HORZRES),
        printable_h: cap(VERTRES),
    }
}

/// Where one page lands on the paper, in device pixels relative to the
/// printable area, and how much it was scaled.
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct Placement {
    /// Relative to the printable area's top-left corner.
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
    /// For PDFs: 1.0 is true size. For photos: device inches per pixel.
    pub scale: f64,
    pub rotated: bool,
}

/// Places a page. A page with a physical size (PDF) prints at its true size
/// unless it would not fit inside the printable area, in which case it is
/// shrunk just enough to fit (never enlarged). A photo (no physical size) is
/// fitted to the printable area. Automatic: landscape content on portrait
/// paper is turned a quarter turn so it fills the sheet. Portrait or
/// Landscape (O3): every page is turned so it reads that way on the sheet. The
/// result is centred on the physical paper where the printable area allows.
pub fn place(m: &PageMetrics, content: (f64, f64), has_physical_size: bool, orientation: Orientation) -> Placement {
    let (mut cw, mut ch) = content;
    let paper_landscape = m.printable_w > m.printable_h;
    let rotated = match orientation {
        Orientation::Automatic => (cw > ch) != paper_landscape && cw != ch,
        // The sheet is read this way up: each page sits upright on it,
        // turned with the sheet when the paper runs the other way.
        Orientation::Portrait => paper_landscape,
        Orientation::Landscape => !paper_landscape,
    };
    if rotated {
        std::mem::swap(&mut cw, &mut ch);
    }
    let avail_w = m.printable_w as f64 / m.dpi_x as f64;
    let avail_h = m.printable_h as f64 / m.dpi_y as f64;
    let fit = (avail_w / cw).min(avail_h / ch);
    let scale = if has_physical_size { fit.min(1.0) } else { fit };
    let width = (cw * scale * m.dpi_x as f64).round() as i32;
    let height = (ch * scale * m.dpi_y as f64).round() as i32;
    let centre = |physical: i32, offset: i32, size: i32, printable: i32| {
        ((physical - size) / 2 - offset).clamp(0, (printable - size).max(0))
    };
    Placement {
        x: centre(m.physical_w, m.offset_x, width, m.printable_w),
        y: centre(m.physical_h, m.offset_y, height, m.printable_h),
        width,
        height,
        scale,
        rotated,
    }
}

/// A moment in the life of a print job, read from the spooler.
#[derive(Clone, Debug, Serialize)]
pub struct JobSnapshot {
    pub job_id: u32,
    pub status_bits: u32,
    pub status: Vec<&'static str>,
    pub status_text: String,
    pub total_pages: u32,
    pub pages_printed: u32,
    pub size_bytes: u32,
    /// The settings the spooler holds for this job (what was submitted).
    pub devmode: Option<DevSettings>,
}

fn status_names(bits: u32) -> Vec<&'static str> {
    [
        (JOB_STATUS_PAUSED, "paused"),
        (JOB_STATUS_ERROR, "error"),
        (JOB_STATUS_SPOOLING, "spooling"),
        (JOB_STATUS_PRINTING, "printing"),
        (JOB_STATUS_OFFLINE, "offline"),
        (JOB_STATUS_PAPEROUT, "paper_out"),
        (JOB_STATUS_PRINTED, "printed"),
        (JOB_STATUS_DELETED, "deleted"),
        (JOB_STATUS_BLOCKED_DEVQ, "blocked"),
        (JOB_STATUS_USER_INTERVENTION, "needs_attention"),
        (JOB_STATUS_COMPLETE, "complete"),
    ]
    .into_iter()
    .filter(|(bit, _)| bits & bit != 0)
    .map(|(_, name)| name)
    .collect()
}

/// Reads a job from the spooler; `None` once it has left the queue.
pub fn snapshot(printer: &str, job_id: u32) -> Option<JobSnapshot> {
    let name = HSTRING::from(printer);
    let mut handle = PRINTER_HANDLE::default();
    unsafe { OpenPrinterW(&name, &mut handle, None) }.ok()?;
    let mut needed = 0u32;
    let _ = unsafe { GetJobW(handle, job_id, 2, None, &mut needed) };
    let result = if needed == 0 {
        None
    } else {
        let mut buf = vec![0u64; (needed as usize).div_ceil(8)];
        let bytes = unsafe { std::slice::from_raw_parts_mut(buf.as_mut_ptr() as *mut u8, needed as usize) };
        if unsafe { GetJobW(handle, job_id, 2, Some(bytes), &mut needed) }.as_bool() {
            let info = unsafe { &*(buf.as_ptr() as *const JOB_INFO_2W) };
            Some(JobSnapshot {
                job_id,
                status_bits: info.Status,
                status: status_names(info.Status),
                status_text: if info.pStatus.is_null() {
                    String::new()
                } else {
                    unsafe { info.pStatus.to_string().unwrap_or_default() }
                },
                total_pages: info.TotalPages,
                pages_printed: info.PagesPrinted,
                size_bytes: info.Size,
                devmode: (!info.pDevMode.is_null()).then(|| read_settings(unsafe { &*info.pDevMode })),
            })
        } else {
            None
        }
    };
    let _ = unsafe { ClosePrinter(handle) };
    result
}

#[derive(Debug, Serialize)]
pub struct Submitted {
    pub job_id: u32,
    pub pages_per_copy: u32,
    pub app_copies: u32,
    pub blank_pages_added: u32,
    pub pages_sent: u32,
    pub render_dpi: u32,
    pub metrics: PageMetrics,
    pub placements: Vec<Placement>,
    /// Read straight after StartDoc, while the job is surely in the queue.
    pub at_start: Option<JobSnapshot>,
    pub render_ms: u128,
}

#[derive(Debug, Serialize)]
pub struct PrintError {
    pub stage: &'static str,
    pub detail: String,
    pub job_id: Option<u32>,
}

fn describe(e: &windows::core::Error) -> String {
    let message = e.message();
    let code = e.code().0 as u32;
    if message.is_empty() { format!("error {code:#010x}") } else { format!("{message} ({code:#010x})") }
}

fn fail(stage: &'static str, job_id: Option<u32>) -> PrintError {
    let code = unsafe { GetLastError() };
    PrintError { stage, detail: format!("Windows error {}", code.0), job_id }
}

fn draw(dc: HDC, bitmap: &Bitmap, at: &Placement) -> bool {
    let mut info: BITMAPINFO = unsafe { std::mem::zeroed() };
    info.bmiHeader = BITMAPINFOHEADER {
        biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
        biWidth: bitmap.width as i32,
        biHeight: -(bitmap.height as i32), // top-down rows
        biPlanes: 1,
        biBitCount: 32,
        biCompression: BI_RGB.0,
        ..Default::default()
    };
    unsafe {
        SetStretchBltMode(dc, HALFTONE);
        let _ = SetBrushOrgEx(dc, 0, 0, None);
        StretchDIBits(
            dc,
            at.x,
            at.y,
            at.width,
            at.height,
            0,
            0,
            bitmap.width as i32,
            bitmap.height as i32,
            Some(bitmap.bgra.as_ptr() as *const _),
            &info,
            DIB_RGB_COLORS,
            SRCCOPY,
        ) != 0
    }
}

/// Which pages of the file one job prints (K4: some pages in colour).
/// Page indexes start at 0. `pages: None` prints every page; `grey` pages
/// are drawn in greys even in a colour job (the black-and-white back of a
/// colour page on a two-sided sheet).
#[derive(Debug, Default, Clone)]
pub struct PageSelection {
    pub pages: Option<Vec<u32>>,
    pub grey: Vec<u32>,
    /// O3: how the pages sit on the sheet.
    pub orientation: Orientation,
}

/// Prints the selected pages (every page by default) `app_copies` times as
/// one job named `job_name`.
///
/// When PrintFlow makes the copies itself on a two-sided job with an odd
/// number of pages, a blank page is added after each copy but the last, so
/// that no copy starts on the back of the previous one.
#[allow(clippy::too_many_arguments)]
pub fn print_document(
    dc: HDC,
    printer: &str,
    document: &Document,
    job_name: &str,
    output_file: Option<&Path>,
    app_copies: u32,
    two_sided: bool,
    greyscale: bool,
    selection: &PageSelection,
    max_render_dpi: u32,
) -> Result<Submitted, PrintError> {
    let file_pages = document.page_count().map_err(|e| PrintError {
        stage: "open_file",
        detail: describe(&e),
        job_id: None,
    })?;
    let chosen: Vec<u32> = match &selection.pages {
        Some(list) => list.clone(),
        None => (0..file_pages).collect(),
    };
    if chosen.is_empty() || chosen.iter().chain(selection.grey.iter()).any(|&index| index >= file_pages) {
        return Err(PrintError {
            stage: "page_range",
            detail: format!("the file has {file_pages} page(s)"),
            job_id: None,
        });
    }
    let pages = chosen.len() as u32;
    let metrics = page_metrics(dc);
    let render_dpi = (metrics.dpi_x.min(metrics.dpi_y).max(72) as u32).min(max_render_dpi);

    let name = HSTRING::from(job_name);
    let output = output_file.map(|p| HSTRING::from(p.as_os_str()));
    let doc = DOCINFOW {
        cbSize: std::mem::size_of::<DOCINFOW>() as i32,
        lpszDocName: PCWSTR(name.as_ptr()),
        lpszOutput: output.as_ref().map_or(PCWSTR::null(), |o| PCWSTR(o.as_ptr())),
        ..Default::default()
    };
    let job = unsafe { StartDocW(dc, &doc) };
    if job <= 0 {
        return Err(fail("start_document", None));
    }
    let job_id = job as u32;
    let at_start = snapshot(printer, job_id);

    let abort = |stage| {
        let err = fail(stage, Some(job_id));
        unsafe { AbortDoc(dc) };
        err
    };

    let mut placements = Vec::new();
    let mut sent = 0u32;
    let mut blanks = 0u32;
    let mut render_ms = 0u128;
    let copies = app_copies.max(1);
    for copy in 0..copies {
        for &index in &chosen {
            let render_start = Instant::now();
            let (content, physical) = match document.page_inches(index) {
                Ok(Some(inches)) => (inches, true),
                Ok(None) => match document.image_pixels() {
                    Ok(Some((w, h))) => ((w as f64, h as f64), false),
                    _ => return Err(abort("read_page")),
                },
                Err(_) => return Err(abort("read_page")),
            };
            let at = place(&metrics, content, physical, selection.orientation);
            // Render size: the placed size scaled from printer to render DPI,
            // in the page's own orientation.
            let ratio = render_dpi as f64 / metrics.dpi_x as f64;
            let (mut rw, mut rh) = (
                ((at.width as f64) * ratio).round().max(1.0) as u32,
                ((at.height as f64) * ratio).round().max(1.0) as u32,
            );
            if at.rotated {
                std::mem::swap(&mut rw, &mut rh);
            }
            let mut bitmap = match document.render(index, rw, rh) {
                Ok(bitmap) => bitmap,
                Err(e) => {
                    unsafe { AbortDoc(dc) };
                    return Err(PrintError { stage: "render_page", detail: describe(&e), job_id: Some(job_id) });
                }
            };
            if at.rotated {
                bitmap = bitmap.rotate_clockwise();
            }
            if greyscale || selection.grey.contains(&index) {
                bitmap.make_greyscale();
            }
            render_ms += render_start.elapsed().as_millis();
            if unsafe { StartPage(dc) } <= 0 {
                return Err(abort("start_page"));
            }
            if !draw(dc, &bitmap, &at) {
                return Err(abort("draw_page"));
            }
            if unsafe { EndPage(dc) } <= 0 {
                return Err(abort("end_page"));
            }
            sent += 1;
            if copy == 0 {
                placements.push(at);
            }
        }
        if two_sided && pages % 2 == 1 && copy + 1 < copies {
            if unsafe { StartPage(dc) } <= 0 || unsafe { EndPage(dc) } <= 0 {
                return Err(abort("blank_page"));
            }
            blanks += 1;
            sent += 1;
        }
    }
    if unsafe { EndDoc(dc) } <= 0 {
        return Err(fail("end_document", Some(job_id)));
    }
    Ok(Submitted {
        job_id,
        pages_per_copy: pages,
        app_copies: copies,
        blank_pages_added: blanks,
        pages_sent: sent,
        render_dpi,
        metrics,
        placements,
        at_start,
        render_ms,
    })
}

/// Follows a job until it leaves the queue, an error status appears, or
/// `limit` passes. Leaving the queue means "handed to the printer", not
/// "printed": paper jams happen after that, so staff still confirm.
pub fn watch(printer: &str, job_id: u32, limit: Duration) -> Vec<JobSnapshot> {
    let mut seen: Vec<JobSnapshot> = Vec::new();
    let until = Instant::now() + limit;
    while Instant::now() < until {
        match snapshot(printer, job_id) {
            Some(snap) => {
                let bad = snap.status_bits
                    & (JOB_STATUS_ERROR | JOB_STATUS_OFFLINE | JOB_STATUS_PAPEROUT | JOB_STATUS_USER_INTERVENTION | JOB_STATUS_BLOCKED_DEVQ)
                    != 0;
                if seen.last().is_none_or(|last| last.status_bits != snap.status_bits || last.status_text != snap.status_text) {
                    seen.push(snap);
                }
                if bad {
                    break;
                }
            }
            None => break,
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    seen
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A4 at 600 DPI with ~4 mm margins.
    fn a4() -> PageMetrics {
        PageMetrics {
            dpi_x: 600,
            dpi_y: 600,
            physical_w: 4961,
            physical_h: 7016,
            offset_x: 100,
            offset_y: 100,
            printable_w: 4761,
            printable_h: 6816,
        }
    }

    #[test]
    fn small_pdf_page_prints_at_true_size_centred() {
        // A5 portrait (5.83 × 8.27 in) fits: no scaling, centred on the sheet.
        let at = place(&a4(), (5.83, 8.27), true, Orientation::Automatic);
        assert_eq!(at.scale, 1.0);
        assert!(!at.rotated);
        assert_eq!(at.width, 3498);
        assert_eq!(at.x, (4961 - 3498) / 2 - 100);
    }

    #[test]
    fn full_a4_pdf_page_shrinks_to_the_printable_area() {
        let at = place(&a4(), (8.27, 11.69), true, Orientation::Automatic);
        assert!(at.scale < 1.0 && at.scale > 0.95);
        assert!(at.width <= 4761 && at.height <= 6816);
    }

    #[test]
    fn landscape_content_turns_on_portrait_paper() {
        let at = place(&a4(), (11.69, 8.27), true, Orientation::Automatic);
        assert!(at.rotated);
        assert!(at.height > at.width);
    }

    #[test]
    fn landscape_turns_every_page() {
        // A portrait page asked for landscape: turned with the sheet, and
        // shrunk to fit the sheet read sideways.
        let at = place(&a4(), (8.27, 11.69), true, Orientation::Landscape);
        assert!(at.rotated);
        assert!(at.width <= 4761 && at.height <= 6816);
        let at = place(&a4(), (11.69, 8.27), true, Orientation::Landscape);
        assert!(at.rotated);
    }

    #[test]
    fn portrait_keeps_landscape_pages_upright() {
        // A landscape page asked for portrait is not turned: it fits across
        // the sheet instead.
        let at = place(&a4(), (11.69, 8.27), true, Orientation::Portrait);
        assert!(!at.rotated);
        assert!(at.width > at.height);
        assert!(!place(&a4(), (8.27, 11.69), true, Orientation::Portrait).rotated);
    }

    #[test]
    fn photos_fill_the_printable_area() {
        // Content size in pixels (no physical size): scaled to fit, so one
        // side fills the printable area and the other fits inside it.
        let at = place(&a4(), (1000.0, 1500.0), false, Orientation::Automatic);
        assert!(at.width == 4761 || at.height == 6816);
        assert!(at.width <= 4761 && at.height <= 6816);
    }

    #[test]
    fn status_bits_are_named() {
        assert_eq!(status_names(JOB_STATUS_ERROR | JOB_STATUS_PAPEROUT), vec!["error", "paper_out"]);
    }
}
