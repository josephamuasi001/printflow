//! Starts, watches and stops the Python backend.
//!
//! Lifecycle:
//!
//! ```text
//!            launch()                handshake + health OK
//!   ───────► Starting ─────────────────────────────────► Ready { port }
//!               │ timeout / exit / bad handshake             │ backend exits
//!               ▼                                            ▼
//!            Failed { reason } ◄────────────────────────────┘
//!               │ restart_backend (Retry button)
//!               └──────► Starting ...
//!   App exit: any state ──► Stopped (graceful stop, then the Job kills leftovers)
//! ```
//!
//! Every launch gets a new `generation` number. Background threads remember
//! the generation they belong to and are ignored once it is out of date, so a
//! slow thread from an old backend can never change the state of a new one.

mod health;
mod job;
pub(crate) mod token;

use std::collections::VecDeque;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, State};

use crate::desktop_log;
use crate::shops;
use job::Job;

/// Event sent to the frontend whenever the status changes.
pub const STATUS_EVENT: &str = "backend-status";

const HANDSHAKE_PREFIX: &str = "PRINTFLOW_READY ";
#[cfg(any(not(debug_assertions), test))]
const BUNDLED_BACKEND_FILENAME: &str = "printflow-backend.exe";
/// The backend prepares the database (integrity check, verified backup,
/// migrations) before its handshake, and a packaged one-file exe also unpacks
/// itself on first start. Both can take a while on a large database.
const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(120);
const HEALTH_CHECK_TIMEOUT: Duration = Duration::from_secs(5);
const HEALTH_RETRY_INTERVAL: Duration = Duration::from_millis(200);
/// How long to wait for a clean shutdown before the Job kills the backend.
const GRACEFUL_STOP_TIMEOUT: Duration = Duration::from_secs(5);
/// Lines of backend stderr kept in memory for failure reports.
const STDERR_TAIL_LINES: usize = 40;

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "camelCase")]
pub enum BackendStatus {
    Starting,
    Ready { port: u16 },
    Failed { reason: String },
    Stopped,
}

