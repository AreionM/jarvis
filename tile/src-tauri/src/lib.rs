//! Jarvis desktop tile: the Tauri shell (see `tile/PROTOCOL.md`).
//!
//! Pure, tested modules: `launch`, `ndjson`, `pending`, `link`, `geometry`,
//! `drag`, `policy`, `settings`. Tauri and Windows glue: `app`, `winplat`.

pub mod app;
pub mod drag;
pub mod geometry;
pub mod launch;
pub mod link;
pub mod ndjson;
pub mod pending;
pub mod policy;
pub mod preview;
pub mod settings;
pub mod winplat;

pub use app::run;
