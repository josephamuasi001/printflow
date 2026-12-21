//! Several shops on one PC (M1).
//!
//! Each shop has its own folder with its own database, documents, backups
//! and logs, so shops never see each other's data:
//!
//! ```text
//! %LOCALAPPDATA%\com.printflow.app\            the first shop ("main"): every
//!     data\  documents\  backups\  logs\       install before M1 keeps its data
//!     shops.json                               here, untouched
//!     shops\<32 hex>\data\ documents\ ...      every shop created later
//! ```
//!
//! The folders are the source of truth: a shop exists when its folder does.
//! `shops.json` only remembers display names (shown on the Choose your shop
//! screen) and which shop was open last. A missing or damaged `shops.json`
//! never loses a shop, it only loses those labels.
//!
//! A shop's folder is always derived from its id, which is checked to be
//! "main" or exactly 32 lowercase hex characters; no path ever comes from the
//! web page.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub const MAIN_ID: &str = "main";
const REGISTRY_FILE: &str = "shops.json";
const SHOPS_DIR: &str = "shops";
const NAME_MAX_CHARS: usize = 80;

/// Is `id` a shop id: "main", or 32 lowercase hex characters?
pub fn valid_id(id: &str) -> bool {
    id == MAIN_ID || (id.len() == 32 && id.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
}

/// The folder of shop `id` inside `root` (%LOCALAPPDATA%\com.printflow.app).
pub fn folder(root: &Path, id: &str) -> Result<PathBuf, String> {
    if !valid_id(id) {
        return Err("Unknown shop.".into());
    }
    Ok(if id == MAIN_ID { root.to_path_buf() } else { root.join(SHOPS_DIR).join(id) })
}

#[derive(Debug, Default, Serialize, Deserialize, PartialEq)]
struct Registry {
    #[serde(default)]
    names: BTreeMap<String, String>,
    #[serde(default)]
    last_opened: Option<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Shop {
    pub id: String,
    /// The shop's name as last seen; None until it has been opened and named.
    pub name: Option<String>,
    /// Has this shop been set up (it has a database)?
    pub set_up: bool,
}

fn read_registry(root: &Path) -> Registry {
    match fs::read_to_string(root.join(REGISTRY_FILE)) {
        Ok(text) => serde_json::from_str(&text).unwrap_or_else(|error| {
            crate::desktop_log::warn(&format!("shops.json could not be read ({error}); shop names will be shown again once each shop is opened"));
            Registry::default()
        }),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Registry::default(),
        Err(error) => {
            crate::desktop_log::warn(&format!("shops.json could not be opened: {error}"));
            Registry::default()
        }
    }
}

/// Save via a temporary file and a rename, so a crash never leaves half a file.
fn write_registry(root: &Path, registry: &Registry) -> io::Result<()> {
    fs::create_dir_all(root)?;
    let text = serde_json::to_string_pretty(registry).map_err(io::Error::other)?;
    let temporary = root.join("shops.json.tmp");
    fs::write(&temporary, text)?;
    fs::rename(&temporary, root.join(REGISTRY_FILE))
}

fn has_database(folder: &Path) -> bool {
    folder.join("data").join("printflow.db").is_file()
}

/// Every shop on this PC: "main" first, then the others by name.
pub fn list(root: &Path) -> Vec<Shop> {
    let registry = read_registry(root);
    let mut others = Vec::new();
    if let Ok(entries) = fs::read_dir(root.join(SHOPS_DIR)) {
        for entry in entries.flatten() {
            let id = entry.file_name().to_string_lossy().into_owned();
            // Only real folders with a valid id; links and stray files are ignored.
            let is_dir = entry.file_type().map(|kind| kind.is_dir()).unwrap_or(false);
            if id != MAIN_ID && valid_id(&id) && is_dir {
                others.push(Shop { name: registry.names.get(&id).cloned(), set_up: has_database(&entry.path()), id });
            }
        }
    }
    others.sort_by(|a, b| {
        let key = |shop: &Shop| (shop.name.is_none(), shop.name.clone().unwrap_or_default().to_lowercase(), shop.id.clone());
        key(a).cmp(&key(b))
    });
    let main = Shop { id: MAIN_ID.into(), name: registry.names.get(MAIN_ID).cloned(), set_up: has_database(root) };
    // An empty first slot (its shop was moved off) is only offered when there
    // is no other shop; "Create a new shop" covers it otherwise.
    if !main.set_up && !others.is_empty() {
        return others;
    }
    std::iter::once(main).chain(others).collect()
}

/// The shop to open at start: the last one opened, if it still exists.
pub fn last_opened(root: &Path) -> String {
    read_registry(root)
        .last_opened
        .filter(|id| valid_id(id) && exists(root, id))
        .unwrap_or_else(|| MAIN_ID.into())
}

pub fn exists(root: &Path, id: &str) -> bool {
    match folder(root, id) {
        Ok(path) => id == MAIN_ID || path.is_dir(),
        Err(_) => false,
    }
}

pub fn remember_opened(root: &Path, id: &str) -> io::Result<()> {
    let mut registry = read_registry(root);
    registry.last_opened = Some(id.to_string());
    write_registry(root, &registry)
}

/// Remember a shop's name for the Choose your shop screen (one line, at most 80 characters).
pub fn remember_name(root: &Path, id: &str, name: &str) -> Result<(), String> {
    if !exists(root, id) {
        return Err("Unknown shop.".into());
    }
    let clean: String = name.split_whitespace().collect::<Vec<_>>().join(" ");
    if clean.is_empty() || clean.chars().count() > NAME_MAX_CHARS || clean.chars().any(char::is_control) {
        return Err("Invalid shop name.".into());
    }
    let mut registry = read_registry(root);
    if registry.names.get(id) == Some(&clean) {
        return Ok(());
    }
    registry.names.insert(id.to_string(), clean);
    write_registry(root, &registry).map_err(|error| format!("Could not save the list of shops: {error}"))
}

/// Make an empty folder for a new shop and return its id.
pub fn create(root: &Path, new_id: impl FnOnce() -> io::Result<String>) -> Result<String, String> {
    let id = new_id().map_err(|error| format!("Could not make a shop id: {error}"))?;
    if !valid_id(&id) || id == MAIN_ID {
        return Err("Could not make a shop id.".into());
    }
    let path = folder(root, &id)?;
    fs::create_dir_all(root.join(SHOPS_DIR)).map_err(|error| format!("Could not create the shops folder: {error}"))?;
    // create_dir (not _all): fails if it somehow exists already, so no shop is ever reused.
    fs::create_dir(&path).map_err(|error| format!("Could not create the new shop's folder: {error}"))?;
    Ok(id)
}

/// What makes up a shop inside its folder. For "main" these sit in the root,
/// beside shops.json, the shared desktop log and the other shops, which stay.
const SHOP_PARTS: [&str; 4] = ["documents", "backups", "quarantine", "data"];

/// Remove a shop's data from this PC (M3). Only call after its copy was
/// checked. Another shop's folder is first renamed out of the list, so even a
/// half-finished removal never shows a broken shop.
pub fn remove(root: &Path, id: &str) -> Result<(), String> {
    let folder = folder(root, id)?;
    if id == MAIN_ID {
        // The database last: until then the shop can still be opened.
        for part in SHOP_PARTS {
            let path = folder.join(part);
            if path.exists() {
                fs::remove_dir_all(&path).map_err(|error| format!("Could not remove the shop's {part} folder: {error}"))?;
            }
        }
    } else {
        let leaving = root.join(SHOPS_DIR).join(format!("removing-{id}"));
        fs::rename(&folder, &leaving).map_err(|error| format!("Could not remove the shop: {error}"))?;
        fs::remove_dir_all(&leaving).map_err(|error| format!("The shop is out of the list, but some files could not be deleted: {error}"))?;
    }
    let mut registry = read_registry(root);
    registry.names.remove(id);
    if registry.last_opened.as_deref() == Some(id) {
        registry.last_opened = None;
    }
    write_registry(root, &registry).map_err(|error| format!("Could not save the list of shops: {error}"))
}

/// After removing shop `removed`: another shop that is set up, else the main slot.
pub fn next_after_removal(root: &Path, removed: &str) -> String {
    list(root)
        .into_iter()
        .find(|shop| shop.id != removed && shop.set_up)
        .map(|shop| shop.id)
        .unwrap_or_else(|| MAIN_ID.into())
}

/// Forget a folder that never became a shop (a failed bring-in).
pub fn discard_new(root: &Path, id: &str) {
    if id == MAIN_ID {
        return;
    }
    if let Ok(path) = folder(root, id) {
        let _ = fs::remove_dir_all(path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_root(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("printflow-shops-test-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        root
    }

    const A: &str = "0123456789abcdef0123456789abcdef";
    const B: &str = "fedcba9876543210fedcba9876543210";

    #[test]
    fn ids_are_main_or_32_lowercase_hex() {
        assert!(valid_id("main"));
        assert!(valid_id(A));
        for bad in ["", "MAIN", "..", "../main", "0123456789ABCDEF0123456789ABCDEF", "0123", "0123456789abcdef0123456789abcdeg", "shops\\x"] {
            assert!(!valid_id(bad), "{bad}");
        }
    }

    #[test]
    fn main_is_the_root_and_others_live_under_shops() {
        let root = Path::new(r"C:\data\com.printflow.app");
        assert_eq!(folder(root, "main").unwrap(), root);
        assert_eq!(folder(root, A).unwrap(), root.join("shops").join(A));
        assert!(folder(root, "..").is_err());
    }

    #[test]
    fn a_new_install_has_just_the_main_shop() {
        let root = temp_root("new");
        assert_eq!(list(&root), vec![Shop { id: "main".into(), name: None, set_up: false }]);
        assert_eq!(last_opened(&root), "main");
    }

    #[test]
    fn an_existing_install_is_the_main_shop_untouched() {
        let root = temp_root("existing");
        fs::create_dir_all(root.join("data")).unwrap();
        fs::write(root.join("data").join("printflow.db"), b"x").unwrap();
        let shops = list(&root);
        assert_eq!(shops, vec![Shop { id: "main".into(), name: None, set_up: true }]);
        assert!(!root.join("shops.json").exists(), "listing writes nothing");
    }

    #[test]
    fn create_name_list_and_remember_the_last_opened() {
        let root = temp_root("create");
        fs::create_dir_all(root.join("data")).unwrap();
        fs::write(root.join("data").join("printflow.db"), b"x").unwrap();
        let id = create(&root, || Ok(A.to_string())).unwrap();
        assert!(root.join("shops").join(A).is_dir());
        assert!(create(&root, || Ok(A.to_string())).is_err(), "never reuses a folder");
        create(&root, || Ok(B.to_string())).unwrap();

        remember_name(&root, "main", "Faya  Consult").unwrap();
        remember_name(&root, &id, "Accra Print Hub").unwrap();
        let names: Vec<_> = list(&root).into_iter().map(|s| (s.id, s.name)).collect();
        assert_eq!(
            names,
            vec![
                ("main".into(), Some("Faya Consult".into())),
                (A.into(), Some("Accra Print Hub".into())),
                (B.into(), None),
            ]
        );

        remember_opened(&root, &id).unwrap();
        assert_eq!(last_opened(&root), id);
        fs::remove_dir_all(root.join("shops").join(A)).unwrap();
        assert_eq!(last_opened(&root), "main", "a removed shop falls back to main");
    }

    #[test]
    fn bad_input_is_refused() {
        let root = temp_root("bad");
        assert!(remember_name(&root, B, "Ghost").is_err(), "unknown shop");
        assert!(remember_name(&root, "main", "   ").is_err());
        assert!(remember_name(&root, "main", "line\u{0007}bell").is_err());
        assert!(remember_name(&root, "main", &"x".repeat(81)).is_err());
        assert!(create(&root, || Ok("../evil".into())).is_err());
        assert!(create(&root, || Ok("main".into())).is_err());
    }

    #[test]
    fn removing_a_shop_keeps_everything_else() {
        let root = temp_root("remove");
        for part in ["data", "documents", "backups", "logs"] {
            fs::create_dir_all(root.join(part)).unwrap();
            fs::write(root.join(part).join("file"), b"x").unwrap();
        }
        let other = create(&root, || Ok(A.to_string())).unwrap();
        fs::create_dir_all(root.join("shops").join(&other).join("data")).unwrap();
        remember_name(&root, "main", "Old Main").unwrap();
        remember_name(&root, &other, "Other Shop").unwrap();
        remember_opened(&root, &other).unwrap();

        remove(&root, &other).unwrap();
        assert!(!root.join("shops").join(&other).exists());
        assert!(!root.join("shops").join(format!("removing-{other}")).exists());
        assert!(root.join("data").join("file").exists(), "main untouched");
        assert_eq!(last_opened(&root), "main");

        remove(&root, "main").unwrap();
        for part in ["data", "documents", "backups"] {
            assert!(!root.join(part).exists(), "{part} removed");
        }
        assert!(root.join("logs").join("file").exists(), "the shared desktop log stays");
        assert_eq!(list(&root), vec![Shop { id: "main".into(), name: None, set_up: false }]);
        assert!(remove(&root, "../x").is_err());
    }

    #[test]
    fn an_empty_first_slot_is_hidden_while_other_shops_exist() {
        let root = temp_root("empty-main");
        let other = create(&root, || Ok(A.to_string())).unwrap();
        fs::create_dir_all(root.join("shops").join(&other).join("data")).unwrap();
        fs::write(root.join("shops").join(&other).join("data").join("printflow.db"), b"x").unwrap();
        assert_eq!(list(&root).into_iter().map(|s| s.id).collect::<Vec<_>>(), vec![A.to_string()]);
        assert_eq!(next_after_removal(&root, "main"), A);
        assert_eq!(next_after_removal(&root, A), "main");
    }

    #[test]
    fn a_damaged_list_loses_only_names() {
        let root = temp_root("damaged");
        fs::create_dir_all(root.join("data")).unwrap();
        fs::write(root.join("data").join("printflow.db"), b"x").unwrap();
        create(&root, || Ok(A.to_string())).unwrap();
        fs::write(root.join("shops.json"), b"{not json").unwrap();
        fs::write(root.join("shops").join("notes.txt"), b"stray file").unwrap();
        let ids: Vec<_> = list(&root).into_iter().map(|s| s.id).collect();
        assert_eq!(ids, vec!["main".to_string(), A.to_string()]);
        assert_eq!(last_opened(&root), "main");
    }
}