/// What `get_backend_info` returns to React. The token is only included once
/// the backend is ready. See docs/phase-2-backend-foundation.md for why
/// exposing it to the webview is acceptable.
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendInfo {
    #[serde(flatten)]
    status: BackendStatus,
    token: Option<String>,
    log_dir: PathBuf,
    /// The open shop (M1): "main" or its 32-character id.
    shop_id: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RecoveryBackup {
    id: Option<String>,
    name: String,
    kind: String,
    created_at: Option<String>,
    size_bytes: u64,
    restorable: bool,
    issue: Option<String>,
}

#[derive(Deserialize)]
struct Handshake {
    port: u16,
    pid: u32,
    version: String,
}

type StderrTail = Arc<Mutex<VecDeque<String>>>;

/// Why a start attempt failed. `ExitedEarly` is turned into a message only
/// after the process has ended, because the message depends on its exit code.
enum StartError {
    Message(String),
    ExitedEarly,
}

impl From<String> for StartError {
    fn from(message: String) -> Self {
        StartError::Message(message)
    }
}

impl From<&str> for StartError {
    fn from(message: &str) -> Self {
        StartError::Message(message.to_string())
    }
}

/// User-facing explanation of the backend's exit codes
/// (see backend/app/__main__.py and backend/app/db/startup.py).
fn startup_exit_message(code: Option<i32>) -> String {
    match code {
        Some(2) => "The backend rejected its configuration or API token.".into(),
        Some(3) => "The backend could not start its local server.".into(),
        Some(4) => "A database update failed and was undone. Your data was not changed, and the \
                    backup made before the update was kept."
            .into(),
        Some(5) => "The database could not be backed up safely before an update, so the update was \
                    not attempted. Check that the disk has free space."
            .into(),
        Some(6) => "The database could not be opened safely. It may be damaged, or it was created by a \
                    newer version of PrintFlow. It was not modified."
            .into(),
        Some(code) => format!("The backend stopped during startup (exit code {code})."),
        None => "The backend stopped during startup.".into(),
    }
}

/// A running backend process and everything needed to stop it.
struct Running {
    /// Closing stdin asks the backend to shut down gracefully.
    stdin: Option<ChildStdin>,
    child: Child,
    token: String,
    stderr_tail: StderrTail,
    /// Declared last so it is dropped last: dropping the job kills the
    /// process tree if it is still running.
    job: Job,
}

struct Inner {
    status: BackendStatus,
    generation: u64,
    running: Option<Running>,
    /// The open shop and its folder (M1: several shops on one PC). Changed
    /// only by `open_shop`, together with a new generation.
    shop_id: String,
    data_dir: PathBuf,
}

pub struct BackendManager {
    /// False after the page first asked (take_first_page_load): a reloaded
    /// page then knows PrintFlow did not just start.
    first_page_load: std::sync::atomic::AtomicBool,
    app: AppHandle,
    /// %LOCALAPPDATA%\com.printflow.app: holds every shop (see shops.rs).
    root_dir: PathBuf,
    resource_dir: PathBuf,
    inner: Mutex<Inner>,
}

fn lock(mutex: &Mutex<Inner>) -> MutexGuard<'_, Inner> {
    // A panic in another thread must not stop us from shutting the backend down.
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

impl BackendManager {
    /// Starts on the shop that was open last (or "main", the folder every
    /// install before M1 already uses).
    pub fn new(app: AppHandle, root_dir: PathBuf, resource_dir: PathBuf) -> Self {
        let shop_id = shops::last_opened(&root_dir);
        let data_dir = shops::folder(&root_dir, &shop_id).unwrap_or_else(|_| root_dir.clone());
        Self {
            first_page_load: std::sync::atomic::AtomicBool::new(true),
            app,
            root_dir,
            resource_dir,
            inner: Mutex::new(Inner { status: BackendStatus::Stopped, generation: 0, running: None, shop_id, data_dir }),
        }
    }

    /// True only the first time it is asked in this run of PrintFlow.
    pub fn take_first_page_load(&self) -> bool {
        self.first_page_load.swap(false, std::sync::atomic::Ordering::SeqCst)
    }

    /// The open shop's folder. Never call while holding `inner`.
    pub fn data_dir(&self) -> PathBuf {
        lock(&self.inner).data_dir.clone()
    }

    pub fn root_dir(&self) -> &Path {
        &self.root_dir
    }

    pub fn shop_id(&self) -> String {
        lock(&self.inner).shop_id.clone()
    }

    /// V3: the backend as the one-time print watch setup helper, and the file
    /// it writes its result to (in the open shop's data folder, where the
    /// running backend picks it up). The caller starts it as administrator.
    pub fn print_watch_setup_command(&self) -> Result<(Command, PathBuf), String> {
        let result = self.data_dir().join("data").join("print-watch-setup.json");
        let command = helper_command(&self.resource_dir, &[std::ffi::OsStr::new("--print-watch-setup"), result.as_os_str()])?;
        Ok((command, result))
    }

    pub fn info(&self) -> BackendInfo {
        let inner = lock(&self.inner);
        let token = match inner.status {
            BackendStatus::Ready { .. } => inner.running.as_ref().map(|r| r.token.clone()),
            _ => None,
        };
        BackendInfo {
            status: inner.status.clone(),
            token,
            log_dir: inner.data_dir.join("logs"),
            shop_id: inner.shop_id.clone(),
        }
    }

    /// Close the open shop and start PrintFlow on shop `id` (M1). Returns once
    /// the switch has begun; progress arrives as backend-status events, as
    /// with any start. The old backend is stopped gracefully first.
    pub fn open_shop(self: &Arc<Self>, id: &str) -> Result<(), String> {
        if !shops::exists(&self.root_dir, id) {
            return Err("Unknown shop.".into());
        }
        let data_dir = shops::folder(&self.root_dir, id)?;
        let (generation, previous) = {
            let mut inner = lock(&self.inner);
            inner.generation += 1; // any start in progress for the old shop is superseded
            let previous = inner.running.take();
            inner.shop_id = id.to_string();
            inner.data_dir = data_dir;
            self.set_status(&mut inner, BackendStatus::Starting);
            (inner.generation, previous)
        };
        if let Err(error) = shops::remember_opened(&self.root_dir, id) {
            desktop_log::warn(&format!("Could not remember the open shop: {error}"));
        }
        desktop_log::info(if id == shops::MAIN_ID { "Opening the main shop" } else { "Opening another shop" });

        let manager = Arc::clone(self);
        thread::spawn(move || {
            if let Some(previous) = previous {
                stop_process(previous);
            }
            if let Err(error) = manager.start_process(generation) {
                manager.fail(generation, error);
            }
        });
        Ok(())
    }

    /// Run the backend as a helper (M3 shop copies) and return its stdout.
    fn run_helper(&self, args: &[&std::ffi::OsStr]) -> Result<String, String> {
        let mut command = helper_command(&self.resource_dir, args)?;
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let output = command
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(Stdio::null())
            .output()
            .map_err(|error| format!("Could not start the helper: {error}"))?;
        if !output.status.success() {
            let reason = String::from_utf8_lossy(&output.stderr).trim().trim_start_matches("PrintFlow backend: ").to_string();
            return Err(if reason.is_empty() { format!("The helper failed ({})", output.status) } else { reason });
        }
        Ok(String::from_utf8_lossy(&output.stdout).into_owned())
    }

    /// Shop copies on the Desktop and USB drives (M3).
    pub fn list_shop_copies(&self) -> Result<Vec<ShopCopy>, String> {
        let output = self.run_helper(&["--list-shop-copies".as_ref()])?;
        serde_json::from_str(output.trim()).map_err(|error| format!("The list of shop copies could not be read: {error}"))
    }

    /// M3: the open shop's copy was made; check it once more with the shop
    /// closed, then remove the shop from this PC and open another shop
    /// (or the empty first slot when there is none).
    /// If the check fails, nothing is removed and the shop opens again.
    pub fn remove_shop_after_move(self: &Arc<Self>, copy_path: &str) -> Result<(), String> {
        let id = self.shop_id();
        let shop_dir = self.data_dir();
        self.shutdown();
        let checked = self.run_helper(&[
            "--verify-shop-copy".as_ref(),
            std::ffi::OsStr::new(copy_path),
            shop_dir.as_os_str(),
        ]);
        if let Err(error) = checked {
            desktop_log::warn(&format!("Shop not removed, the copy check failed: {error}"));
            self.open_shop(&id)?;
            return Err(format!("Nothing was removed: {error}"));
        }
        let removed = shops::remove(&self.root_dir, &id);
        match &removed {
            Ok(()) => desktop_log::info("Shop moved off this PC after its copy was checked"),
            Err(error) => desktop_log::error(&format!("Removing the moved shop did not finish: {error}")),
        }
        self.open_shop(&shops::next_after_removal(&self.root_dir, &id))?;
        removed
    }

    /// M3: bring a shop in from a copy into a new folder, then open it.
    pub fn bring_in_shop(self: &Arc<Self>, copy_path: &str) -> Result<String, String> {
        let id = shops::create(&self.root_dir, || token::generate().map(|token| token[..32].to_string()))?;
        let target = shops::folder(&self.root_dir, &id)?;
        let output = match self.run_helper(&["--import-shop-copy".as_ref(), std::ffi::OsStr::new(copy_path), target.as_os_str()]) {
            Ok(output) => output,
            Err(error) => {
                shops::discard_new(&self.root_dir, &id);
                return Err(error);
            }
        };
        if let Ok(copy) = serde_json::from_str::<ShopCopy>(output.trim()) {
            let _ = shops::remember_name(&self.root_dir, &id, &copy.shop_name);
        }
        desktop_log::info("Shop brought in from a copy");
        self.open_shop(&id)?;
        Ok(id)
    }

    /// Make an empty folder for a new shop and open it; the first-run
    /// "Create your shop" steps then set it up.
    pub fn create_shop(self: &Arc<Self>) -> Result<String, String> {
        let id = shops::create(&self.root_dir, || token::generate().map(|token| token[..32].to_string()))?;
        desktop_log::info("New shop folder created");
        self.open_shop(&id)?;
        Ok(id)
    }

    pub fn recovery_backups(&self) -> Result<Vec<RecoveryBackup>, String> {
        let data_dir = self.data_dir();
        let mut backups = Vec::new();
        for kind in ["daily", "manual", "pre-migration", "before-restore"] {
            let directory = data_dir.join("backups").join(kind);
            let entries = match fs::read_dir(&directory) {
                Ok(entries) => entries,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                Err(error) => return Err(format!("Could not list local backups: {error}")),
            };
            for entry in entries {
                let entry = entry.map_err(|error| format!("Could not read the backup list: {error}"))?;
                let path = entry.path();
                if path.extension().and_then(|extension| extension.to_str()) != Some("db")
                    || !entry
                        .file_type()
                        .map_err(|error| format!("Could not inspect a backup file: {error}"))?
                        .is_file()
                {
                    continue;
                }

                let name = entry.file_name().to_string_lossy().into_owned();
                let size_bytes = entry
                    .metadata()
                    .map_err(|error| format!("Could not inspect backup {name}: {error}"))?
                    .len();
                let manifest_path = path.with_extension("json");
                let manifest_result = fs::read_to_string(&manifest_path)
                    .map_err(|error| error.to_string())
                    .and_then(|contents| {
                        serde_json::from_str::<serde_json::Value>(&contents).map_err(|error| error.to_string())
                    });
                let manifest = manifest_result.ok();
                let id = manifest
                    .as_ref()
                    .and_then(|value| value.get("sha256"))
                    .and_then(serde_json::Value::as_str)
                    .map(str::to_string);
                let created_at = manifest
                    .as_ref()
                    .and_then(|value| value.get("created_at"))
                    .and_then(serde_json::Value::as_str)
                    .map(str::to_string);
                let valid = manifest.as_ref().is_some_and(|value| {
                    value.get("file").and_then(serde_json::Value::as_str) == Some(name.as_str())
                        && value.get("kind").and_then(serde_json::Value::as_str) == Some(kind)
                        && id.as_deref().is_some_and(valid_checksum)
                        && created_at.is_some()
                });
                backups.push(RecoveryBackup {
                    id: if valid { id } else { None },
                    name,
                    kind: kind.to_string(),
                    created_at,
                    size_bytes,
                    restorable: valid,
                    issue: if valid {
                        None
                    } else {
                        Some("Backup metadata is missing or invalid; it cannot be restored.".into())
                    },
                });
            }
        }
        backups.sort_by(|left, right| right.created_at.cmp(&left.created_at));
        Ok(backups)
    }

    /// Validate and stage a local backup without a database session, then
    /// restart the backend against the restored database.
    pub fn recover_from_backup(self: &Arc<Self>, backup_id: &str) -> Result<(), String> {
        if !valid_checksum(backup_id) {
            return Err("Invalid backup identifier.".into());
        }
        let mut command = recovery_helper_command(&self.resource_dir, backup_id)?;
        let output = command
            .env("PRINTFLOW_DATA_DIR", self.data_dir())
            .env("PRINTFLOW_ENV", "production")
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(Stdio::null())
            .output()
            .map_err(|error| format!("Could not start the local recovery helper: {error}"))?;
        if !output.status.success() {
            let reason = String::from_utf8_lossy(&output.stderr).trim().to_string();
            return Err(if reason.is_empty() {
                format!("The recovery helper failed ({})", output.status)
            } else {
                reason
            });
        }
        let response: serde_json::Value = serde_json::from_slice(&output.stdout)
            .map_err(|error| format!("The recovery helper returned an invalid response: {error}"))?;
        let restore_id = response
            .get("restore_id")
            .and_then(serde_json::Value::as_str)
            .ok_or("The recovery helper did not return a restore request.")?;
        self.restore_from_staged_backup(restore_id)
    }

    fn set_status(&self, inner: &mut Inner, status: BackendStatus) {
        inner.status = status.clone();
        let _ = self.app.emit(STATUS_EVENT, status);
    }

    /// Start the backend (or restart it). Returns immediately; the work runs
    /// on a background thread and progress is reported through events.
    pub fn launch(self: &Arc<Self>) {
        let (generation, previous) = {
            let mut inner = lock(&self.inner);
            if inner.status == BackendStatus::Starting {
                return; // already starting, e.g. Retry clicked twice
            }
            inner.generation += 1;
            let previous = inner.running.take();
            self.set_status(&mut inner, BackendStatus::Starting);
            (inner.generation, previous)
        };

        let manager = Arc::clone(self);
        thread::spawn(move || {
            if let Some(previous) = previous {
                stop_process(previous);
            }
            if let Err(error) = manager.start_process(generation) {
                manager.fail(generation, error);
            }
        });
    }

    /// Stop the backend when PrintFlow exits. Blocks for up to
    /// GRACEFUL_STOP_TIMEOUT.
    pub fn shutdown(&self) {
        let running = {
            let mut inner = lock(&self.inner);
            inner.generation += 1; // invalidate all background threads
            inner.status = BackendStatus::Stopped;
            inner.running.take()
        };
        if let Some(running) = running {
            stop_process(running);
        }
    }

    /// Replace the live database with a backend-verified, one-use staged
    /// backup. The old database files are preserved in a quarantine folder.
    pub fn restore_from_staged_backup(self: &Arc<Self>, restore_id: &str) -> Result<(), String> {
        self.shutdown();
        let data_dir = self.data_dir();
        if let Err(error) = install_staged_database(&data_dir, restore_id) {
            if data_dir.join("data").join("printflow.db").is_file() {
                self.launch();
            }
            return Err(error);
        }
        desktop_log::info(&format!("Database restore {restore_id} applied; old files preserved in quarantine"));
        self.launch();
        Ok(())
    }

    fn start_process(self: &Arc<Self>, generation: u64) -> Result<(), StartError> {
        desktop_log::info("Starting backend");
        let token = token::generate().map_err(|e| format!("Could not generate the API token: {e}"))?;

        let mut command = backend_command(&self.resource_dir)?;
        command
            .env("PRINTFLOW_DATA_DIR", self.data_dir())
            .env("PRINTFLOW_ENV", if cfg!(debug_assertions) { "development" } else { "production" })
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let job = Job::new_kill_on_close().map_err(|e| format!("Could not create the process job: {e}"))?;
        let mut child = job.spawn(&mut command).map_err(|e| format!("Could not start the backend: {e}"))?;

        // From here on, dropping `job` kills the backend, so every early
        // return below cleans up automatically.
        let mut stdin = child.stdin.take().ok_or("backend stdin unavailable")?;
        let stdout = child.stdout.take().ok_or("backend stdout unavailable")?;
        let stderr = child.stderr.take().ok_or("backend stderr unavailable")?;

        // The token goes over the private stdin pipe; it is never placed in an
        // argument, environment variable or file.
        stdin
            .write_all(format!("{token}\n").as_bytes())
            .and_then(|()| stdin.flush())
            .map_err(|e| format!("Could not send the API token to the backend: {e}"))?;

        let stderr_tail: StderrTail = Arc::new(Mutex::new(VecDeque::new()));
        spawn_stderr_reader(stderr, Arc::clone(&stderr_tail));
        let handshake_rx = self.spawn_stdout_reader(stdout, generation);

        {
            let mut inner = lock(&self.inner);
            if inner.generation != generation {
                return Ok(()); // superseded (restart or app exit); `job` drop kills it
            }
            inner.running = Some(Running { stdin: Some(stdin), child, token: token.clone(), stderr_tail, job });
        }

        let handshake = match handshake_rx.recv_timeout(HANDSHAKE_TIMEOUT) {
            Ok(line) => parse_handshake(&line)?,
            Err(RecvTimeoutError::Timeout) => {
                return Err(format!("The backend did not start within {} seconds.", HANDSHAKE_TIMEOUT.as_secs()).into());
            }
            Err(RecvTimeoutError::Disconnected) => return Err(StartError::ExitedEarly),
        };
        if handshake.version != env!("CARGO_PKG_VERSION") {
            desktop_log::warn(&format!(
                "Backend version {} differs from desktop version {}",
                handshake.version,
                env!("CARGO_PKG_VERSION")
            ));
        }

        wait_until_healthy(handshake.port, &token)?;

        let mut inner = lock(&self.inner);
        if inner.generation == generation && inner.status == BackendStatus::Starting {
            desktop_log::info(&format!("Backend ready on 127.0.0.1:{} (pid {})", handshake.port, handshake.pid));
            self.set_status(&mut inner, BackendStatus::Ready { port: handshake.port });
        }
        Ok(())
    }

    /// Read stdout: the first line is the handshake; end-of-file means the
    /// backend has exited.
    fn spawn_stdout_reader(self: &Arc<Self>, stdout: impl Read + Send + 'static, generation: u64) -> mpsc::Receiver<String> {
        let (tx, rx) = mpsc::channel();
        let manager = Arc::clone(self);
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut handshake_tx = Some(tx);
            let mut buffer = Vec::new();
            loop {
                buffer.clear();
                match reader.read_until(b'\n', &mut buffer) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {
                        let line = String::from_utf8_lossy(&buffer).trim_end().to_string();
                        match handshake_tx.take() {
                            Some(tx) => {
                                let _ = tx.send(line);
                            }
                            None => desktop_log::warn("Backend wrote unexpected output to stdout"),
                        }
                    }
                }
            }
            drop(handshake_tx); // EOF before handshake -> Disconnected
            manager.on_backend_exited(generation);
        });
        rx
    }

    /// Called when the backend's stdout closes, i.e. the process has exited.
    fn on_backend_exited(&self, generation: u64) {
        let running = {
            let mut inner = lock(&self.inner);
            // During startup, the startup thread reports the failure itself.
            if inner.generation != generation || !matches!(inner.status, BackendStatus::Ready { .. }) {
                return;
            }
            inner.running.take()
        };
        let Some(running) = running else { return };

        let code = describe_exit(finish(running));
        let reason = format!("The backend stopped unexpectedly ({code}).");
        desktop_log::error(&reason);

        let mut inner = lock(&self.inner);
        if inner.generation == generation {
            self.set_status(&mut inner, BackendStatus::Failed { reason });
        }
    }

    fn fail(&self, generation: u64, error: StartError) {
        let running = {
            let mut inner = lock(&self.inner);
            if inner.generation != generation {
                return; // superseded; whoever replaced it handled the old process
            }
            inner.running.take()
        };
        let mut exit_code = None;
        if let Some(running) = running {
            let tail = running.stderr_tail.clone();
            let exit = finish(running);
            exit_code = exit.and_then(|status| status.code());
            desktop_log::error(&format!("Backend process ended ({})", describe_exit(exit)));
            log_stderr_tail(&tail);
        }
        let reason = match error {
            StartError::Message(message) => message,
            StartError::ExitedEarly => startup_exit_message(exit_code),
        };
        desktop_log::error(&format!("Backend failed to start: {reason}"));

        let mut inner = lock(&self.inner);
        if inner.generation == generation {
            self.set_status(&mut inner, BackendStatus::Failed { reason });
        }
    }
}

