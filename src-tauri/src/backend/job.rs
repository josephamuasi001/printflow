//! Windows Job Object that ties the backend's lifetime to PrintFlow's.
//!
//! A Job Object is a group of processes that Windows manages together. With
//! `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, Windows kills every process in the
//! job when the last handle to the job is closed. Only PrintFlow holds that
//! handle, and Windows closes all of a process's handles when it exits for
//! *any* reason (normal exit, crash, Task Manager "End task"). So the backend
//! can never outlive PrintFlow.
//!
//! Processes started by a process inside the job join the job automatically.
//! This matters because both the venv `python.exe` (development) and a
//! PyInstaller one-file exe (packaged app) are launchers that start the real
//! server as a *child* process.
//!
//! To avoid a race where the backend starts its child before we have put it in
//! the job, the backend is created suspended, assigned to the job, and only
//! then resumed.

use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};
use std::os::windows::process::CommandExt;
use std::process::{Child, Command};

use windows_sys::Win32::Foundation::{HANDLE, INVALID_HANDLE_VALUE};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Thread32First, Thread32Next, TH32CS_SNAPTHREAD, THREADENTRY32,
};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
    SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::Threading::{
    OpenThread, ResumeThread, CREATE_NO_WINDOW, CREATE_SUSPENDED, THREAD_SUSPEND_RESUME,
};

/// Exit code given to processes killed through the job.
const KILLED_EXIT_CODE: u32 = 1;

/// Wrap a raw Win32 handle so it is closed automatically when dropped.
fn owned(handle: HANDLE) -> io::Result<OwnedHandle> {
    if handle.is_null() || handle == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the handle is valid (checked above) and we are its only owner.
    Ok(unsafe { OwnedHandle::from_raw_handle(handle as RawHandle) })
}

fn raw(handle: &OwnedHandle) -> HANDLE {
    handle.as_raw_handle() as HANDLE
}

/// A kill-on-close Job Object. Dropping it kills every process in the job.
pub struct Job {
    handle: OwnedHandle,
}

