//! Portal P3: open a working copy of an Office file in Word, Excel or
//! PowerPoint, only when staff click "Open in ...".
//!
//! The backend makes the copy (never the original) in
//! `<data dir>\documents\working\<document id hex>\<name>` and returns its
//! name. This command opens only a file of exactly that form, with an Office
//! or RTF extension, that already exists inside that folder: the page can
//! never use it to open any other file or program. Windows opens it with
//! the program registered for the extension. Nothing is printed.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use tauri::{AppHandle, Runtime, State};

use crate::backend::BackendManager;
use tauri_plugin_opener::OpenerExt;

const EXTENSIONS: [&str; 7] = ["doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf"];

/// `0190a1b2-...` (a UUID as the API returns it) -> its 32 hex digits.
fn document_hex(id: &str) -> Option<String> {
    let bytes = id.as_bytes();
    if bytes.len() != 36 {
        return None;
    }
    for (i, b) in bytes.iter().enumerate() {
        let ok = match i {
            8 | 13 | 18 | 23 => *b == b'-',
            _ => b.is_ascii_digit() || (b'a'..=b'f').contains(b),
        };
        if !ok {
            return None;
        }
    }
    Some(id.replace('-', ""))
}

fn digits(s: &str, n: usize) -> bool {
    s.len() == n && s.bytes().all(|b| b.is_ascii_digit())
}

/// `PF-2026-FAYA-000123-line2.docx` (the line part is optional), the same
/// form the backend uses (services/documents/storage.py).
fn valid_name(name: &str) -> bool {
    let Some((stem, extension)) = name.rsplit_once('.') else {
        return false;
    };
    if !EXTENSIONS.contains(&extension) {
        return false;
    }
    let (number, line) = match stem.split_once("-line") {
        Some((number, line)) => (number, Some(line)),
        None => (stem, None),
    };
    if let Some(line) = line {
        if line.is_empty() || line.len() > 4 || !line.bytes().all(|b| b.is_ascii_digit()) {
            return false;
        }
    }
    let parts: Vec<&str> = number.split('-').collect();
    parts.len() == 4
        && parts[0] == "PF"
        && digits(parts[1], 4)
        && parts[2].len() == 4
        && parts[2].bytes().all(|b| b.is_ascii_uppercase())
        && digits(parts[3], 6)
}

/// The working copy's path, only if it is a plain file inside the working folder.
fn working_copy_path(data_dir: &Path, document_id: &str, file_name: &str) -> Result<PathBuf, String> {
    let hex = document_hex(document_id).ok_or_else(|| "Invalid document id".to_string())?;
    if !valid_name(file_name) {
        return Err("Invalid working copy name".to_string());
    }
    let root = data_dir.join("documents").join("working");
    let path = root.join(&hex).join(file_name);
    let metadata = std::fs::symlink_metadata(&path).map_err(|_| "The working copy was not found".to_string())?;
    if !metadata.is_file() {
        return Err("The working copy was not found".to_string());
    }
    let real_root = root.canonicalize().map_err(|_| "The working copy was not found".to_string())?;
    let real = path.canonicalize().map_err(|_| "The working copy was not found".to_string())?;
    if !real.starts_with(&real_root) {
        return Err("The working copy was not found".to_string());
    }
    Ok(real)
}

#[tauri::command]
pub fn open_working_copy<R: Runtime>(
    app: AppHandle<R>,
    manager: State<'_, Arc<BackendManager>>,
    document_id: String,
    file_name: String,
) -> Result<(), String> {
    // The open shop's folder (M1), never another shop's.
    let data_dir = manager.data_dir();
    let path = working_copy_path(&data_dir, &document_id, &file_name)?;
    app.opener()
        .open_path(path.to_string_lossy(), None::<&str>)
        .map_err(|_| "Windows could not open the file. Is Microsoft Office installed?".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_follow_the_backend_form() {
        assert!(valid_name("PF-2026-FAYA-000123-line2.docx"));
        assert!(valid_name("PF-2026-FAYA-000123.pptx"));
        assert!(!valid_name("PF-2026-FAYA-000123-line2.exe"));
        assert!(!valid_name("PF-2026-FAYA-000123-line.docx"));
        assert!(!valid_name("..\\PF-2026-FAYA-000123.docx"));
        assert!(!valid_name("PF-2026-faya-000123.docx"));
        assert!(!valid_name("CV.docx"));
        assert!(!valid_name("PF-2026-FAYA-000123.docx.bat"));
    }

    #[test]
    fn ids_must_be_uuids() {
        assert_eq!(
            document_hex("0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b").as_deref(),
            Some("0190a1b2c3d47e5f8a9b0c1d2e3f4a5b")
        );
        assert!(document_hex("..\\..\\Windows").is_none());
        assert!(document_hex("0190A1B2-C3D4-7E5F-8A9B-0C1D2E3F4A5B").is_none());
    }

    #[test]
    fn only_existing_files_inside_the_working_folder_open() {
        let base = std::env::temp_dir().join(format!("printflow-office-{}", std::process::id()));
        let id = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b";
        let folder = base.join("documents").join("working").join("0190a1b2c3d47e5f8a9b0c1d2e3f4a5b");
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("PF-2026-FAYA-000001-line1.docx"), b"x").unwrap();
        assert!(working_copy_path(&base, id, "PF-2026-FAYA-000001-line1.docx").is_ok());
        assert!(working_copy_path(&base, id, "PF-2026-FAYA-000001-line2.docx").is_err());
        std::fs::create_dir_all(folder.join("PF-2026-FAYA-000001-line3.docx")).unwrap();
        assert!(working_copy_path(&base, id, "PF-2026-FAYA-000001-line3.docx").is_err());
        std::fs::remove_dir_all(&base).unwrap();
    }
}
