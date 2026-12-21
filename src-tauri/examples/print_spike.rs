//! G1 printing spike: exercises src/native_print on this PC's printers,
//! outside the app. Prints one JSON object per line describing each step.
//!
//!   print_spike list
//!       Installed printers, the default, and what each one can do.
//!   print_spike prepare --printer NAME [settings]
//!       The DEVMODE PrintFlow would prefill, as validated by the driver.
//!   print_spike print --file PATH [settings] [--printer NAME] [--dpi 300]
//!                     [--output PATH] [--answers r,c,q] [--watch-seconds 30]
//!                     [--dialog modern|classic]
//!       The full flow: capability check, prefilled system dialog, the
//!       differences check (blocks on any difference), printing, spooler.
//!
//! Settings: --paper A4|A3|Letter --colour colour|black_white
//!           --sides single|double --copies N   (defaults: A4 black_white single 1)
//! --output only works with "Microsoft Print to PDF" (saves without asking).
//! --answers pre-answers the "blocked" question (r = reapply the customer's
//! settings on the chosen printer, c = choose another printer, q = stop);
//! without it the question is asked on the console.

#[cfg(not(windows))]
fn main() {
    eprintln!("print_spike only runs on Windows");
}

#[cfg(windows)]
fn main() {
    std::process::exit(spike::run());
}

#[cfg(windows)]
mod spike {
    use std::collections::VecDeque;
    use std::io::{BufRead, Write};
    use std::path::PathBuf;
    use std::time::Duration;

