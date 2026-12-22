//! The Tauri app: windows, commands, link wiring, pause watcher, notices.
//!
//! Decisions live in the pure modules (`geometry`, `policy`, `drag`,
//! `settings`); this file only gathers facts from Tauri/Windows and applies
//! the results.

use crate::drag::{DragStep, DragTracker, MAX_DRAG, SAMPLE_EVERY, STILL_ENDS_DRAG};
use crate::geometry::{
    self, banner_rect, clamp_into, layout_size, monitor_for_rect, recover_if_offscreen, restore,
    snap, Edge, Layout, Monitor, Rect, SavedPos,
};
use crate::launch::{parse_dev_args, parse_launch_line, LinkTarget};
use crate::link::{Backoff, Link, LinkSink};
use crate::policy::{notice_monitor, should_pause, skip_notice, Fullscreen};
use crate::settings::{default_path, PauseWhen, TileSettings};
use crate::winplat;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};
use tokio::sync::watch;

const MAIN: &str = "main";
const CONSOLE: &str = "console";
const NOTICE: &str = "notice";
/// The briefing page (tile/PROTOCOL.md, "Briefing window"): a plain web page, no IPC.
const BRIEFING: &str = "briefing";
/// How often pause rules and off-screen recovery are checked.
const WATCH_EVERY: Duration = Duration::from_secs(2);
/// Notice window size (logical px); the page stacks notices inside it.
const NOTICE_SIZE: (f64, f64) = (360.0, 420.0);
/// A notice page that never calls `notice_ready` is closed after this.
const NOTICE_LOAD_LIMIT: Duration = Duration::from_secs(15);
/// After the notice page loads, queued notices are emitted this much later.
const NOTICE_FLUSH_DELAY: Duration = Duration::from_millis(300);
/// The tile exits when Jarvis closes its stdin (Jarvis quit or restarted).
const EXIT_ON_STDIN_EOF: bool = true;
/// Start the link anyway if the tile page hasn't loaded by then.
const LINK_START_LIMIT: Duration = Duration::from_secs(5);
/// Same size as Jarvis's ring (`tilebus.RING_SIZE`).
const BACKLOG: usize = 200;

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

#[derive(Default)]
struct NoticeState {
    /// Notices waiting for the page to load (`notice_ready` takes them).
    pending: Vec<Value>,
    ready: bool,
}

pub struct Shell {
    link: Arc<Link>,
    settings: Mutex<TileSettings>,
    settings_path: PathBuf,
    paused: AtomicBool,
    dragging: AtomicBool,
    drag: Mutex<Option<DragTracker>>,
    /// Set while the shell itself moves/resizes the tile, so those moves
    /// aren't saved as the user's position.
    applying: AtomicBool,
    /// The tile's window handle (0 until created), kept so a thread that must not wait on the UI
    /// thread can still dismiss an open right-click menu.
    main_hwnd: std::sync::atomic::AtomicIsize,
    /// Counts resize events, so only the last one of a burst saves.
    resize_gen: std::sync::atomic::AtomicU64,
    /// Bumped by every `set_rect`, so a late check of an older placement does nothing.
    rect_gen: std::sync::atomic::AtomicU64,
    notices: Mutex<NoticeState>,
    /// The link starts once the tile page has loaded, so the page gets the
    /// welcome and backlog instead of missing them.
    link_rx: Mutex<Option<watch::Receiver<Option<LinkTarget>>>>,
    /// Copy of the recent messages (as Jarvis's ring) for pages that open
    /// later, such as the console (`bus_backlog`).
    backlog: Mutex<std::collections::VecDeque<Value>>,
}

impl Shell {
    fn new(settings_path: PathBuf) -> Self {
        Self {
            link: Arc::new(Link::new()),
            main_hwnd: std::sync::atomic::AtomicIsize::new(0),
            resize_gen: std::sync::atomic::AtomicU64::new(0),
            rect_gen: std::sync::atomic::AtomicU64::new(0),
            settings: Mutex::new(TileSettings::load(&settings_path)),
            settings_path,
            paused: AtomicBool::new(false),
            dragging: AtomicBool::new(false),
            drag: Mutex::new(None),
            applying: AtomicBool::new(false),
            notices: Mutex::new(NoticeState::default()),
            link_rx: Mutex::new(None),
            backlog: Mutex::new(Default::default()),
        }
    }

    fn save(&self) {
        let s = lock(&self.settings).clone();
        if let Err(e) = s.save(&self.settings_path) {
            eprintln!("tile: couldn't save settings: {e}");
        }
    }
}

// -- facts ----------------------------------------------------------------------

fn monitors(win: &WebviewWindow) -> Vec<Monitor> {
    let primary = win.primary_monitor().ok().flatten();
    let primary_pos = primary.as_ref().map(|p| *p.position());
    let mut list: Vec<Monitor> = win
        .available_monitors()
        .unwrap_or_default()
        .into_iter()
        .map(|m| {
            let pos = *m.position();
            let size = *m.size();
            let wa = m.work_area();
            let bounds = Rect::new(pos.x, pos.y, size.width, size.height);
            let work = Rect::new(wa.position.x, wa.position.y, wa.size.width, wa.size.height);
            Monitor {
                name: m
                    .name()
                    .cloned()
                    .unwrap_or_else(|| format!("{},{}", pos.x, pos.y)),
                bounds,
                // Some platforms report no work area; use the whole screen then.
                work: if work.w == 0 || work.h == 0 {
                    bounds
                } else {
                    work
                },
                scale: m.scale_factor(),
                primary: primary_pos == Some(pos),
            }
        })
        .collect();
    // Windows does not list screens in a fixed order, and monitors are passed around by index (a drag
    // starts with one list and finishes with another): left to right, then top to bottom, always.
    list.sort_by_key(|m| (m.bounds.x, m.bounds.y));
    list
}

fn window_rect(win: &WebviewWindow) -> Option<Rect> {
    let p = win.outer_position().ok()?;
    let s = win.outer_size().ok()?;
    Some(Rect::new(p.x, p.y, s.width, s.height))
}

