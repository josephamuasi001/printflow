//! The customer's requested print settings, and how they compare with what a
//! printer can do and with what a printer's settings (a Windows DEVMODE) say.
//!
//! Pure logic with no Windows calls, so every rule here is unit tested. The
//! rule throughout: a difference is never fixed or ignored silently. Anything
//! that would print something other than what the customer asked for is
//! reported as a `Difference`, and printing is blocked.

use serde::{Deserialize, Serialize};

// DEVMODE values (wingdi.h). Repeated here so this module stays platform-free.
pub const DMPAPER_LETTER: i16 = 1;
pub const DMPAPER_A3: i16 = 8;
pub const DMPAPER_A4: i16 = 9;
pub const DMCOLOR_MONOCHROME: i16 = 1;
pub const DMCOLOR_COLOR: i16 = 2;
pub const DMDUP_SIMPLEX: i16 = 1;
/// Two-sided, flipped on the long edge (the normal choice for portrait pages).
pub const DMDUP_VERTICAL: i16 = 2;
/// Two-sided, flipped on the short edge.
pub const DMDUP_HORIZONTAL: i16 = 3;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Colour {
    BlackWhite,
    Colour,
}

/// Same values as the backend's `sides` setting.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Sides {
    Single,
    Double,
}

/// O3: how the pages sit on the sheet. `Automatic` keeps each page as the
/// file has it (turned a quarter turn only to fill the sheet); `Portrait` and
/// `Landscape` turn every page to match.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Orientation {
    #[default]
    Automatic,
    Portrait,
    Landscape,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Paper {
    A4,
    A3,
    Letter,
}

impl Paper {
    pub fn dm_code(self) -> i16 {
        match self {
            Paper::A4 => DMPAPER_A4,
            Paper::A3 => DMPAPER_A3,
            Paper::Letter => DMPAPER_LETTER,
        }
    }

    /// The Windows form name for this paper, as drivers report it.
    pub fn form_name(self) -> &'static str {
        match self {
            Paper::A4 => "A4",
            Paper::A3 => "A3",
            Paper::Letter => "Letter",
        }
    }

    pub fn parse(value: &str) -> Option<Paper> {
        match value.trim().to_ascii_uppercase().as_str() {
            "A4" => Some(Paper::A4),
            "A3" => Some(Paper::A3),
            "LETTER" => Some(Paper::Letter),
            _ => None,
        }
    }
}

/// What the customer asked for: the settings PrintFlow must reproduce.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Requested {
    pub paper: Paper,
    pub colour: Colour,
    pub sides: Sides,
    pub copies: u16,
    pub orientation: Orientation,
}

impl Requested {
    /// Landscape pages printed on both sides flip on the short edge, so the
    /// backs read the right way up; everything else flips on the long edge.
    pub fn short_edge(&self) -> bool {
        self.sides == Sides::Double && self.orientation == Orientation::Landscape
    }

    pub fn dm_colour(&self) -> i16 {
        match self.colour {
            Colour::Colour => DMCOLOR_COLOR,
            Colour::BlackWhite => DMCOLOR_MONOCHROME,
        }
    }

    pub fn dm_duplex(&self) -> i16 {
        match self.sides {
            Sides::Single => DMDUP_SIMPLEX,
            Sides::Double if self.short_edge() => DMDUP_HORIZONTAL,
            Sides::Double => DMDUP_VERTICAL,
        }
    }
}

/// What a printer can do, from `DeviceCapabilities`.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct Capabilities {
    pub printer: String,
    pub colour: bool,
    pub duplex: bool,
    /// DMPAPER_* codes the driver offers.
    pub papers: Vec<i16>,
    /// Paper names, in the same order as `papers` (for reports only).
    pub paper_names: Vec<String>,
    /// The most copies the driver itself makes in one job (0 or 1: none).
    pub max_copies: u32,
}

/// The settings a DEVMODE holds. `None` means the DEVMODE does not mark the
/// field as set (its `dmFields` bit is clear), so its value is unknown.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct DevSettings {
    pub device: String,
    pub paper_size: Option<i16>,
    pub form_name: Option<String>,
    pub colour: Option<i16>,
    pub duplex: Option<i16>,
    pub copies: Option<i16>,
    pub collate: Option<i16>,
    pub orientation: Option<i16>,
}