/// Packaged builds use the backend included in Tauri's resource directory.
#[cfg(not(debug_assertions))]
fn backend_command(resource_dir: &Path) -> Result<Command, String> {
    let backend = resource_dir.join(BUNDLED_BACKEND_FILENAME);
    if !backend.is_file() {
        return Err(format!(
            "The bundled backend is missing at {}. Reinstall PrintFlow or contact support.",
            backend.display()
        ));
    }
    let mut command = Command::new(backend);
    command.current_dir(resource_dir);
    Ok(command)
}

#[cfg(debug_assertions)]
fn backend_command(_resource_dir: &Path) -> Result<Command, String> {
    let project_root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .ok_or("could not determine the project folder")?;
    let python = project_root.join(".venv").join("Scripts").join("python.exe");
    if !python.is_file() {
        return Err(format!(
            "Python virtual environment not found at {}. Create it with: py -3.14 -m venv .venv, then pip install --no-deps -r requirements.txt",
            python.display()
        ));
    }
    let mut command = Command::new(python);
    command.args(["-m", "backend.app"]).current_dir(project_root);
    Ok(command)
}

fn valid_restore_id(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(index, byte)| {
            if [8, 13, 18, 23].contains(&index) {
                byte == b'-'
            } else {
                byte.is_ascii_hexdigit()
            }
        })
}