fn is_visible(win: &WebviewWindow) -> bool {
    win.is_visible().unwrap_or(false) && !win.is_minimized().unwrap_or(false)
}

fn tile_monitor(win: &WebviewWindow, ms: &[Monitor]) -> Option<usize> {
    window_rect(win).and_then(|r| monitor_for_rect(ms, &r))
}

fn main_window(app: &AppHandle) -> Option<WebviewWindow> {
    app.get_webview_window(MAIN)
}

// -- layout ---------------------------------------------------------------------

fn layout_payload(app: &AppHandle) -> Value {
    let shell = app.state::<Shell>();
    let s = lock(&shell.settings);
    json!({
        "layout": s.layout.as_str(),
        "screen": s.screen,
        "paused": shell.paused.load(Ordering::SeqCst),
    })
}

fn emit_layout(app: &AppHandle) {
    let _ = app.emit("layout", layout_payload(app));
}

fn set_rect(app: &AppHandle, win: &WebviewWindow, r: Rect) {
    let shell = app.state::<Shell>();
    shell.applying.store(true, Ordering::SeqCst);
    // Position first: a size worked out for the target monitor then lands on that monitor.
    let _ = win.set_position(PhysicalPosition::new(r.x, r.y));
    let _ = win.set_size(PhysicalSize::new(r.w, r.h));
    let n = shell.rect_gen.fetch_add(1, Ordering::SeqCst) + 1;
    // Moved events for our own change arrive asynchronously.
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(Duration::from_millis(300)).await;
        // A docked banner or strip has one exact spot. Windows can still move it after we placed it: a
        // scaling change on the way to another monitor applies its own suggested rectangle, and a move
        // loop that ends after we docked puts the window back where the cursor left it (seen as a
        // banner sitting partly above the top of the screen). Put it back once.
        let latest = app.state::<Shell>().rect_gen.load(Ordering::SeqCst) == n;
        let docked = lock(&app.state::<Shell>().settings).layout.is_banner();
        if latest
            && docked
            && !winplat::in_size_move()
            && !app.state::<Shell>().dragging.load(Ordering::SeqCst)
        {
            if let Some(win) = main_window(&app) {
                if window_rect(&win).is_some_and(|now| now != r) {
                    let _ = win.set_position(PhysicalPosition::new(r.x, r.y));
                    let _ = win.set_size(PhysicalSize::new(r.w, r.h));
                    tokio::time::sleep(Duration::from_millis(300)).await;
                }
            }
        }
        app.state::<Shell>().applying.store(false, Ordering::SeqCst);
    });
}

/// Remember where the tile is for its current layout (not for banners).
fn remember_position(app: &AppHandle, win: &WebviewWindow) {
    let ms = monitors(win);
    let Some(r) = window_rect(win) else { return };
    let shell = app.state::<Shell>();
    let mut s = lock(&shell.settings);
    if let Some(pos) = SavedPos::capture(&r, &ms) {
        s.screen = Some(pos.monitor.clone());
        let layout = s.layout;
        s.save_position(layout, pos);
    }
}

/// Resize/move the tile into `layout`, on monitor `on` (index into the
/// current monitors) or wherever it is now. `anchor` keeps a point (the
/// cursor after undocking) inside the new rect.
fn apply_layout(app: &AppHandle, layout: Layout, on: Option<usize>, anchor: Option<(i32, i32)>) {
    close_open_menu(app);
    let Some(win) = main_window(app) else { return };
    let ms = monitors(&win);
    if ms.is_empty() {
        return;
    }
    let shell = app.state::<Shell>();
    // A hidden window's spot isn't meaningful (e.g. at startup, before the
    // first placement), so only a visible one is kept or remembered.
    let current = if is_visible(&win) {
        window_rect(&win)
    } else {
        None
    };
    let old_layout = lock(&shell.settings).layout;
    if current.is_some() && !old_layout.is_banner() {
        remember_position(app, &win);
    }
    let saved_screen = lock(&shell.settings).screen.clone();
    let idx = on
        .or_else(|| current.and_then(|r| monitor_for_rect(&ms, &r)))
        .or_else(|| saved_screen.and_then(|n| geometry::find_by_name(&ms, &n)))
        .or_else(|| geometry::primary_index(&ms))
        .unwrap_or(0);
    let m = &ms[idx];
    let rect = if let Some(edge) = layout.banner_edge() {
        banner_rect(edge, m)
    } else {
        let (w, h) = {
            let s = lock(&shell.settings);
            match s.size(layout, &m.name) {
                Some(sz) => geometry::clamp_size(sz.w, sz.h, m),
                None => layout_size(layout, m),
            }
        };
        let saved = lock(&shell.settings).position(layout).cloned();
        match (anchor, saved) {
            (Some((ax, ay)), _) => {
                let header = (20.0 * m.scale) as i32;
                clamp_into(Rect::new(ax - w as i32 / 2, ay - header, w, h), &m.work)
            }
            (None, Some(saved)) if on.is_none() || saved.monitor == m.name => {
                restore(Some(&saved), w, h, &ms).unwrap_or_default()
            }
            // No saved spot: keep the top-left where it is, pulled onto the screen.
            _ => match current {
                Some(c) if on.is_none() => clamp_into(Rect::new(c.x, c.y, w, h), &m.work),
                _ => geometry::corner_rect(geometry::Corner::TopRight, w, h, m),
            },
        }
    };
    // A right-click menu left open would now be pointing at the old layout.
    winplat::set_banner_lock(layout.is_banner().then_some((rect.w, rect.h)));
    set_rect(app, &win, rect);
    {
        let mut s = lock(&shell.settings);
        if !layout.is_banner() {
            s.last_floating = layout;
        }
        s.layout = layout;
        s.screen = Some(m.name.clone());
    }
    shell.save();
    emit_layout(app);
}

// -- main window ----------------------------------------------------------------