/// One way a printer or its settings would not give the customer what they
/// asked for. `setting` is a stable key; `message` is for staff.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Difference {
    pub setting: &'static str,
    pub requested: String,
    pub found: String,
    pub message: String,
}

fn colour_label(colour: Colour) -> &'static str {
    match colour {
        Colour::Colour => "Colour",
        Colour::BlackWhite => "Black and white",
    }
}

fn sides_label(requested: &Requested) -> &'static str {
    match requested.sides {
        Sides::Single => "Single-sided",
        Sides::Double if requested.short_edge() => "Double-sided (short edge)",
        Sides::Double => "Double-sided (long edge)",
    }
}

fn dm_colour_label(value: Option<i16>) -> String {
    match value {
        Some(DMCOLOR_COLOR) => "Colour".into(),
        Some(DMCOLOR_MONOCHROME) => "Black and white".into(),
        Some(other) => format!("unknown colour mode {other}"),
        None => "not reported".into(),
    }
}

fn dm_duplex_label(value: Option<i16>) -> String {
    match value {
        Some(DMDUP_SIMPLEX) => "Single-sided".into(),
        Some(DMDUP_VERTICAL) => "Double-sided (long edge)".into(),
        Some(DMDUP_HORIZONTAL) => "Double-sided (short edge)".into(),
        Some(other) => format!("unknown duplex mode {other}"),
        None => "not reported".into(),
    }
}

fn dm_paper_label(code: Option<i16>, form: Option<&str>) -> String {
    match (code, form) {
        (Some(DMPAPER_A4), _) => "A4".into(),
        (Some(DMPAPER_A3), _) => "A3".into(),
        (Some(DMPAPER_LETTER), _) => "Letter".into(),
        (Some(code), Some(form)) if code > 0 => format!("{form} (code {code})"),
        (Some(code), _) if code > 0 => format!("paper code {code}"),
        (_, Some(form)) => form.to_string(),
        _ => "not reported".into(),
    }
}

/// Whether the printer can do what was asked at all. Checked before the
/// dialog's result is accepted, so an unsuitable printer is refused with a
/// clear reason instead of quietly printing something else.
pub fn capability_problems(requested: &Requested, caps: &Capabilities) -> Vec<Difference> {
    let mut problems = Vec::new();
    if requested.colour == Colour::Colour && !caps.colour {
        problems.push(Difference {
            setting: "colour",
            requested: colour_label(requested.colour).into(),
            found: "Black and white only".into(),
            message: format!("{} cannot print in colour.", caps.printer),
        });
    }
    if requested.sides == Sides::Double && !caps.duplex {
        problems.push(Difference {
            setting: "sides",
            requested: sides_label(requested).into(),
            found: "Single-sided only".into(),
            message: format!("{} cannot print on both sides.", caps.printer),
        });
    }
    if !caps.papers.contains(&requested.paper.dm_code()) {
        problems.push(Difference {
            setting: "paper",
            requested: requested.paper.form_name().into(),
            found: "not offered".into(),
            message: format!("{} does not offer {} paper.", caps.printer, requested.paper.form_name()),
        });
    }
    problems
}

/// Who makes the copies. Drivers that can make several copies in one job
/// do it themselves (one job, copies set in the DEVMODE). For drivers that
/// cannot, PrintFlow sends the pages again for each copy.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum CopyMaker {
    Driver,
    PrintFlow,
}

pub fn copy_maker(requested: &Requested, caps: &Capabilities) -> CopyMaker {
    if requested.copies > 1 && caps.max_copies >= requested.copies as u32 {
        CopyMaker::Driver
    } else {
        CopyMaker::PrintFlow
    }
}

