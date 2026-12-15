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
mod token;

use std::collections::VecDeque;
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
use job::Job;

/// Event sent to the frontend whenever the status changes.
pub const STATUS_EVENT: &str = "backend-status";

const HANDSHAKE_PREFIX: &str = "PRINTFLOW_READY ";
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
}

pub struct BackendManager {
    app: AppHandle,
    data_dir: PathBuf,
    inner: Mutex<Inner>,
}

fn lock(mutex: &Mutex<Inner>) -> MutexGuard<'_, Inner> {
    // A panic in another thread must not stop us from shutting the backend down.
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

impl BackendManager {
    pub fn new(app: AppHandle, data_dir: PathBuf) -> Self {
        Self {
            app,
            data_dir,
            inner: Mutex::new(Inner { status: BackendStatus::Stopped, generation: 0, running: None }),
        }
    }

    fn log_dir(&self) -> PathBuf {
        self.data_dir.join("logs")
    }

    pub fn info(&self) -> BackendInfo {
        let inner = lock(&self.inner);
        let token = match inner.status {
            BackendStatus::Ready { .. } => inner.running.as_ref().map(|r| r.token.clone()),
            _ => None,
        };
        BackendInfo { status: inner.status.clone(), token, log_dir: self.log_dir() }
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

    fn start_process(self: &Arc<Self>, generation: u64) -> Result<(), StartError> {
        desktop_log::info("Starting backend");
        let token = token::generate().map_err(|e| format!("Could not generate the API token: {e}"))?;

        let mut command = backend_command()?;
        command
            .env("PRINTFLOW_DATA_DIR", &self.data_dir)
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

/// Command that runs the backend.
///
/// Development: the project's virtual environment runs `python -m backend.app`.
/// Packaged app: the PyInstaller sidecar next to PrintFlow.exe (Phase 11).
#[cfg(debug_assertions)]
fn backend_command() -> Result<Command, String> {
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

#[cfg(not(debug_assertions))]
fn backend_command() -> Result<Command, String> {
    let exe = std::env::current_exe().map_err(|e| format!("could not locate PrintFlow.exe: {e}"))?;
    let dir = exe.parent().ok_or("could not determine the installation folder")?;
    let backend = dir.join("printflow-backend.exe");
    if !backend.is_file() {
        return Err("The bundled backend (printflow-backend.exe) is missing. Packaging is added in Phase 11.".into());
    }
    let mut command = Command::new(backend);
    command.current_dir(dir);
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
}