fn create_main(app: &AppHandle) -> tauri::Result<WebviewWindow> {
    let shell = app.state::<Shell>();
    let (on_top, layout) = {
        let s = lock(&shell.settings);
        (s.always_on_top, s.layout)
    };
    // Start at the layout's size so nothing flashes at a default size.
    let (w, h) = layout.logical_size();
    let win = WebviewWindowBuilder::new(app, MAIN, WebviewUrl::App("index.html".into()))
        .title("Jarvis")
        .inner_size(w, h)
        .decorations(false)
        .transparent(true)
        .shadow(false)
        // Resizable from every edge; the limits, the magnetic sizes and the fixed banner are in winplat.
        .resizable(true)
        .maximizable(false)
        .minimizable(false)
        .skip_taskbar(true)
        .always_on_top(on_top)
        .visible(false)
        .focused(false)
        .on_page_load(|w, payload| {
            if payload.event() == tauri::webview::PageLoadEvent::Finished {
                let app = w.app_handle().clone();
                tauri::async_runtime::spawn(async move {
                    // Let the page register its listeners first.
                    tokio::time::sleep(NOTICE_FLUSH_DELAY).await;
                    if !start_link(&app) {
                        // A reload: have Jarvis send welcome and backlog again.
                        app.state::<Shell>().link.reconnect();
                    }
                });
            }
        })
        .build()?;
    #[cfg(windows)]
    if let Ok(h) = win.hwnd() {
        shell.main_hwnd.store(h.0 as isize, Ordering::SeqCst);
        winplat::make_toolwindow(h);
        winplat::remove_native_resize_borders(h);
        winplat::install_sizing(h);
    }
    let app2 = app.clone();
    win.on_window_event(move |e| match e {
        WindowEvent::CloseRequested { api, .. } => {
            // Closing only hides; Jarvis or the tray brings it back.
            api.prevent_close();
            hide_main(&app2);
        }
        WindowEvent::Resized(size) => on_resized(&app2, *size),
        WindowEvent::Moved(_) => {
            let shell = app2.state::<Shell>();
            if !shell.applying.load(Ordering::SeqCst)
                && !shell.dragging.load(Ordering::SeqCst)
                && !lock(&shell.settings).layout.is_banner()
            {
                if let Some(w) = main_window(&app2) {
                    remember_position(&app2, &w);
                }
            }
        }
        _ => {}
    });
    Ok(win)
}

/// The user is resizing the tile (or Windows changed its size): the form follows the size, and the
/// final size is remembered per form and monitor once it stops changing.
fn on_resized(app: &AppHandle, size: PhysicalSize<u32>) {
    let shell = app.state::<Shell>();
    if shell.applying.load(Ordering::SeqCst) || size.width == 0 || size.height == 0 {
        return;
    }
    let Some(win) = main_window(app) else { return };
    let current = lock(&shell.settings).layout;
    if current.is_banner() {
        return;
    }
    let scale = win.scale_factor().unwrap_or(1.0);
    let form = geometry::form_for(
        size.width as f64 / scale,
        size.height as f64 / scale,
        current,
    );
    if form != current {
        {
            let mut s = lock(&shell.settings);
            s.layout = form;
            s.last_floating = form;
        }
        emit_layout(app);
    }
    // Save once it has been still for a moment (resizing fires many events).
    let n = shell.resize_gen.fetch_add(1, Ordering::SeqCst) + 1;
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        // Wait for a quiet moment AND for Windows' resize loop to end: a pause with the button still
        // held must not make us move the window, because the loop restores its own rectangle on release.
        let mut waited = 0;
        loop {
            tokio::time::sleep(Duration::from_millis(350)).await;
            if app.state::<Shell>().resize_gen.load(Ordering::SeqCst) != n {
                return;
            }
            if !winplat::in_size_move() || waited > 120 {
                break;
            }
            waited += 1;
        }
        let _ = tauri::async_runtime::spawn_blocking(move || finish_resize(&app)).await;
    });
}

/// Remember the size the form ended up with, and where the tile is.
fn finish_resize(app: &AppHandle) {
    let Some(win) = main_window(app) else { return };
    let shell = app.state::<Shell>();
    if shell.applying.load(Ordering::SeqCst) || shell.dragging.load(Ordering::SeqCst) {
        return;
    }
    let layout = lock(&shell.settings).layout;
    if layout.is_banner() {
        return;
    }
    let ms = monitors(&win);
    let Some(r) = window_rect(&win) else { return };
    let Some(i) = monitor_for_rect(&ms, &r) else {
        return;
    };
    let m = &ms[i];
    {
        let mut s = lock(&shell.settings);
        s.save_size(
            layout,
            &m.name,
            geometry::SavedSize {
                w: (r.w as f64 / m.scale).round(),
                h: (r.h as f64 / m.scale).round(),
            },
        );
    }
    // Never leave part of the tile off the screen after a resize (Windows lets a window grow past the edge).
    let fixed = clamp_into(r, &m.work);
    if fixed != r {
        set_rect(app, &win, fixed);
    }
    remember_position(app, &win);
    shell.save();
    emit_layout(app);
}

fn show_main(app: &AppHandle) {
    let Some(win) = main_window(app) else { return };
    // Off-screen recovery before showing.
    let ms = monitors(&win);
    if let Some(r) = window_rect(&win) {
        let corner = {
            let shell = app.state::<Shell>();
            let s = lock(&shell.settings);
            s.position(s.layout).map(|p| p.corner).unwrap_or_default()
        };
        if let Some(fixed) = recover_if_offscreen(&r, corner, &ms) {
            set_rect(app, &win, fixed);
        }
    }
    #[cfg(windows)]
    {
        // Don't steal focus: activating a window kicks exclusive
        // full-screen games out of full screen.
        match win.hwnd() {
            Ok(h) => winplat::show_noactivate(h),
            Err(_) => {
                let _ = win.show();
            }
        }
    }
    #[cfg(not(windows))]
    {
        let _ = win.show();
    }
    check_pause(app);
}