fn valid_checksum(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn install_staged_database(data_dir: &Path, restore_id: &str) -> Result<(), String> {
    if !valid_restore_id(restore_id) {
        return Err("Invalid restore request.".into());
    }

    let staging_dir = data_dir.join("backups").join("restore-staging");
    let staged_database = staging_dir.join(format!("{restore_id}.db"));
    let requested_marker = staging_dir.join(format!("{restore_id}.json"));
    let applied_marker = staging_dir.join(format!("{restore_id}.applied.json"));
    if !staged_database.is_file() || !requested_marker.is_file() || applied_marker.exists() {
        return Err("The verified restore request is missing or has already been used.".into());
    }

    let marker_text = fs::read_to_string(&requested_marker)
        .map_err(|error| format!("Could not read the restore request: {error}"))?;
    let marker: serde_json::Value =
        serde_json::from_str(&marker_text).map_err(|error| format!("Invalid restore request: {error}"))?;
    if marker.get("restore_id").and_then(serde_json::Value::as_str) != Some(restore_id)
        || marker
            .get("backup_id")
            .and_then(serde_json::Value::as_str)
            .is_none_or(|value| !valid_checksum(value))
    {
        return Err("The restore request failed its identity check.".into());
    }

    let database_dir = data_dir.join("data");
    let database_path = database_dir.join("printflow.db");
    let quarantine_dir = data_dir.join("quarantine").join(format!("restore-{restore_id}"));
    fs::create_dir_all(&database_dir).map_err(|error| format!("Could not open the data folder: {error}"))?;
    fs::create_dir_all(&quarantine_dir)
        .map_err(|error| format!("Could not create the restore quarantine folder: {error}"))?;

    let mut moved_files = Vec::new();
    for suffix in ["", "-wal", "-shm", "-journal"] {
        let source = PathBuf::from(format!("{}{suffix}", database_path.display()));
        if source.exists() {
            let Some(file_name) = source.file_name() else {
                rollback_restore(&moved_files)?;
                return Err("Could not determine a database file name.".into());
            };
            let destination = quarantine_dir.join(file_name);
            if let Err(error) = fs::rename(&source, &destination) {
                rollback_restore(&moved_files)?;
                return Err(format!("Could not preserve the current database before restore: {error}"));
            }
            moved_files.push((source, destination));
        }
    }

    if let Err(error) = fs::rename(&staged_database, &database_path) {
        rollback_restore(&moved_files)?;
        return Err(format!("Could not install the verified backup: {error}"));
    }
    if let Err(error) = fs::rename(&requested_marker, &applied_marker) {
        let move_back_error = fs::rename(&database_path, &staged_database).err();
        rollback_restore(&moved_files)?;
        if let Some(move_back_error) = move_back_error {
            return Err(format!(
                "The verified backup was installed, but its request could not be marked: {error}; the backup remains active ({move_back_error})."
            ));
        }
        return Err(format!("Could not mark the restore request as applied: {error}"));
    }
    Ok(())
}

fn rollback_restore(files: &[(PathBuf, PathBuf)]) -> Result<(), String> {
    let mut failures = Vec::new();
    for (original, quarantined) in files.iter().rev() {
        if let Err(error) = fs::rename(quarantined, original) {
            desktop_log::error(&format!(
                "Could not roll back database restore file {} from {}: {error}",
                original.display(),
                quarantined.display()
            ));
            failures.push(format!("{}: {error}", original.display()));
        }
    }
    if failures.is_empty() {
        Ok(())
    } else {
        Err(format!("Restore rollback was incomplete; files are preserved in quarantine ({})", failures.join("; ")))
    }
}

fn recovery_helper_command(resource_dir: &Path, backup_id: &str) -> Result<Command, String> {
    helper_command(resource_dir, &["--stage-restore", backup_id])
}

/// The backend started as a short-lived helper (restore staging, shop copies).
#[cfg(debug_assertions)]
fn helper_command<S: AsRef<std::ffi::OsStr>>(_resource_dir: &Path, args: &[S]) -> Result<Command, String> {
    let project_root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .ok_or("could not determine the project folder")?;
    let python = project_root.join(".venv").join("Scripts").join("python.exe");
    if !python.is_file() {
        return Err(format!("Python virtual environment not found at {}", python.display()));
    }
    let mut command = Command::new(python);
    command.args(["-m", "backend.app"]).args(args).current_dir(project_root);
    Ok(command)
}

#[cfg(not(debug_assertions))]
fn helper_command<S: AsRef<std::ffi::OsStr>>(resource_dir: &Path, args: &[S]) -> Result<Command, String> {
    let backend = resource_dir.join(BUNDLED_BACKEND_FILENAME);
    if !backend.is_file() {
        return Err(format!("The bundled helper is missing at {}", backend.display()));
    }
    let mut command = Command::new(backend);
    command.args(args).current_dir(resource_dir);
    Ok(command)
}

fn parse_handshake(line: &str) -> Result<Handshake, String> {
    let json = line
        .strip_prefix(HANDSHAKE_PREFIX)
        .ok_or("The backend sent an unexpected startup message.")?;
    let handshake: Handshake =
        serde_json::from_str(json).map_err(|_| "The backend sent a malformed startup message.".to_string())?;
    if handshake.port < 1024 {
        return Err("The backend reported an invalid port.".into());
    }
    Ok(handshake)
}

fn wait_until_healthy(port: u16, token: &str) -> Result<(), String> {
    let deadline = Instant::now() + HEALTH_CHECK_TIMEOUT;
    loop {
        match health::check(port, token, Duration::from_secs(2)) {
            Ok(()) => return Ok(()),
            Err(error) if Instant::now() >= deadline => {
                return Err(format!("The backend started but failed its health check: {error}"));
            }
            Err(_) => thread::sleep(HEALTH_RETRY_INTERVAL),
        }
    }
}

fn spawn_stderr_reader(stderr: impl Read + Send + 'static, tail: StderrTail) {
    // The backend logs to stderr. This thread must keep reading it: if the
    // pipe filled up, the backend would block on its next log line.
    thread::spawn(move || {
        let mut reader = BufReader::new(stderr);
        let mut buffer = Vec::new();
        loop {
            buffer.clear();
            match reader.read_until(b'\n', &mut buffer) {
                Ok(0) | Err(_) => break,
                Ok(_) => {
                    let line = String::from_utf8_lossy(&buffer).trim_end().to_string();
                    if cfg!(debug_assertions) {
                        eprintln!("[backend] {line}");
                    }
                    let mut tail = tail.lock().unwrap_or_else(|e| e.into_inner());
                    if tail.len() == STDERR_TAIL_LINES {
                        tail.pop_front();
                    }
                    tail.push_back(line);
                }
            }
        }
    });
}

fn log_stderr_tail(tail: &StderrTail) {
    let tail = tail.lock().unwrap_or_else(|e| e.into_inner());
    if tail.is_empty() {
        return;
    }
    desktop_log::error("Last backend output:");
    for line in tail.iter() {
        desktop_log::error(&format!("  | {line}"));
    }
}

/// Wait up to `timeout` for the process to exit.
fn wait_with_timeout(child: &mut Child, timeout: Duration) -> Option<ExitStatus> {
    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Some(status),
            Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(50)),
            _ => return None,
        }
    }
}