impl Job {
    pub fn new_kill_on_close() -> io::Result<Self> {
        // SAFETY: null attributes and name create an unnamed, non-inheritable
        // job, so no other process can open or inherit it.
        let job = Job { handle: owned(unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) })? };

        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        // SAFETY: `info` is a correctly sized, initialised struct of the type
        // that JobObjectExtendedLimitInformation expects.
        let ok = unsafe {
            SetInformationJobObject(
                raw(&job.handle),
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const core::ffi::c_void,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }

    /// Start `command` inside this job. The process (and anything it starts)
    /// is in the job before it runs a single instruction.
    ///
    /// Overrides any creation flags already set on `command`.
    pub fn spawn(&self, command: &mut Command) -> io::Result<Child> {
        // CREATE_NO_WINDOW: the backend is a console program; without this a
        // black console window would appear in the packaged app.
        command.creation_flags(CREATE_SUSPENDED | CREATE_NO_WINDOW);
        let mut child = command.spawn()?;

        let placed = self.assign(&child).and_then(|()| resume_all_threads(child.id()));
        if let Err(error) = placed {
            // Never leave a suspended or un-jobbed process behind.
            let _ = child.kill();
            let _ = child.wait();
            return Err(error);
        }
        Ok(child)
    }

    fn assign(&self, child: &Child) -> io::Result<()> {
        // SAFETY: both handles are valid for the duration of the call.
        let ok = unsafe { AssignProcessToJobObject(raw(&self.handle), child.as_raw_handle() as HANDLE) };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Kill every process in the job immediately.
    pub fn terminate(&self) -> io::Result<()> {
        // SAFETY: the job handle is valid.
        if unsafe { TerminateJobObject(raw(&self.handle), KILLED_EXIT_CODE) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

/// Resume the threads of a process created with CREATE_SUSPENDED.
///
/// The standard library does not give us the main thread handle, so we find
/// the process's threads with a ToolHelp snapshot. A freshly created suspended
/// process has exactly one thread.
fn resume_all_threads(process_id: u32) -> io::Result<()> {
    // SAFETY: plain Win32 call; the returned handle is checked by `owned`.
    let snapshot = owned(unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0) })?;

    let mut entry = THREADENTRY32 { dwSize: std::mem::size_of::<THREADENTRY32>() as u32, ..Default::default() };
    let mut resumed = 0;

    // SAFETY: `entry` is initialised with the correct dwSize, as required.
    let mut has_entry = unsafe { Thread32First(raw(&snapshot), &mut entry) } != 0;
    while has_entry {
        if entry.th32OwnerProcessID == process_id {
            // SAFETY: plain Win32 call; the returned handle is checked.
            let thread = owned(unsafe { OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID) })?;
            // SAFETY: valid thread handle opened with THREAD_SUSPEND_RESUME.
            if unsafe { ResumeThread(raw(&thread)) } == u32::MAX {
                return Err(io::Error::last_os_error());
            }
            resumed += 1;
        }
        // SAFETY: same snapshot and entry as above.
        has_entry = unsafe { Thread32Next(raw(&snapshot), &mut entry) } != 0;
    }

    if resumed == 0 {
        return Err(io::Error::other(format!("no threads found for backend process {process_id}")));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};
    use windows_sys::Win32::Foundation::WAIT_OBJECT_0;
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
    };
    use windows_sys::Win32::System::Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE};

    fn child_pids_of(parent: u32) -> Vec<u32> {
        let snapshot = owned(unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) }).unwrap();
        let mut entry = PROCESSENTRY32W { dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32, ..Default::default() };
        let mut pids = Vec::new();
        let mut has_entry = unsafe { Process32FirstW(raw(&snapshot), &mut entry) } != 0;
        while has_entry {
            if entry.th32ParentProcessID == parent {
                pids.push(entry.th32ProcessID);
            }
            has_entry = unsafe { Process32NextW(raw(&snapshot), &mut entry) } != 0;
        }
        pids
    }

    /// Start `cmd`, which starts `ping` as a grandchild: the same
    /// launcher-plus-child shape as the venv python.exe.
    fn spawn_tree(job: &Job) -> (Child, OwnedHandle) {
        let mut command = Command::new("cmd");
        command.args(["/c", "ping -n 60 127.0.0.1 >nul"]);
        let child = job.spawn(&mut command).expect("spawn in job");

        // The grandchild only exists if the suspended launcher was resumed.
        let deadline = Instant::now() + Duration::from_secs(10);
        let grandchild = loop {
            if let Some(pid) = child_pids_of(child.id()).into_iter().next() {
                break pid;
            }
            assert!(Instant::now() < deadline, "grandchild never started: launcher was not resumed?");
            std::thread::sleep(Duration::from_millis(50));
        };
        let handle = owned(unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, grandchild) }).expect("open grandchild");
        (child, handle)
    }

    fn exits_within(process: &OwnedHandle, timeout: Duration) -> bool {
        unsafe { WaitForSingleObject(raw(process), timeout.as_millis() as u32) == WAIT_OBJECT_0 }
    }

    #[test]
    fn dropping_the_job_kills_the_whole_tree() {
        let job = Job::new_kill_on_close().unwrap();
        let (mut child, grandchild) = spawn_tree(&job);
        assert!(!exits_within(&grandchild, Duration::from_millis(200)), "grandchild should be running");

        drop(job); // same as PrintFlow crashing: the handle closes

        assert!(exits_within(&grandchild, Duration::from_secs(5)), "grandchild survived job close");
        assert!(child.wait().is_ok());
    }

    #[test]
    fn terminate_kills_the_whole_tree() {
        let job = Job::new_kill_on_close().unwrap();
        let (mut child, grandchild) = spawn_tree(&job);

        job.terminate().unwrap();

        assert!(exits_within(&grandchild, Duration::from_secs(5)), "grandchild survived terminate");
        assert_eq!(child.wait().unwrap().code(), Some(KILLED_EXIT_CODE as i32));
    }

    #[test]
    fn failed_spawn_reports_an_error() {
        let job = Job::new_kill_on_close().unwrap();
        let mut command = Command::new("C:\\definitely\\not\\a\\real\\program.exe");
        assert!(job.spawn(&mut command).is_err());
    }
}