/// Dismiss a right-click menu that is open on the tile. The native menu runs its own message loop and
/// the UI thread does not answer anything else while it is open, so this must come first, before any
/// call that waits on that thread; it only posts a message. A layout change or hiding the tile must
/// not leave the menu behind.
fn close_open_menu(app: &AppHandle) {
    #[cfg(windows)]
    {
        let h = app.state::<Shell>().main_hwnd.load(Ordering::SeqCst);
        if h != 0 {
            winplat::cancel_menu(h);
        }
    }
    #[cfg(not(windows))]
    let _ = app;
}

fn hide_main(app: &AppHandle) {
    close_open_menu(app);
    if let Some(win) = main_window(app) {
        if !lock(&app.state::<Shell>().settings).layout.is_banner() {
            remember_position(app, &win);
        }
        #[cfg(windows)]
        match win.hwnd() {
            Ok(h) => winplat::hide(h),
            Err(_) => {
                let _ = win.hide();
            }
        }
        #[cfg(not(windows))]
        {
            let _ = win.hide();
        }
    }
    app.state::<Shell>().save();
    check_pause(app);
}

fn toggle_main(app: &AppHandle) {
    match main_window(app) {
        Some(w) if is_visible(&w) => hide_main(app),
        Some(_) => show_main(app),
        None => {}
    }
}

/// Handle a `tile` event from Jarvis (Ctrl+Alt+T and, later, voice).
fn on_tile_event(app: &AppHandle, msg: &Value) {
    match msg.get("action").and_then(Value::as_str) {
        Some("toggle") => toggle_main(app),
        Some("show") => show_main(app),
        Some("hide") => hide_main(app),
        Some("layout") => {
            if let Some(l) = msg
                .get("layout")
                .and_then(Value::as_str)
                .and_then(Layout::parse)
            {
                apply_layout(app, l, None, None);
                show_main(app);
            }
        }
        Some("open_page") => open_page(app, msg),
        _ => {}
    }
}

/// The origin the briefing window may show (set by the newest `open_page`).
static BRIEFING_ORIGIN: Mutex<String> = Mutex::new(String::new());

/// Put a framed window's outer edges on `r`: `set_size` sizes the page area, so take off the frame.
fn place_framed(w: &WebviewWindow, r: Rect) {
    let _ = w.set_position(PhysicalPosition::new(r.x, r.y));
    let _ = w.set_size(PhysicalSize::new(r.w, r.h));
    if let (Ok(outer), Ok(inner)) = (w.outer_size(), w.inner_size()) {
        let fw = outer.width.saturating_sub(inner.width);
        let fh = outer.height.saturating_sub(inner.height);
        if fw > 0 || fh > 0 {
            let _ = w.set_size(PhysicalSize::new(
                r.w.saturating_sub(fw).max(1),
                r.h.saturating_sub(fh).max(1),
            ));
        }
    }
}

/// Only Jarvis's own page server: `http://127.0.0.1:<port>/...`, nothing else.
fn local_page_url(raw: &str) -> Option<tauri::Url> {
    if !raw.starts_with("http://127.0.0.1:") {
        return None;
    }
    let url = tauri::Url::parse(raw).ok()?;
    (url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port().is_some()
        && url.username().is_empty()
        && url.password().is_none())
    .then_some(url)
}

/// Show the briefing page in its own window (or reuse it): see tile/PROTOCOL.md, "Briefing window".
fn open_page(app: &AppHandle, msg: &Value) {
    let raw = msg.get("url").and_then(Value::as_str).unwrap_or("");
    let Some(url) = local_page_url(raw) else {
        // Jarvis gets no answer to open_page, so say why here.
        eprintln!("tile: open_page refused: not a http://127.0.0.1:<port>/ address");
        return;
    };
    let title = msg
        .get("title")
        .and_then(Value::as_str)
        .unwrap_or("Jarvis briefing")
        .chars()
        .take(80)
        .collect::<String>();
    let screen = msg
        .get("screen")
        .and_then(Value::as_str)
        .unwrap_or("second");
    let Some(main) = main_window(app) else {
        eprintln!("tile: open_page: no main window yet");
        return;
    };
    // Keep clear of the tile when it's showing (a docked banner would cover the page's top).
    let tile = is_visible(&main).then(|| window_rect(&main)).flatten();
    let rect = geometry::briefing_rect(&monitors(&main), screen).map(|r| geometry::avoid(r, tile));
    // The page may only move within the server it came from (its own tabs, ?query, #hash). Jarvis
    // may restart on another port, so the allowed origin follows the newest page.
    *lock(&BRIEFING_ORIGIN) = format!("http://127.0.0.1:{}/", url.port().unwrap_or(0));
    if let Some(w) = app.get_webview_window(BRIEFING) {
        let _ = w.navigate(url);
        let _ = w.set_title(&title);
        if let Some(r) = rect {
            place_framed(&w, r);
        }
        let _ = w.unminimize();
        let _ = w.show();
        focus_page(&w);
        return;
    }
    let built = WebviewWindowBuilder::new(app, BRIEFING, WebviewUrl::External(url))
        .title(&title)
        .decorations(true)
        .resizable(true)
        .visible(false)
        // Every navigation and redirect: Jarvis's page server only, on the newest page's port.
        .on_navigation(|u| {
            local_page_url(u.as_str()).is_some()
                && u.as_str().starts_with(lock(&BRIEFING_ORIGIN).as_str())
        })
        .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny)
        .build();
    let w = match built {
        Ok(w) => w,
        Err(e) => {
            eprintln!("tile: couldn't open the briefing window: {e}");
            return;
        }
    };
    if let Some(r) = rect {
        place_framed(&w, r);
    }
    // The page closes itself on Esc with window.close(); WebView2 only asks, so close the window then.
    #[cfg(windows)]
    {
        if let Ok(h) = w.hwnd() {
            let hwnd = h.0 as isize;
            let _ = w.with_webview(move |wv| winplat::close_on_window_close(&wv, hwnd));
        }
    }
    let _ = w.show();
    focus_page(&w);
}

/// Focus the window and the page inside it, so Esc works without a click first. The page may
/// still be loading, so do it again a moment later.
fn focus_page(w: &WebviewWindow) {
    let _ = w.set_focus();
    let _ = w.with_webview(|wv| winplat::focus_webview(&wv));
    let w = w.clone();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(800));
        let _ = w.with_webview(|wv| winplat::focus_webview(&wv));
    });
}