/// Make sure the process tree is gone and return the exit status if known.
fn finish(mut running: Running) -> Option<ExitStatus> {
    drop(running.stdin.take());
    let status = wait_with_timeout(&mut running.child, Duration::from_secs(2));
    if let Err(e) = running.job.terminate() {
        desktop_log::warn(&format!("Could not terminate backend job: {e}"));
    }
    status.or_else(|| running.child.wait().ok())
}

/// Graceful stop: close stdin, wait, then force-kill whatever is left.
fn stop_process(mut running: Running) {
    desktop_log::info("Stopping backend");
    drop(running.stdin.take()); // backend sees EOF and shuts down cleanly
    match wait_with_timeout(&mut running.child, GRACEFUL_STOP_TIMEOUT) {
        Some(status) => desktop_log::info(&format!("Backend stopped ({})", describe_exit(Some(status)))),
        None => desktop_log::warn(&format!(
            "Backend did not stop within {} seconds; forcing it to close",
            GRACEFUL_STOP_TIMEOUT.as_secs()
        )),
    }
    // Kills anything still in the job, including a stuck child process.
    if let Err(e) = running.job.terminate() {
        desktop_log::warn(&format!("Could not terminate backend job: {e}"));
    }
    let _ = running.child.wait();
}

fn describe_exit(status: Option<ExitStatus>) -> String {
    match status.and_then(|s| s.code()) {
        Some(code) => format!("exit code {code}"),
        None => "exit code unknown".into(),
    }
}