    use printflow_lib::native_print::printers::{self, DialogOutcome};
    use printflow_lib::native_print::settings::{Colour, CopyMaker, Paper, Requested, Sides};
    use printflow_lib::native_print::{self as np, job, render};
    use serde_json::{Value, json};
    use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx};

    /// Capabilities without the long paper lists (kept readable).
    fn caps_json(caps: &np::settings::Capabilities) -> Value {
        json!({
            "printer": caps.printer,
            "colour": caps.colour,
            "duplex": caps.duplex,
            "max_copies": caps.max_copies,
            "paper_count": caps.papers.len(),
            "a4": caps.papers.contains(&np::settings::DMPAPER_A4),
            "a3": caps.papers.contains(&np::settings::DMPAPER_A3),
        })
    }

    fn emit(event: &str, data: Value) {
        let mut line = json!({ "event": event });
        if let (Some(map), Value::Object(extra)) = (line.as_object_mut(), data) {
            map.extend(extra);
        }
        println!("{line}");
        let _ = std::io::stdout().flush();
    }

    struct Args {
        command: String,
        flags: std::collections::HashMap<String, String>,
    }

    impl Args {
        fn parse() -> Result<Args, String> {
            let mut raw = std::env::args().skip(1);
            let command = raw.next().ok_or("missing command: list, prepare or print")?;
            let mut flags = std::collections::HashMap::new();
            while let Some(flag) = raw.next() {
                let key = flag.strip_prefix("--").ok_or(format!("unexpected argument {flag}"))?;
                let value = raw.next().ok_or(format!("--{key} needs a value"))?;
                flags.insert(key.to_string(), value);
            }
            Ok(Args { command, flags })
        }

        fn get(&self, key: &str) -> Option<&str> {
            self.flags.get(key).map(String::as_str)
        }

        fn requested(&self) -> Result<Requested, String> {
            let paper = Paper::parse(self.get("paper").unwrap_or("A4")).ok_or("--paper must be A4, A3 or Letter")?;
            let colour = match self.get("colour").unwrap_or("black_white") {
                "colour" => Colour::Colour,
                "black_white" => Colour::BlackWhite,
                _ => return Err("--colour must be colour or black_white".into()),
            };
            let sides = match self.get("sides").unwrap_or("single") {
                "single" => Sides::Single,
                "double" => Sides::Double,
                _ => return Err("--sides must be single or double".into()),
            };
            let copies: u16 = self.get("copies").unwrap_or("1").parse().map_err(|_| "--copies must be a number")?;
            if !(1..=999).contains(&copies) {
                return Err("--copies must be 1 to 999".into());
            }
            Ok(Requested { paper, colour, sides, copies })
        }
    }

    pub fn run() -> i32 {
        let args = match Args::parse() {
            Ok(args) => args,
            Err(message) => {
                emit("usage_error", json!({ "message": message }));
                return 2;
            }
        };
        // The print dialog needs a single-threaded COM apartment.
        let _ = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
        match args.command.as_str() {
            "list" => list(),
            "prepare" => prepare(&args),
            "print" => print(&args),
            other => {
                emit("usage_error", json!({ "message": format!("unknown command {other}") }));
                2
            }
        }
    }

    fn list() -> i32 {
        let default = printers::default_printer();
        emit("default_printer", json!({ "printer": default }));
        match printers::list_printers() {
            Ok(names) => {
                for name in names {
                    emit("printer", json!({ "capabilities": caps_json(&printers::capabilities(&name)) }));
                }
                0
            }
            Err(e) => {
                emit("error", json!({ "stage": "list_printers", "detail": e.message() }));
                1
            }
        }
    }

    fn prepare(args: &Args) -> i32 {
        let requested = match args.requested() {
            Ok(r) => r,
            Err(message) => {
                emit("usage_error", json!({ "message": message }));
                return 2;
            }
        };
        let Some(printer) = args.get("printer").map(str::to_string).or_else(printers::default_printer) else {
            emit("error", json!({ "stage": "printer", "detail": "no printer given and no default printer" }));
            return 1;
        };
        let caps = printers::capabilities(&printer);
        let maker = np::settings::copy_maker(&requested, &caps);
        let driver_copies = maker == CopyMaker::Driver;
        match printers::prepare_devmode(&printer, &requested, driver_copies) {
            Ok(devmode) => {
                let prepared = devmode.settings();
                let dialog_copies = if driver_copies { 1 } else { requested.copies as u32 };
                emit(
                    "prepared",
                    json!({
                        "printer": printer,
                        "requested": requested,
                        "capabilities": caps_json(&caps),
                        "copies_made_by": maker,
                        "prepared": prepared,
                        "differences": np::check(&requested, &caps, &prepared, dialog_copies, maker),
                    }),
                );
                0
            }
            Err(e) => {
                emit("error", json!({ "stage": "prepare_devmode", "detail": e.message() }));
                1
            }
        }
    }

    fn next_answer(answers: &mut VecDeque<String>) -> String {
        if let Some(answer) = answers.pop_front() {
            return answer;
        }
        eprint!("Printing is blocked. [r] reapply the customer's settings to the chosen printer, [c] choose another printer, [q] stop: ");
        let mut line = String::new();
        let _ = std::io::stdin().lock().read_line(&mut line);
        line.trim().to_ascii_lowercase()
    }

    fn print(args: &Args) -> i32 {
        let requested = match args.requested() {
            Ok(r) => r,
            Err(message) => {
                emit("usage_error", json!({ "message": message }));
                return 2;
            }
        };
        let Some(file) = args.get("file").map(PathBuf::from) else {
            emit("usage_error", json!({ "message": "--file is required" }));
            return 2;
        };
        let dpi: u32 = args.get("dpi").and_then(|d| d.parse().ok()).unwrap_or(300);
        let output = args.get("output").map(PathBuf::from);
        let kind = match args.get("dialog").unwrap_or("modern") {
            "classic" => printers::DialogKind::Classic,
            _ => printers::DialogKind::Modern,
        };
        let watch_seconds: u64 = args.get("watch-seconds").and_then(|s| s.parse().ok()).unwrap_or(30);
        let mut answers: VecDeque<String> = args
            .get("answers")
            .map(|a| a.split(',').map(|s| s.trim().to_ascii_lowercase()).collect())
            .unwrap_or_default();
        let Some(printer) = args.get("printer").map(str::to_string).or_else(printers::default_printer) else {
            emit("error", json!({ "stage": "printer", "detail": "no printer given and no default printer" }));
            return 1;
        };
        emit("requested", json!({ "requested": requested, "file": file.file_name().map(|n| n.to_string_lossy()) }));

        let owner = match np::OwnerWindow::create() {
            Ok(owner) => owner,
            Err(e) => {
                emit("error", json!({ "stage": "owner_window", "detail": e.message() }));
                return 1;
            }
        };

        for round in 1..=10 {
            // 1. Capabilities of the printer the dialog will open on. Not
            //    blocking yet: the operator may pick another one in the dialog.
            let caps = printers::capabilities(&printer);
            let maker = np::settings::copy_maker(&requested, &caps);
            let driver_copies = maker == CopyMaker::Driver;
            let warnings = np::settings::capability_problems(&requested, &caps);
            let devmode = match printers::prepare_devmode(&printer, &requested, driver_copies) {
                Ok(devmode) => devmode,
                Err(e) => {
                    emit("error", json!({ "stage": "prepare_devmode", "printer": printer, "detail": e.message() }));
                    return 1;
                }
            };
            let initial_copies = if driver_copies { 1 } else { requested.copies as u32 };
            emit(
                "dialog_opening",
                json!({
                    "round": round,
                    "dialog": format!("{kind:?}"),
                    "printer": printer,
                    "capabilities": caps_json(&caps),
                    "capability_warnings": warnings,
                    "copies_made_by": maker,
                    "initial_copies": initial_copies,
                    "prepared": devmode.settings(),
                }),
            );

            // 2. The system dialog.
            let shown = match kind {
                printers::DialogKind::Modern => printers::show_dialog(owner.0, &printer, &devmode, initial_copies, driver_copies),
                printers::DialogKind::Classic => {
                    printers::show_classic_dialog(owner.0, &printer, &devmode, initial_copies, driver_copies)
                }
            };
            let outcome = match shown {
                Ok(outcome) => outcome,
                Err(e) => {
                    emit("error", json!({ "stage": "dialog", "detail": e.message(), "code": e.code().0 }));
                    return 1;
                }
            };
            let (chosen, returned, dialog_copies, dc) = match outcome {
                DialogOutcome::Cancelled => {
                    emit("dialog_cancelled", json!({ "round": round, "printed": false }));
                    return 0;
                }
                DialogOutcome::Applied => {
                    emit("dialog_applied_without_printing", json!({ "round": round, "printed": false }));
                    return 0;
                }
                DialogOutcome::Print { printer, devmode, dialog_copies, dc } => (printer, devmode, dialog_copies, dc),
            };

            // 3. The differences check on the printer actually chosen.
            let chosen_caps = printers::capabilities(&chosen);
            let returned_settings = returned.settings();
            // The maker was decided for the printer the dialog opened on; if
            // the operator switched printer, the returned settings are judged
            // by the same plan (a mismatch blocks and the reapply round
            // re-plans for the new printer).
            let differences = np::check(&requested, &chosen_caps, &returned_settings, dialog_copies, maker);
            let (total_copies, app_copies) =
                np::settings::planned_copies(maker, &requested, &returned_settings, dialog_copies);
            emit(
                "dialog_returned",
                json!({
                    "round": round,
                    "chosen_printer": chosen,
                    "printer_changed": chosen != printer,
                    "returned": returned_settings,
                    "dialog_copies": dialog_copies,
                    "total_copies": total_copies,
                    "printflow_sends_pages_times": app_copies,
                    "differences": differences,
                }),
            );
            let (mut dc, mut maker, mut app_copies) = (dc, maker, app_copies);
            if !differences.is_empty() {
                drop(dc);
                emit("blocked", json!({ "round": round, "printer": chosen, "differences": differences }));
                match next_answer(&mut answers).as_str() {
                    // Reapply: the customer's settings for the printer the
                    // operator chose, validated by that printer's driver.
                    // Windows 11's dialog cannot be reopened on a chosen
                    // printer, so PrintFlow prints there directly, and only
                    // if the driver accepted every requested setting.
                    "r" => {
                        maker = np::settings::copy_maker(&requested, &chosen_caps);
                        let prepared = match printers::prepare_devmode(&chosen, &requested, maker == CopyMaker::Driver) {
                            Ok(devmode) => devmode,
                            Err(e) => {
                                emit("error", json!({ "stage": "reapply", "printer": chosen, "detail": e.message() }));
                                return 1;
                            }
                        };
                        let settings = prepared.settings();
                        let still = np::check(&requested, &chosen_caps, &settings, 1, maker);
                        emit("reapplied", json!({ "printer": chosen, "settings": settings, "copies_made_by": maker, "differences": still }));
                        if !still.is_empty() {
                            emit("blocked", json!({ "round": round, "printer": chosen, "differences": still, "after": "reapply" }));
                            match next_answer(&mut answers).as_str() {
                                "c" => {
                                    continue;
                                }
                                _ => {
                                    emit("stopped", json!({ "round": round, "printed": false }));
                                    return 0;
                                }
                            }
                        }
                        app_copies = np::settings::planned_copies(maker, &requested, &settings, 1).1;
                        dc = match printers::create_dc(&chosen, &prepared) {
                            Ok(dc) => dc,
                            Err(e) => {
                                emit("error", json!({ "stage": "reapply_dc", "detail": e.message() }));
                                return 1;
                            }
                        };
                    }
                    // Choose another printer: the dialog opens again.
                    "c" => {
                        continue;
                    }
                    _ => {
                        emit("stopped", json!({ "round": round, "printed": false }));
                        return 0;
                    }
                }
            }

            // 4. Print and follow the job.
            let job_name = format!("PrintFlow-spike-{}", std::process::id());
            let document = match render::Document::open(&file) {
                Ok(document) => document,
                Err(e) => {
                    emit("error", json!({ "stage": "open_file", "detail": e.message() }));
                    return 1;
                }
            };
            let result = job::print_document(
                dc.0,
                &chosen,
                &document,
                &job_name,
                output.as_deref(),
                app_copies,
                requested.sides == Sides::Double,
                requested.colour == Colour::BlackWhite,
                dpi,
            );
            drop(dc);
            return match result {
                Ok(submitted) => {
                    let job_id = submitted.job_id;
                    let submitted_differences = submitted
                        .at_start
                        .as_ref()
                        .and_then(|snap| snap.devmode.as_ref())
                        .map(|dm| np::check(&requested, &chosen_caps, dm, app_copies, maker));
                    emit(
                        "submitted",
                        json!({ "printer": chosen, "job": submitted, "submitted_differences": submitted_differences }),
                    );
                    let history = job::watch(&chosen, job_id, Duration::from_secs(watch_seconds));
                    let left_queue = job::snapshot(&chosen, job_id).is_none();
                    emit("spooler", json!({ "job_id": job_id, "history": history, "left_queue": left_queue }));
                    0
                }
                Err(error) => {
                    let after = error.job_id.and_then(|id| job::snapshot(&chosen, id));
                    emit("print_failed", json!({ "error": error, "job_after": after }));
                    1
                }
            };
        }
        emit("stopped", json!({ "reason": "too many rounds", "printed": false }));
        0
    }
}
