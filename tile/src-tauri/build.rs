// Every command the pages may call is listed here, so each window's
// capability file can grant only what that page needs.
const COMMANDS: &[&str] = &[
    "bus_request",
    "shell_state",
    "set_layout",
    "dock_preview",
    "start_drag",
    "start_resize",
    "open_console",
    "hide_tile",
    "quit_tile",
    "tile_settings",
    "set_tile_setting",
    "notice_ready",
    "notice_idle",
    "notice_empty",
    "notice_size",
    "current_layout",
    "bus_backlog",
    "screens",
];

fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("failed to run tauri-build");
}
