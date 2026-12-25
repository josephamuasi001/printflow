mod background;
mod backend;
mod desktop_log;
mod office_files;
mod print_monitor;
mod print_watch;
mod printing;
mod shops;
mod single_instance;
// G1 spike, used by the app's own printing since R3 (printing.rs) and by
// examples/print_spike.rs.
#[cfg(windows)]
pub mod native_print;

use std::sync::Arc;

use tauri::{Manager, RunEvent};

use backend::BackendManager;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        // Updates from the published releases, signed with the owner's key; the
        // owner chooses when to install (never automatic). See docs/release-0.6.0.md.
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(print_monitor::PrintMonitor::default())
        // V3: closing the window hides it; PrintFlow keeps watching prints.
        .on_window_event(background::on_window_event)
        .setup(|app| {
            // %LOCALAPPDATA%\com.printflow.app - never the installation folder.
            // Local, not Roaming: the database, documents and backups are
            // large, constantly changing files that must not be copied around
            // by Windows roaming profiles.
            let data_dir = app.path().app_local_data_dir()?;
            // Development builds only: the end-to-end test of several shops
            // (M4) points PrintFlow at a throwaway folder. An installed
            // (release) PrintFlow never reads this variable.
            #[cfg(debug_assertions)]
            let data_dir = std::env::var_os("PRINTFLOW_TEST_ROOT").map(std::path::PathBuf::from).unwrap_or(data_dir);
            // V3: one PrintFlow per data folder. A second start brings the
            // first one's window to the front and quits before it shows
            // anything or starts a backend.
            match single_instance::claim(&data_dir) {
                single_instance::Instance::Second => std::process::exit(0),
                single_instance::Instance::First(waker) => {
                    let handle = app.handle().clone();
                    waker.listen(move || background::show_main(&handle));
                }
            }
            let resource_dir = app.path().resource_dir()?;
            match desktop_log::init(&data_dir.join("logs")) {
                Ok(path) => desktop_log::info(&format!(
                    "PrintFlow {} starting; log file {}",
                    env!("CARGO_PKG_VERSION"),
                    path.display()
                )),
                Err(e) => eprintln!("PrintFlow: could not open desktop log: {e}"),
            }

            // M1: each shop has its own folder under data_dir (see shops.rs);
            // the desktop log above stays shared by all shops.
            let manager = Arc::new(BackendManager::new(app.handle().clone(), data_dir, resource_dir));
            app.manage(Arc::clone(&manager));
            manager.launch();

            // V3: the icon beside the clock, and start with Windows (an
            // installed PrintFlow only). Started by Windows at sign-in, the
            // window stays hidden until opened from the icon.
            if let Err(error) = background::install_tray(app.handle()) {
                desktop_log::warn(&format!("Could not show PrintFlow's icon beside the clock: {error}"));
            }
            #[cfg(not(debug_assertions))]
            background::start_with_windows();
            if !background::started_in_background() {
                background::show_main(app.handle());
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            backend::get_backend_info,
            backend::restart_backend,
            backend::restore_from_backup,
            backend::list_recovery_backups,
            backend::recover_from_backup,
            backend::list_shops,
            backend::take_first_page_load,
            backend::open_shop,
            backend::create_shop,
            backend::remember_shop_name,
            backend::list_shop_copies,
            backend::remove_shop_after_move,
            backend::bring_in_shop,
            print_monitor::start_print_monitor,
            print_monitor::finish_print_monitor,
            office_files::open_working_copy,
            printing::list_printers,
            printing::check_printer,
            printing::print_pdf,
            printing::print_pdf_with_dialog,
            print_watch::print_watch_setup
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|app_handle, event| {
        // Normal exit: stop the backend gracefully. (If PrintFlow crashes
        // instead, the Windows Job Object kills the backend.)
        if let RunEvent::Exit = event {
            if let Some(manager) = app_handle.try_state::<Arc<BackendManager>>() {
                manager.shutdown();
            }
            desktop_log::info("PrintFlow exited");
        }
    });
}