// --- Tauri commands --------------------------------------------------------

/// Current backend status, plus port and token once it is ready.
#[tauri::command]
pub fn get_backend_info(manager: State<'_, Arc<BackendManager>>) -> BackendInfo {
    manager.info()
}

/// Stop the current backend (if any) and start a new one. Used by Retry.
#[tauri::command]
pub fn restart_backend(manager: State<'_, Arc<BackendManager>>) {
    manager.launch();
}

/// A shop copy found on the Desktop or a USB drive (M3), as the helper lists it.
#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ShopCopy {
    path: String,
    shop_name: String,
    created_at: String,
    bytes: u64,
}

#[tauri::command]
pub async fn list_shop_copies(manager: State<'_, Arc<BackendManager>>) -> Result<Vec<ShopCopy>, String> {
    let manager = Arc::clone(&manager);
    tauri::async_runtime::spawn_blocking(move || manager.list_shop_copies())
        .await
        .map_err(|error| error.to_string())?
}

/// After the backend made the checked copy: check again, remove the shop, open main.
#[tauri::command]
pub async fn remove_shop_after_move(copy_path: String, manager: State<'_, Arc<BackendManager>>) -> Result<(), String> {
    let manager = Arc::clone(&manager);
    tauri::async_runtime::spawn_blocking(move || manager.remove_shop_after_move(&copy_path))
        .await
        .map_err(|error| error.to_string())?
}