/// Copies that would come out, and how many times PrintFlow sends the
/// pages, given what the dialog returned.
///
/// When PrintFlow makes the copies, the dialog may hand back 1 (Windows 11's
/// dialog drops the copy count for drivers that cannot make copies, and shows
/// no copies box) or the count it was given (the classic dialog). Both mean
/// "as requested". Any other count is what the operator typed, and counts.
pub fn planned_copies(maker: CopyMaker, requested: &Requested, settings: &DevSettings, dialog_copies: u32) -> (u32, u32) {
    let driver = settings.copies.filter(|copies| *copies > 0).unwrap_or(1) as u32;
    let dialog = dialog_copies.max(1);
    let wanted = requested.copies as u32;
    match maker {
        CopyMaker::Driver => (driver * dialog, dialog),
        CopyMaker::PrintFlow if dialog == 1 || dialog == wanted => (driver * wanted, wanted),
        CopyMaker::PrintFlow => (driver * dialog, dialog),
    }
}

/// Compares a printer's settings with the request. `printer` gives the
/// capabilities of the same printer, so that a field the driver does not
/// report can still be judged (a black-and-white printer need not report
/// colour mode to satisfy a black-and-white request).
pub fn differences(
    requested: &Requested,
    settings: &DevSettings,
    dialog_copies: u32,
    maker: CopyMaker,
    printer: &Capabilities,
) -> Vec<Difference> {
    let mut found = Vec::new();

    let paper_ok = match (settings.paper_size, settings.form_name.as_deref()) {
        (Some(code), _) if code > 0 => code == requested.paper.dm_code(),
        (_, Some(form)) => form.eq_ignore_ascii_case(requested.paper.form_name()),
        _ => false,
    };
    if !paper_ok {
        found.push(Difference {
            setting: "paper",
            requested: requested.paper.form_name().into(),
            found: dm_paper_label(settings.paper_size, settings.form_name.as_deref()),
            message: format!("The paper is not {}.", requested.paper.form_name()),
        });
    }

    let colour_ok = match (requested.colour, settings.colour) {
        (Colour::Colour, Some(DMCOLOR_COLOR)) => true,
        // PrintFlow greys black-and-white pages itself before sending them
        // (job::print_document), so they come out black and white whatever
        // the driver keeps (several drivers, such as Microsoft Print to PDF,
        // ignore the monochrome setting).
        (Colour::BlackWhite, _) => true,
        _ => false,
    };
    if !colour_ok {
        found.push(Difference {
            setting: "colour",
            requested: colour_label(requested.colour).into(),
            found: dm_colour_label(settings.colour),
            message: format!("The colour mode is not {}.", colour_label(requested.colour).to_lowercase()),
        });
    }

    let sides_ok = match (requested.sides, settings.duplex) {
        (Sides::Single, Some(DMDUP_SIMPLEX)) => true,
        (Sides::Single, None) => !printer.duplex,
        (Sides::Double, Some(found)) => found == requested.dm_duplex(),
        _ => false,
    };
    if !sides_ok {
        found.push(Difference {
            setting: "sides",
            requested: sides_label(requested).into(),
            found: dm_duplex_label(settings.duplex),
            message: format!("The sides setting is not {}.", sides_label(requested).to_lowercase()),
        });
    }

    let (total, _) = planned_copies(maker, requested, settings, dialog_copies);
    if total != requested.copies as u32 {
        found.push(Difference {
            setting: "copies",
            requested: requested.copies.to_string(),
            found: total.to_string(),
            message: format!("{total} copies are set instead of {}.", requested.copies),
        });
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    fn colour_duplex_printer() -> Capabilities {
        Capabilities {
            printer: "Shop colour".into(),
            colour: true,
            duplex: true,
            papers: vec![DMPAPER_A4, DMPAPER_A3],
            paper_names: vec![],
            max_copies: 999,
        }
    }

    fn mono_simplex_printer() -> Capabilities {
        Capabilities {
            printer: "Shop mono".into(),
            colour: false,
            duplex: false,
            papers: vec![DMPAPER_A4],
            paper_names: vec![],
            max_copies: 1,
        }
    }

    fn request(colour: Colour, sides: Sides, copies: u16) -> Requested {
        Requested { paper: Paper::A4, colour, sides, copies, orientation: Orientation::Automatic }
    }

    fn settings(colour: Option<i16>, duplex: Option<i16>, copies: Option<i16>) -> DevSettings {
        DevSettings {
            device: "x".into(),
            paper_size: Some(DMPAPER_A4),
            form_name: Some("A4".into()),
            colour,
            duplex,
            copies,
            collate: None,
            orientation: None,
        }
    }

    #[test]
    fn matching_settings_have_no_differences() {
        let req = request(Colour::Colour, Sides::Double, 3);
        let set = settings(Some(DMCOLOR_COLOR), Some(DMDUP_VERTICAL), Some(3));
        assert!(differences(&req, &set, 1, CopyMaker::Driver, &colour_duplex_printer()).is_empty());
    }

    #[test]
    fn colour_switched_to_mono_is_a_difference() {
        let req = request(Colour::Colour, Sides::Single, 1);
        let set = settings(Some(DMCOLOR_MONOCHROME), Some(DMDUP_SIMPLEX), Some(1));
        let diffs = differences(&req, &set, 1, CopyMaker::PrintFlow, &colour_duplex_printer());
        assert_eq!(diffs.len(), 1);
        assert_eq!(diffs[0].setting, "colour");
    }

    #[test]
    fn short_edge_duplex_is_a_difference() {
        let req = request(Colour::BlackWhite, Sides::Double, 1);
        let set = settings(Some(DMCOLOR_MONOCHROME), Some(DMDUP_HORIZONTAL), Some(1));
        let diffs = differences(&req, &set, 1, CopyMaker::PrintFlow, &colour_duplex_printer());
        assert_eq!(diffs.iter().map(|d| d.setting).collect::<Vec<_>>(), vec!["sides"]);
    }

    #[test]
    fn landscape_double_sided_flips_on_the_short_edge() {
        let req = Requested { orientation: Orientation::Landscape, ..request(Colour::BlackWhite, Sides::Double, 1) };
        assert_eq!(req.dm_duplex(), DMDUP_HORIZONTAL);
        let short = settings(Some(DMCOLOR_MONOCHROME), Some(DMDUP_HORIZONTAL), Some(1));
        assert!(differences(&req, &short, 1, CopyMaker::PrintFlow, &colour_duplex_printer()).is_empty());
        let long = settings(Some(DMCOLOR_MONOCHROME), Some(DMDUP_VERTICAL), Some(1));
        let diffs = differences(&req, &long, 1, CopyMaker::PrintFlow, &colour_duplex_printer());
        assert_eq!(diffs.len(), 1);
        assert_eq!(diffs[0].requested, "Double-sided (short edge)");
        // Portrait (or single-sided landscape) keeps the long edge.
        let portrait = Requested { orientation: Orientation::Portrait, ..request(Colour::BlackWhite, Sides::Double, 1) };
        assert_eq!(portrait.dm_duplex(), DMDUP_VERTICAL);
        let single = Requested { orientation: Orientation::Landscape, ..request(Colour::BlackWhite, Sides::Single, 1) };
        assert_eq!(single.dm_duplex(), DMDUP_SIMPLEX);
    }

    #[test]
    fn short_edge_needs_a_double_sided_printer() {
        let req = Requested { orientation: Orientation::Landscape, ..request(Colour::BlackWhite, Sides::Double, 1) };
        let found = capability_problems(&req, &mono_simplex_printer());
        assert!(found.iter().any(|d| d.setting == "sides" && d.requested == "Double-sided (short edge)"));
    }

    #[test]
    fn unreported_fields_pass_only_when_the_printer_cannot_do_otherwise() {
        let req = request(Colour::BlackWhite, Sides::Single, 1);
        let set = settings(None, None, None);
        assert!(differences(&req, &set, 1, CopyMaker::PrintFlow, &mono_simplex_printer()).is_empty());
        let diffs = differences(&req, &set, 1, CopyMaker::PrintFlow, &colour_duplex_printer());
        assert_eq!(diffs.iter().map(|d| d.setting).collect::<Vec<_>>(), vec!["sides"]);
    }

    #[test]
    fn black_and_white_never_depends_on_the_driver() {
        let req = request(Colour::BlackWhite, Sides::Single, 1);
        let set = settings(Some(DMCOLOR_COLOR), Some(DMDUP_SIMPLEX), Some(1));
        assert!(differences(&req, &set, 1, CopyMaker::PrintFlow, &colour_duplex_printer()).is_empty());
    }

    #[test]
    fn driver_copies_multiply_with_dialog_copies() {
        let req = request(Colour::BlackWhite, Sides::Single, 3);
        let printer = mono_simplex_printer();
        let diff = |dm, dialog| differences(&req, &settings(None, None, dm), dialog, CopyMaker::Driver, &printer);
        assert!(diff(Some(3), 1).is_empty());
        assert!(diff(Some(1), 3).is_empty());
        let wrong = diff(Some(3), 3);
        assert_eq!(wrong[0].setting, "copies");
        assert_eq!(wrong[0].found, "9");
    }

    #[test]
    fn printflow_copies_accept_one_or_the_request_from_the_dialog() {
        let req = request(Colour::BlackWhite, Sides::Single, 3);
        let set = settings(None, None, Some(1));
        let plan = |dialog| planned_copies(CopyMaker::PrintFlow, &req, &set, dialog);
        assert_eq!(plan(1), (3, 3)); // Windows 11 dialog drops the count
        assert_eq!(plan(3), (3, 3)); // classic dialog keeps it
        assert_eq!(plan(2), (2, 2)); // operator typed 2: blocked below
        let printer = mono_simplex_printer();
        assert!(differences(&req, &set, 1, CopyMaker::PrintFlow, &printer).is_empty());
        assert_eq!(differences(&req, &set, 2, CopyMaker::PrintFlow, &printer)[0].found, "2");
        // A driver that quietly makes copies too would multiply them.
        let doubled = settings(None, None, Some(2));
        assert_eq!(differences(&req, &doubled, 1, CopyMaker::PrintFlow, &printer)[0].found, "6");
    }

    #[test]
    fn copy_maker_uses_the_driver_only_when_it_can() {
        let req = request(Colour::BlackWhite, Sides::Single, 3);
        assert_eq!(copy_maker(&req, &colour_duplex_printer()), CopyMaker::Driver);
        assert_eq!(copy_maker(&req, &mono_simplex_printer()), CopyMaker::PrintFlow);
        let one = request(Colour::BlackWhite, Sides::Single, 1);
        assert_eq!(copy_maker(&one, &colour_duplex_printer()), CopyMaker::PrintFlow);
    }

    #[test]
    fn wrong_or_missing_paper_is_a_difference() {
        let req = request(Colour::BlackWhite, Sides::Single, 1);
        let mut set = settings(None, None, None);
        set.paper_size = Some(DMPAPER_LETTER);
        assert_eq!(differences(&req, &set, 1, CopyMaker::PrintFlow, &mono_simplex_printer())[0].setting, "paper");
        set.paper_size = None;
        set.form_name = None;
        assert_eq!(differences(&req, &set, 1, CopyMaker::PrintFlow, &mono_simplex_printer())[0].found, "not reported");
        set.form_name = Some("a4".into());
        assert!(differences(&req, &set, 1, CopyMaker::PrintFlow, &mono_simplex_printer()).is_empty());
    }

    #[test]
    fn capability_problems_name_each_unsupported_setting() {
        let mut req = request(Colour::Colour, Sides::Double, 1);
        req.paper = Paper::A3;
        let problems = capability_problems(&req, &mono_simplex_printer());
        let keys: Vec<_> = problems.iter().map(|p| p.setting).collect();
        assert_eq!(keys, vec!["colour", "sides", "paper"]);
        assert!(capability_problems(&req, &colour_duplex_printer()).is_empty());
    }

    #[test]
    fn paper_parse_accepts_known_names_only() {
        assert_eq!(Paper::parse(" a4 "), Some(Paper::A4));
        assert_eq!(Paper::parse("Letter"), Some(Paper::Letter));
        assert_eq!(Paper::parse("A4 · Bond"), None);
    }
}