// -- pause ----------------------------------------------------------------------

fn check_pause(app: &AppHandle) {
    let Some(win) = main_window(app) else { return };
    let shell = app.state::<Shell>();
    let (when, scope) = {
        let s = lock(&shell.settings);
        (s.pause_when, s.fullscreen_scope)
    };
    let visible = is_visible(&win);
    let ms = monitors(&win);
    let tile_mon = tile_monitor(&win, &ms).map(|i| ms[i].name.clone());
    let fs = if when == PauseWhen::HiddenOrFullscreen && visible {
        winplat::fullscreen(&ms)
    } else {
        Fullscreen::default()
    };
    let paused = should_pause(when, scope, visible, tile_mon.as_deref(), &fs);
    if shell.paused.swap(paused, Ordering::SeqCst) != paused {
        shell.link.set_paused(paused);
        let _ = win.with_webview(move |w| winplat::set_memory_low(&w, paused));
        emit_layout(app);
    }
    // A monitor unplugged under the tile: bring it back.
    if visible && !shell.dragging.load(Ordering::SeqCst) {
        if let Some(r) = window_rect(&win) {
            let layout = lock(&shell.settings).layout;
            if layout.is_banner() {
                if tile_monitor(&win, &ms).is_none() || !geometry::is_reachable(&ms, &r) {
                    apply_layout(app, layout, geometry::primary_index(&ms), None);
                }
            } else if let Some(fixed) = recover_if_offscreen(&r, geometry::Corner::TopRight, &ms) {
                set_rect(app, &win, fixed);
            }
        }
    }
}

// -- notices --------------------------------------------------------------------

fn on_notice(app: &AppHandle, msg: &Value) {
    let Some(win) = main_window(app) else { return };
    let ms = monitors(&win);
    let shell = app.state::<Shell>();
    let (alerts_on, notice_screen, layout) = {
        let s = lock(&shell.settings);
        (s.alerts_on, s.notice_screen.clone(), s.layout)
    };
    let tile_mon = tile_monitor(&win, &ms);
    let target = notice_monitor(alerts_on, notice_screen.as_deref(), tile_mon, &ms);
    if skip_notice(layout, is_visible(&win), tile_mon, target) {
        return;
    }
    if let Some(nw) = app.get_webview_window(NOTICE) {
        let ready = {
            let mut n = lock(&shell.notices);
            if !n.ready {
                n.pending.push(msg.clone());
            }
            n.ready
        };
        if ready {
            let _ = nw.emit("notice", msg.clone());
        }
        return;
    }
    {
        let mut n = lock(&shell.notices);
        n.pending = vec![msg.clone()];
        n.ready = false;
    }
    let Some(m) = target.and_then(|i| ms.get(i)) else {
        return;
    };
    // A strip docked on the right edge of this screen: the notice moves left of it if they would overlap.
    let avoid = (layout == Layout::SideRight && target.is_some() && target == tile_mon)
        .then(|| banner_rect(Edge::Right, m));
    let r = geometry::notice_rect(m, NOTICE_SIZE, avoid);
    let built = WebviewWindowBuilder::new(app, NOTICE, WebviewUrl::App("notice.html".into()))
        .title("Jarvis notice")
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .resizable(false)
        .skip_taskbar(true)
        .always_on_top(true)
        .visible(false)
        .focused(false)
        .focusable(false)
        .on_page_load(|w, payload| {
            if payload.event() == tauri::webview::PageLoadEvent::Finished {
                let app = w.app_handle().clone();
                tauri::async_runtime::spawn(async move {
                    // Give the page a moment to register its `notice` listener.
                    tokio::time::sleep(NOTICE_FLUSH_DELAY).await;
                    flush_notices(&app);
                });
            }
        })
        .build();
    let Ok(nw) = built else { return };
    let _ = nw.set_size(PhysicalSize::new(r.w, r.h));
    let _ = nw.set_position(PhysicalPosition::new(r.x, r.y));
    #[cfg(windows)]
    {
        if let Ok(h) = nw.hwnd() {
            winplat::make_noactivate(h);
            winplat::show_noactivate(h);
        }
    }
    #[cfg(not(windows))]
    {
        let _ = nw.show();
    }
    // A page that never loads must not leave a window behind.
    let app2 = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(NOTICE_LOAD_LIMIT).await;
        if !lock(&app2.state::<Shell>().notices).ready {
            close_notice(&app2);
        }
    });
}

/// Hand queued notices to a loaded page (once; `notice_ready` may have
/// taken them already).
fn flush_notices(app: &AppHandle) {
    let queued = {
        let shell = app.state::<Shell>();
        let mut n = lock(&shell.notices);
        n.ready = true;
        std::mem::take(&mut n.pending)
    };
    if let Some(nw) = app.get_webview_window(NOTICE) {
        for msg in queued {
            let _ = nw.emit("notice", msg);
        }
    }
}

/// The page measured its stack: fit the window to it, keeping the top-right
/// corner where it is.
fn resize_notice(app: &AppHandle, width: f64, height: f64) {
    let Some(nw) = app.get_webview_window(NOTICE) else {
        return;
    };
    let (Ok(pos), Ok(size)) = (nw.outer_position(), nw.outer_size()) else {
        return;
    };
    let scale = nw.scale_factor().unwrap_or(1.0);
    let work_h = nw
        .current_monitor()
        .ok()
        .flatten()
        .map(|m| m.work_area().size.height)
        .unwrap_or(u32::MAX);
    let w = ((width.clamp(80.0, 800.0)) * scale).round() as u32;
    let h = (((height.clamp(20.0, 2000.0)) * scale).round() as u32).min(work_h);
    let right = pos.x + size.width as i32;
    let _ = nw.set_size(PhysicalSize::new(w, h));
    let _ = nw.set_position(PhysicalPosition::new(right - w as i32, pos.y));
}