#[tauri::command]
pub async fn bring_in_shop(copy_path: String, manager: State<'_, Arc<BackendManager>>) -> Result<String, String> {
    let manager = Arc::clone(&manager);
    tauri::async_runtime::spawn_blocking(move || manager.bring_in_shop(&copy_path))
        .await
        .map_err(|error| error.to_string())?
}

/// The shops on this PC (M1), and which one is open.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ShopList {
    shops: Vec<shops::Shop>,
    current: String,
}

#[tauri::command]
pub fn list_shops(manager: State<'_, Arc<BackendManager>>) -> ShopList {
    ShopList { shops: shops::list(manager.root_dir()), current: manager.shop_id() }
}

/// Has PrintFlow just started (true once), or was the page reloaded (false)?
/// Choose your shop is shown only when PrintFlow starts.
#[tauri::command]
pub fn take_first_page_load(manager: State<'_, Arc<BackendManager>>) -> bool {
    manager.take_first_page_load()
}

/// Close the open shop and open another. The page should sign out first.
#[tauri::command]
pub fn open_shop(shop_id: String, manager: State<'_, Arc<BackendManager>>) -> Result<(), String> {
    manager.open_shop(&shop_id)
}

/// Make a new, empty shop and open it (its first run asks to create the shop).
#[tauri::command]
pub fn create_shop(manager: State<'_, Arc<BackendManager>>) -> Result<String, String> {
    manager.create_shop()
}

/// Remember the open shop's name for the Choose your shop screen.
#[tauri::command]
pub fn remember_shop_name(name: String, manager: State<'_, Arc<BackendManager>>) -> Result<(), String> {
    shops::remember_name(manager.root_dir(), &manager.shop_id(), &name)
}

/// Apply a restore request that the authenticated backend staged and verified.
#[tauri::command]
pub fn restore_from_backup(
    restore_id: String,
    manager: State<'_, Arc<BackendManager>>,
) -> Result<(), String> {
    manager.restore_from_staged_backup(&restore_id)
}

/// List local backup manifests while the database backend is unavailable.
#[tauri::command]
pub fn list_recovery_backups(
    manager: State<'_, Arc<BackendManager>>,
) -> Result<Vec<RecoveryBackup>, String> {
    manager.recovery_backups()
}

/// Restore a verified local backup from the backend-failure screen.
#[tauri::command]
pub fn recover_from_backup(
    backup_id: String,
    manager: State<'_, Arc<BackendManager>>,
) -> Result<(), String> {
    manager.recover_from_backup(&backup_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_valid_handshake() {
        let h = parse_handshake(r#"PRINTFLOW_READY {"port": 51234, "pid": 99, "version": "0.1.0"}"#).unwrap();
        assert_eq!((h.port, h.pid, h.version.as_str()), (51234, 99, "0.1.0"));
    }

    #[test]
    fn rejects_bad_handshakes() {
        for line in [
            "",
            "hello",
            "PRINTFLOW_READY not-json",
            r#"PRINTFLOW_READY {"port": 80, "pid": 1, "version": "0.1.0"}"#,
            r#"PRINTFLOW_READY {"port": 70000, "pid": 1, "version": "0.1.0"}"#,
            r#"READY {"port": 51234, "pid": 1, "version": "0.1.0"}"#,
        ] {
            assert!(parse_handshake(line).is_err(), "accepted: {line:?}");
        }
    }

    #[test]
    fn exit_codes_have_specific_messages() {
        assert!(startup_exit_message(Some(4)).contains("undone"));
        assert!(startup_exit_message(Some(5)).contains("not attempted"));
        assert!(startup_exit_message(Some(6)).contains("not modified"));
        assert!(startup_exit_message(Some(2)).contains("configuration"));
        assert_eq!(startup_exit_message(Some(9)), "The backend stopped during startup (exit code 9).");
        assert_eq!(startup_exit_message(None), "The backend stopped during startup.");
    }

    #[test]
    fn status_serialises_for_the_frontend() {
        let ready = serde_json::to_value(BackendStatus::Ready { port: 5000 }).unwrap();
        assert_eq!(ready, serde_json::json!({"state": "ready", "port": 5000}));
        let failed = serde_json::to_value(BackendStatus::Failed { reason: "x".into() }).unwrap();
        assert_eq!(failed, serde_json::json!({"state": "failed", "reason": "x"}));
    }

    #[test]
    fn tauri_config_maps_packaged_backend_to_resource_root() {
        let config_path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tauri.conf.json");
        let config: serde_json::Value = serde_json::from_slice(&fs::read(config_path).unwrap()).unwrap();
        let resource = config
            .get("bundle")
            .and_then(serde_json::Value::as_object)
            .and_then(|bundle| bundle.get("resources"))
            .and_then(serde_json::Value::as_object)
            .and_then(|resources| resources.get("../backend/dist/printflow-backend.exe"))
            .and_then(serde_json::Value::as_str);
        assert_eq!(resource, Some(BUNDLED_BACKEND_FILENAME));
    }

    #[test]
    fn recovery_identifiers_are_path_safe() {
        assert!(valid_restore_id("123e4567-e89b-12d3-a456-426614174000"));
        assert!(!valid_restore_id("..\\printflow.db"));
        assert!(valid_checksum(&"a".repeat(64)));
        assert!(!valid_checksum(&"A".repeat(64)));
    }

    #[test]
    fn restore_swap_quarantines_previous_database_and_consumes_request() {
        let unique = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!("printflow-restore-{}-{unique}", std::process::id()));
        let restore_id = "123e4567-e89b-12d3-a456-426614174000";
        let staging = root.join("backups").join("restore-staging");
        let database_dir = root.join("data");
        fs::create_dir_all(&staging).unwrap();
        fs::create_dir_all(&database_dir).unwrap();
        fs::write(database_dir.join("printflow.db"), b"previous").unwrap();
        fs::write(staging.join(format!("{restore_id}.db")), b"restored").unwrap();
        fs::write(
            staging.join(format!("{restore_id}.json")),
            serde_json::json!({"restore_id": restore_id, "backup_id": "a".repeat(64)}).to_string(),
        )
        .unwrap();

        install_staged_database(&root, restore_id).unwrap();

        assert_eq!(fs::read(database_dir.join("printflow.db")).unwrap(), b"restored");
        assert_eq!(
            fs::read(root.join("quarantine").join(format!("restore-{restore_id}")).join("printflow.db")).unwrap(),
            b"previous"
        );
        assert!(staging.join(format!("{restore_id}.applied.json")).is_file());
        assert!(!staging.join(format!("{restore_id}.json")).exists());
        fs::remove_dir_all(root).unwrap();
    }
}