fn close_notice(app: &AppHandle) {
    *lock(&app.state::<Shell>().notices) = NoticeState::default();
    if let Some(nw) = app.get_webview_window(NOTICE) {
        let _ = nw.destroy();
    }
}

// -- link sink ------------------------------------------------------------------

/// Start the link client once. Returns false if it was already running.
fn start_link(app: &AppHandle) -> bool {
    let shell = app.state::<Shell>();
    let Some(rx) = lock(&shell.link_rx).take() else {
        return false;
    };
    let sink: Arc<dyn LinkSink> = Arc::new(AppSink::new(app.clone()));
    tauri::async_runtime::spawn(shell.link.clone().run(rx, sink, Backoff::standard()));
    true
}

struct AppSink {
    app: AppHandle,
    /// Events for the page go through a queue and their own thread: `emit` waits for the UI thread,
    /// which is stuck while a native menu or a window drag is open, and the link must keep reading
    /// (and answering pings) meanwhile.
    out: std::sync::mpsc::Sender<(&'static str, Value)>,
    /// `tile` and `notice` events run one after another, in the order they arrived, on one thread
    /// (hide, show and layout must not overtake each other).
    window_events: std::sync::mpsc::Sender<(bool, Value)>,
}

impl AppSink {
    fn new(app: AppHandle) -> Self {
        let (out, rx) = std::sync::mpsc::channel::<(&'static str, Value)>();
        let emitter = app.clone();
        let _ = std::thread::Builder::new()
            .name("tile-emit".into())
            .spawn(move || {
                for (event, payload) in rx {
                    let _ = emitter.emit(event, payload);
                }
            });
        let (window_events, wrx) = std::sync::mpsc::channel::<(bool, Value)>();
        let worker = app.clone();
        let _ = std::thread::Builder::new()
            .name("tile-events".into())
            .spawn(move || {
                for (is_tile, msg) in wrx {
                    if is_tile {
                        on_tile_event(&worker, &msg);
                    } else {
                        on_notice(&worker, &msg);
                    }
                }
            });
        Self {
            app,
            out,
            window_events,
        }
    }
}

impl LinkSink for AppSink {
    fn message(&self, msg: &Value) {
        // Things that act on the window go first, so a stuck page can never delay them.
        if msg.get("type").and_then(Value::as_str) == Some("event") {
            match msg.get("kind").and_then(Value::as_str) {
                Some("tile") => {
                    let _ = self.window_events.send((true, msg.clone()));
                }
                Some("notice") => {
                    let _ = self.window_events.send((false, msg.clone()));
                }
                _ => {}
            }
        }
        let _ = self.out.send(("bus", msg.clone()));
        {
            let shell = self.app.state::<Shell>();
            let mut ring = lock(&shell.backlog);
            match msg.get("type").and_then(Value::as_str) {
                // Jarvis replays its backlog after welcome: start afresh.
                Some("welcome") => ring.clear(),
                Some("event") if msg.get("kind").and_then(Value::as_str) != Some("level") => {
                    if ring.len() == BACKLOG {
                        ring.pop_front();
                    }
                    ring.push_back(msg.clone());
                }
                _ => {}
            }
        }
    }

    fn link(&self, up: bool) {
        let _ = self.out.send(("link", json!({"up": up})));
    }
}

/// Read the launch line(s) from stdin on a plain thread, so startup never
/// waits for it. Later lines re-point the link; end of input after a
/// launch line means Jarvis is gone, and the tile exits.
fn read_stdin(app: AppHandle, tx: watch::Sender<Option<LinkTarget>>) {
    std::thread::Builder::new()
        .name("tile-stdin".into())
        .spawn(move || {
            use std::io::BufRead;
            let stdin = std::io::stdin();
            let mut got_one = false;
            let mut line = String::new();
            loop {
                line.clear();
                match stdin.lock().read_line(&mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {
                        if let Some(t) = parse_launch_line(&line) {
                            got_one = true;
                            let _ = tx.send(Some(t));
                        }
                    }
                }
            }
            if got_one && EXIT_ON_STDIN_EOF {
                app.state::<Shell>().save();
                app.exit(0);
            }
        })
        .ok();
}

// -- drag -----------------------------------------------------------------------

fn edge_str(e: Option<Edge>) -> Value {
    match e {
        Some(Edge::Top) => json!("top"),
        Some(Edge::Bottom) => json!("bottom"),
        Some(Edge::Left) => json!("left"),
        Some(Edge::Right) => json!("right"),
        None => Value::Null,
    }
}

async fn drag_session(app: AppHandle) {
    let Some(win) = main_window(&app) else { return };
    let shell = app.state::<Shell>();
    let ms = monitors(&win);
    *lock(&shell.drag) = Some(DragTracker::new(ms.clone()));
    let started = Instant::now();
    let mut last_cursor: Option<(i32, i32)> = None;
    let mut still_since = Instant::now();
    let mut showing = false;
    // The outline shown near an edge. Made now (on its own thread) so the first preview is instant.
    let preview = crate::preview::Preview::start();
    loop {
        tokio::time::sleep(SAMPLE_EVERY).await;
        let (cursor, down) = match winplat::cursor_and_button() {
            Some(c) => c,
            None => match win.cursor_position() {
                Ok(p) => ((p.x as i32, p.y as i32), None),
                Err(_) => break,
            },
        };
        let step = lock(&shell.drag).as_mut().map(|d| d.sample(cursor));
        if let Some(DragStep::Preview(p)) = step {
            showing = p.is_some();
            if let Some(pv) = &preview {
                match &p {
                    Some(d) => {
                        if let Some(m) = ms.get(d.monitor) {
                            pv.show(banner_rect(d.edge, m));
                        }
                    }
                    None => pv.hide(),
                }
            }
            let screen = p
                .as_ref()
                .and_then(|d| ms.get(d.monitor))
                .map(|m| m.name.clone());
            let _ = app.emit(
                "dock_preview",
                json!({"edge": edge_str(p.map(|d| d.edge)), "screen": screen}),
            );
        }
        let released = match down {
            Some(d) => !d,
            None => {
                if last_cursor != Some(cursor) {
                    still_since = Instant::now();
                }
                still_since.elapsed() >= STILL_ENDS_DRAG
            }
        };
        last_cursor = Some(cursor);
        if released || started.elapsed() > MAX_DRAG {
            break;
        }
    }
    if showing {
        let _ = app.emit("dock_preview", json!({"edge": null, "screen": null}));
    }
    drop(preview);
    let tracker = lock(&shell.drag).take();
    let ms = monitors(&win);
    let tile_mon = tile_monitor(&win, &ms);
    let dock = tracker.and_then(|t| t.release(tile_mon));
    // Let Windows' own move loop finish first: if it ends after we dock, it puts the window back
    // where the cursor left it.
    if dock.is_some() {
        let mut waited = 0;
        while winplat::in_size_move() && waited < 20 {
            tokio::time::sleep(Duration::from_millis(50)).await;
            waited += 1;
        }
    }
    shell.dragging.store(false, Ordering::SeqCst);
    let layout = lock(&shell.settings).layout;
    match dock {
        Some(d) => apply_layout(&app, d.edge.banner(), Some(d.monitor), None),
        None if layout.is_banner() => {
            // Pulled a banner away from the edge: back to the last floating layout.
            let back = lock(&shell.settings).last_floating;
            apply_layout(&app, back, tile_mon, last_cursor);
        }
        None => {
            if let (Some(r), Some(i)) = (window_rect(&win), tile_mon) {
                let snapped = snap(r, &ms[i]);
                if snapped != r {
                    set_rect(&app, &win, snapped);
                }
            }
            remember_position(&app, &win);
            shell.save();
            emit_layout(&app);
        }
    }
}

// -- commands -------------------------------------------------------------------

#[tauri::command]
async fn bus_request(
    shell: tauri::State<'_, Shell>,
    name: String,
    args: Option<Value>,
) -> Result<Value, String> {
    let link = shell.link.clone();
    link.request(&name, args.unwrap_or_else(|| json!({}))).await
}

#[tauri::command]
fn shell_state(app: AppHandle, shell: tauri::State<'_, Shell>) -> Value {
    let mut v = layout_payload(&app);
    v["link_up"] = json!(shell.link.is_up());
    v
}

#[tauri::command]
async fn set_layout(app: AppHandle, layout: String) -> Result<(), String> {
    let l = Layout::parse(&layout).ok_or_else(|| format!("Unknown layout: {layout}"))?;
    // Off the async workers: it waits on the UI thread.
    let _ = tauri::async_runtime::spawn_blocking(move || apply_layout(&app, l, None, None)).await;
    Ok(())
}

#[tauri::command]
fn dock_preview(shell: tauri::State<'_, Shell>, edge: Option<String>) -> Result<(), String> {
    let e = match edge.as_deref() {
        None => None,
        Some("top") => Some(Edge::Top),
        Some("bottom") => Some(Edge::Bottom),
        Some("left") => Some(Edge::Left),
        Some("right") => Some(Edge::Right),
        Some(other) => return Err(format!("Unknown edge: {other}")),
    };
    if let Some(d) = lock(&shell.drag).as_mut() {
        d.force(e);
    }
    Ok(())
}

/// Press an edge or corner grip: Windows takes over the resize (see `winplat::begin_resize`).
#[tauri::command]
fn start_resize(app: AppHandle, edge: String) -> Result<(), String> {
    // HTLEFT 10, HTRIGHT 11, HTTOP 12, HTTOPLEFT 13, HTTOPRIGHT 14, HTBOTTOM 15, HTBOTTOMLEFT 16, HTBOTTOMRIGHT 17.
    let ht: u32 = match edge.as_str() {
        "West" => 10,
        "East" => 11,
        "North" => 12,
        "NorthWest" => 13,
        "NorthEast" => 14,
        "South" => 15,
        "SouthWest" => 16,
        "SouthEast" => 17,
        other => return Err(format!("Unknown edge: {other}")),
    };
    if lock(&app.state::<Shell>().settings).layout.is_banner() {
        return Ok(());
    }
    #[cfg(windows)]
    {
        let h = app.state::<Shell>().main_hwnd.load(Ordering::SeqCst);
        if h != 0 {
            winplat::begin_resize(h, ht);
        }
    }
    #[cfg(not(windows))]
    let _ = ht;
    Ok(())
}

#[tauri::command]
async fn start_drag(app: AppHandle) -> Result<(), String> {
    let shell = app.state::<Shell>();
    if shell.dragging.swap(true, Ordering::SeqCst) {
        return Ok(());
    }
    let Some(win) = main_window(&app) else {
        shell.dragging.store(false, Ordering::SeqCst);
        return Err("No tile window".into());
    };
    if let Err(e) = win.start_dragging() {
        shell.dragging.store(false, Ordering::SeqCst);
        return Err(e.to_string());
    }
    tauri::async_runtime::spawn(drag_session(app.clone()));
    Ok(())
}

#[tauri::command]
async fn open_console(app: AppHandle) -> Result<(), String> {
    if let Some(c) = app.get_webview_window(CONSOLE) {
        let _ = c.unminimize();
        let _ = c.show();
        let _ = c.set_focus();
        return Ok(());
    }
    // Created on demand and destroyed on close (not hidden): no cost unused.
    WebviewWindowBuilder::new(&app, CONSOLE, WebviewUrl::App("console.html".into()))
        .title("Jarvis console")
        .inner_size(760.0, 560.0)
        .min_inner_size(420.0, 300.0)
        .center()
        .build()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

#[tauri::command]
async fn hide_tile(app: AppHandle) {
    hide_main(&app);
}

#[tauri::command]
fn quit_tile(app: AppHandle) {
    app.state::<Shell>().save();
    app.exit(0);
}

#[tauri::command]
fn tile_settings(shell: tauri::State<'_, Shell>) -> Value {
    lock(&shell.settings).public()
}

#[tauri::command]
async fn set_tile_setting(app: AppHandle, key: String, value: Value) -> Result<Value, String> {
    let shell = app.state::<Shell>();
    let before = lock(&shell.settings).clone();
    lock(&shell.settings).set(&key, value)?;
    let after = lock(&shell.settings).clone();
    shell.save();
    if after.layout != before.layout {
        // apply_layout re-reads settings; put the old layout back first so
        // the old position is remembered under the right name.
        lock(&shell.settings).layout = before.layout;
        apply_layout(&app, after.layout, None, None);
    }
    if after.screen != before.screen && after.layout.is_banner() {
        if let (Some(w), Some(name)) = (main_window(&app), after.screen.as_deref()) {
            let idx = geometry::find_by_name(&monitors(&w), name);
            if idx.is_some() {
                apply_layout(&app, after.layout, idx, None);
            }
        }
    }
    if after.always_on_top != before.always_on_top {
        if let Some(w) = main_window(&app) {
            // See winplat::show_noactivate for why this isn't Tauri's call.
            #[cfg(windows)]
            if let Ok(h) = w.hwnd() {
                winplat::set_topmost(h, after.always_on_top);
            }
            #[cfg(not(windows))]
            {
                let _ = w.set_always_on_top(after.always_on_top);
            }
        }
    }
    if after.pause_when != before.pause_when || after.fullscreen_scope != before.fullscreen_scope {
        check_pause(&app);
    }
    let public = lock(&shell.settings).public();
    let _ = app.emit("tile_settings", public.clone());
    Ok(public)
}

#[tauri::command]
fn notice_ready(shell: tauri::State<'_, Shell>) -> Vec<Value> {
    let mut n = lock(&shell.notices);
    n.ready = true;
    std::mem::take(&mut n.pending)
}

#[tauri::command]
async fn notice_idle(app: AppHandle) {
    close_notice(&app);
}

/// Same as `notice_idle` (the name the UI uses).
#[tauri::command]
async fn notice_empty(app: AppHandle) {
    close_notice(&app);
}

#[tauri::command]
async fn notice_size(app: AppHandle, width: f64, height: f64) {
    resize_notice(&app, width, height);
}

/// The monitors, for the settings screen pickers: `name` is what the
/// `screen` and `notice_screen` settings store.
#[tauri::command]
fn screens(app: AppHandle) -> Vec<Value> {
    let Some(win) = main_window(&app) else {
        return Vec::new();
    };
    let ms = monitors(&win);
    let tile = tile_monitor(&win, &ms);
    ms.iter()
        .enumerate()
        .map(|(i, m)| {
            json!({
                "name": m.name,
                "label": format!("Screen {} ({}x{})", i + 1, m.bounds.w, m.bounds.h),
                "primary": m.primary,
                "has_tile": tile == Some(i),
                "width": m.bounds.w,
                "height": m.bounds.h,
                "scale": m.scale,
            })
        })
        .collect()
}

/// Recent events (up to 200, no `level`), oldest first, for pages opened
/// after the link came up (the console).
#[tauri::command]
fn bus_backlog(shell: tauri::State<'_, Shell>) -> Vec<Value> {
    lock(&shell.backlog).iter().cloned().collect()
}

/// Same as `shell_state` (the name the UI uses).
#[tauri::command]
fn current_layout(app: AppHandle, shell: tauri::State<'_, Shell>) -> Value {
    shell_state(app, shell)
}

// -- entry ----------------------------------------------------------------------

pub fn run() {
    let (tx, rx) = watch::channel::<Option<LinkTarget>>(None);
    if cfg!(debug_assertions) {
        if let Some(t) = parse_dev_args(std::env::args().skip(1)) {
            let _ = tx.send(Some(t));
        }
    }
    let builder = tauri::Builder::default()
        .manage(Shell::new(default_path()))
        .invoke_handler(tauri::generate_handler![
            bus_request,
            shell_state,
            set_layout,
            dock_preview,
            start_drag,
            start_resize,
            open_console,
            hide_tile,
            quit_tile,
            tile_settings,
            set_tile_setting,
            notice_ready,
            notice_idle,
            notice_empty,
            notice_size,
            current_layout,
            bus_backlog,
            screens,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            create_main(&handle)?;
            let layout = lock(&handle.state::<Shell>().settings).layout;
            apply_layout(&handle, layout, None, None);
            show_main(&handle);

            if tx.borrow().is_none() {
                read_stdin(handle.clone(), tx.clone());
            }
            *lock(&handle.state::<Shell>().link_rx) = Some(rx.clone());
            // Keep the sender alive for the app's lifetime.
            std::mem::forget(tx.clone());
            let h1 = handle.clone();
            tauri::async_runtime::spawn(async move {
                tokio::time::sleep(LINK_START_LIMIT).await;
                start_link(&h1);
            });

            let h2 = handle.clone();
            tauri::async_runtime::spawn(async move {
                let mut tick = tokio::time::interval(WATCH_EVERY);
                tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
                loop {
                    tick.tick().await;
                    // On the blocking pool: it waits for the UI thread, and a worker stuck there while
                    // a menu is open would hold up the link's reader (see `AppSink`).
                    let h3 = h2.clone();
                    let _ = tauri::async_runtime::spawn_blocking(move || check_pause(&h3)).await;
                }
            });
            Ok(())
        });
    let app = builder
        .build(tauri::generate_context!())
        .expect("failed to start the Jarvis tile");
    app.run(|handle, event| {
        if let tauri::RunEvent::Exit = event {
            handle.state::<Shell>().save();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::local_page_url;

    #[test]
    fn page_urls_are_jarvis_only() {
        assert!(local_page_url("http://127.0.0.1:49152/tok/").is_some());
        assert!(local_page_url("http://127.0.0.1:49152/tok/?tab=news#top").is_some());
        for bad in [
            "http://127.0.0.1:1@evil.example/",
            "http://user:pw@127.0.0.1:49152/",
            "http://127.0.0.1/",
            "https://127.0.0.1:49152/",
            "http://127.0.0.10:49152/",
            "http://localhost:49152/",
            "file:///C:/x.html",
            "javascript:alert(1)",
            "",
        ] {
            assert!(local_page_url(bad).is_none(), "{bad}");
        }
    }
}
