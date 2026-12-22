//! Windows-only facts and window tweaks. Every function has a no-op
//! fallback elsewhere so the crate builds and tests on Linux.

use crate::geometry::Monitor;
use crate::policy::Fullscreen;

#[cfg(windows)]
mod imp {
    use super::*;
    use windows::Win32::Foundation::{HWND, POINT, RECT};
    use windows::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITORINFOEXW, MONITOR_DEFAULTTONEAREST,
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_LBUTTON, VK_RBUTTON};
    use windows::Win32::UI::Shell::{
        SHQueryUserNotificationState, QUNS_BUSY, QUNS_PRESENTATION_MODE,
        QUNS_RUNNING_D3D_FULL_SCREEN,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClassNameW, GetCursorPos, GetForegroundWindow, GetShellWindow, GetSystemMetrics,
        GetWindowLongPtrW, GetWindowRect, GetWindowThreadProcessId, IsIconic, PostMessageW,
        SetWindowLongPtrW, SetWindowPos, ShowWindow, GWL_EXSTYLE, HWND_NOTOPMOST, HWND_TOPMOST,
        SM_SWAPBUTTON, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SW_HIDE, SW_SHOWNOACTIVATE,
        WM_CANCELMODE, WS_EX_APPWINDOW, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT,
    };

    /// Shell windows that cover a monitor without being "full screen".
    const SHELL_CLASSES: [&str; 4] = [
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
    ];

    fn monitor_name(hwnd: HWND) -> Option<(String, RECT)> {
        unsafe {
            let hmon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
            let mut info = MONITORINFOEXW::default();
            info.monitorInfo.cbSize = std::mem::size_of::<MONITORINFOEXW>() as u32;
            if !GetMonitorInfoW(hmon, &mut info as *mut MONITORINFOEXW as *mut MONITORINFO)
                .as_bool()
            {
                return None;
            }
            let len = info
                .szDevice
                .iter()
                .position(|&c| c == 0)
                .unwrap_or(info.szDevice.len());
            Some((
                String::from_utf16_lossy(&info.szDevice[..len]),
                info.monitorInfo.rcMonitor,
            ))
        }
    }

    fn class_name(hwnd: HWND) -> String {
        let mut buf = [0u16; 128];
        let n = unsafe { GetClassNameW(hwnd, &mut buf) };
        String::from_utf16_lossy(&buf[..n.max(0) as usize])
    }

    /// Is something full screen, and on which monitor?
    pub fn fullscreen(_monitors: &[Monitor]) -> Fullscreen {
        unsafe {
            let quns = SHQueryUserNotificationState().ok();
            let exclusive = matches!(
                quns,
                Some(QUNS_RUNNING_D3D_FULL_SCREEN) | Some(QUNS_BUSY) | Some(QUNS_PRESENTATION_MODE)
            );
            let fg = GetForegroundWindow();
            if fg.0.is_null() || fg == GetShellWindow() || IsIconic(fg).as_bool() {
                return Fullscreen {
                    active: exclusive,
                    monitor: None,
                };
            }
            // Our own windows (tile, console, notice) never count.
            let mut pid = 0u32;
            GetWindowThreadProcessId(fg, Some(&mut pid));
            if pid == std::process::id() {
                return Fullscreen {
                    active: exclusive,
                    monitor: None,
                };
            }
            let cls = class_name(fg);
            if SHELL_CLASSES.contains(&cls.as_str()) {
                return Fullscreen {
                    active: exclusive,
                    monitor: None,
                };
            }
            let Some((name, mon)) = monitor_name(fg) else {
                return Fullscreen {
                    active: exclusive,
                    monitor: None,
                };
            };
            let mut r = RECT::default();
            let covers = GetWindowRect(fg, &mut r).is_ok()
                && r.left <= mon.left
                && r.top <= mon.top
                && r.right >= mon.right
                && r.bottom >= mon.bottom;
            Fullscreen {
                active: exclusive || covers,
                // With exclusive full screen the foreground window is the game.
                monitor: (exclusive || covers).then_some(name),
            }
        }
    }

    /// Cursor position (physical px) and whether the primary button is down.
    pub fn cursor_and_button() -> Option<((i32, i32), Option<bool>)> {
        unsafe {
            let mut p = POINT::default();
            GetCursorPos(&mut p).ok()?;
            // GetAsyncKeyState reads physical buttons; follow a swapped mouse.
            let vk = if GetSystemMetrics(SM_SWAPBUTTON) != 0 {
                VK_RBUTTON
            } else {
                VK_LBUTTON
            };
            let down = (GetAsyncKeyState(vk.0 as i32) as u16 & 0x8000) != 0;
            Some(((p.x, p.y), Some(down)))
        }
    }

    // -- resizing: limits and snapping -------------------------------------------------

    use crate::geometry::{self, Rect};
    use std::sync::Mutex;
    use windows::Win32::UI::HiDpi::GetDpiForWindow;
    use windows::Win32::UI::Input::KeyboardAndMouse::{GetKeyState, VK_MENU};
    use windows::Win32::UI::Shell::{DefSubclassProc, SetWindowSubclass};
    use windows::Win32::UI::WindowsAndMessaging::{
        MINMAXINFO, WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE, WM_GETMINMAXINFO, WM_NCHITTEST, WM_SIZING,
    };

    /// True while Windows is in its own move/size loop for the tile (between a press on an edge and the
    /// release). Nothing may reposition the window then: the loop would put its own rectangle back.
    static IN_SIZE_MOVE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

    pub fn in_size_move() -> bool {
        IN_SIZE_MOVE.load(std::sync::atomic::Ordering::SeqCst)
    }

    /// Set by `begin_resize` (the first size query arrives before WM_ENTERSIZEMOVE) and cleared when the
    /// loop ends: the limits below apply only while this is true.
    static USER_SIZING: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

    /// Set when the tile is a docked banner: its size is then fixed (physical px).
    static BANNER_LOCK: Mutex<Option<(u32, u32)>> = Mutex::new(None);

    pub fn set_banner_lock(size: Option<(u32, u32)>) {
        *BANNER_LOCK.lock().unwrap_or_else(|e| e.into_inner()) = size;
    }

    fn monitor_of(hwnd: HWND) -> Option<Monitor> {
        unsafe {
            let hmon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
            let mut info = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            if !GetMonitorInfoW(hmon, &mut info).as_bool() {
                return None;
            }
            let r = |r: RECT| {
                Rect::new(
                    r.left,
                    r.top,
                    (r.right - r.left) as u32,
                    (r.bottom - r.top) as u32,
                )
            };
            Some(Monitor {
                name: String::new(),
                bounds: r(info.rcMonitor),
                work: r(info.rcWork),
                scale: GetDpiForWindow(hwnd).max(96) as f64 / 96.0,
                primary: false,
            })
        }
    }

    unsafe extern "system" fn sizing_proc(
        hwnd: HWND,
        msg: u32,
        wp: windows::Win32::Foundation::WPARAM,
        lp: windows::Win32::Foundation::LPARAM,
        _id: usize,
        _data: usize,
    ) -> windows::Win32::Foundation::LRESULT {
        use windows::Win32::Foundation::LRESULT;
        let lock = *BANNER_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        match msg {
            // The page's own grips do the resizing. tao would also treat a thin strip along the edge as a
            // resize border, with the north-east and south-west corners wrong, and that strip takes mouse
            // presses before the page sees them. Nothing is a border here: it is all client area.
            WM_NCHITTEST => LRESULT(1),
            WM_ENTERSIZEMOVE => {
                IN_SIZE_MOVE.store(true, std::sync::atomic::Ordering::SeqCst);
                DefSubclassProc(hwnd, msg, wp, lp)
            }
            WM_EXITSIZEMOVE => {
                IN_SIZE_MOVE.store(false, std::sync::atomic::Ordering::SeqCst);
                USER_SIZING.store(false, std::sync::atomic::Ordering::SeqCst);
                DefSubclassProc(hwnd, msg, wp, lp)
            }
            WM_GETMINMAXINFO => {
                let r = DefSubclassProc(hwnd, msg, wp, lp);
                if let (Some(m), true) = (monitor_of(hwnd), lp.0 != 0) {
                    let mmi = &mut *(lp.0 as *mut MINMAXINFO);
                    // Limits apply to the user's own resizing only. The shell's own set_rect may move the
                    // tile to another monitor (other size, other scaling) and does its own clamping; a limit
                    // worked out for the monitor the window is on *now* would squash it.
                    let ((min_w, min_h), (max_w, max_h)) = match lock {
                        Some((w, h)) => ((w, h), (w, h)),
                        None if USER_SIZING.load(std::sync::atomic::Ordering::SeqCst) => {
                            geometry::size_limits(&m)
                        }
                        None => ((1, 1), (16384, 16384)),
                    };
                    mmi.ptMinTrackSize.x = min_w as i32;
                    mmi.ptMinTrackSize.y = min_h as i32;
                    mmi.ptMaxTrackSize.x = max_w as i32;
                    mmi.ptMaxTrackSize.y = max_h as i32;
                }
                r
            }
            // Magnetic sizes: while an edge is dragged, a size near a preset sticks to it
            // (hold Alt to resize freely).
            WM_SIZING if lock.is_none() && lp.0 != 0 && GetKeyState(VK_MENU.0 as i32) >= 0 => {
                let rect = &mut *(lp.0 as *mut RECT);
                let scale = GetDpiForWindow(hwnd).max(96) as f64 / 96.0;
                let (w, h) = (
                    (rect.right - rect.left) as f64 / scale,
                    (rect.bottom - rect.top) as f64 / scale,
                );
                let (mut sw, mut sh) = geometry::snap_size(w, h);
                // Windows will not size below its own minimum (about 39 px tall); a drag that has
                // reached it means "as small as possible", not "snap to the pill's 44".
                let sys_min = windows::Win32::UI::WindowsAndMessaging::GetSystemMetrics(
                    windows::Win32::UI::WindowsAndMessaging::SM_CYMINTRACK,
                ) as f64
                    / scale;
                if h <= sys_min + 0.5 {
                    sh = geometry::MIN_LOGICAL.1;
                }
                let sys_min_w = windows::Win32::UI::WindowsAndMessaging::GetSystemMetrics(
                    windows::Win32::UI::WindowsAndMessaging::SM_CXMINTRACK,
                ) as f64
                    / scale;
                if w <= sys_min_w + 0.5 {
                    sw = geometry::MIN_LOGICAL.0.max(sw.min(w));
                }
                let (pw, ph) = ((sw * scale).round() as i32, (sh * scale).round() as i32);
                // wParam says which edge or corner moves; the opposite one stays put.
                let edge = wp.0 as u32;
                let left = matches!(edge, 1 | 4 | 7);
                let right = matches!(edge, 2 | 5 | 8);
                let top = matches!(edge, 3..=5);
                let bottom = matches!(edge, 6..=8);
                if left {
                    rect.left = rect.right - pw;
                } else if right {
                    rect.right = rect.left + pw;
                }
                if top {
                    rect.top = rect.bottom - ph;
                } else if bottom {
                    rect.bottom = rect.top + ph;
                }
                LRESULT(1)
            }
            _ => DefSubclassProc(hwnd, msg, wp, lp),
        }
    }

    /// Minimum and maximum size, and magnetic snapping, for the tile's own resizing.
    pub fn install_sizing(hwnd: HWND) {
        unsafe {
            let _ = SetWindowSubclass(hwnd, Some(sizing_proc), 0x4A56, 0);
        }
    }

    /// Make a window a non-activating tool window (no taskbar button, never
    /// takes focus). Call before the first show.
    pub fn make_noactivate(hwnd: HWND) {
        unsafe {
            let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let add = (WS_EX_NOACTIVATE.0 | WS_EX_TOOLWINDOW.0) as isize;
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | add);
        }
    }

    /// Start Windows' own resize of the tile from an edge or corner (`HTLEFT`...`HTBOTTOMRIGHT`, 10..=17),
    /// as if the border had been pressed. tao's `drag_resize_window` passes a pointer where Windows
    /// expects the cursor position, which breaks the north-east and south-west corners, so it is done
    /// here. Call on the UI thread (`ReleaseCapture` only works there).
    pub fn begin_resize(hwnd: isize, hit_test: u32) {
        use windows::Win32::UI::Input::KeyboardAndMouse::ReleaseCapture;
        use windows::Win32::UI::WindowsAndMessaging::WM_SYSCOMMAND;
        unsafe {
            // A quick click may be over before we get here; Windows would then wait for a release that
            // already happened and the tile would follow the mouse with no button down.
            if !matches!(cursor_and_button(), Some((_, Some(true)))) {
                return;
            }
            USER_SIZING.store(true, std::sync::atomic::Ordering::SeqCst);
            let mut p = POINT::default();
            let _ = GetCursorPos(&mut p);
            let lp = ((p.y as i16 as u16 as isize) << 16) | (p.x as i16 as u16 as isize);
            let _ = ReleaseCapture();
            // WMSZ_LEFT..WMSZ_BOTTOMRIGHT are 1..=8, in the same order as HTLEFT..HTBOTTOMRIGHT.
            let wmsz = (hit_test - 9) as usize;
            let _ = PostMessageW(
                Some(HWND(hwnd as *mut core::ffi::c_void)),
                WM_SYSCOMMAND,
                windows::Win32::Foundation::WPARAM(0xF000 + wmsz),
                windows::Win32::Foundation::LPARAM(lp),
            );
        }
    }

    /// Tauri puts a child window over the tile whose edge strips act as resize borders. Its corners are
    /// wrong (north-east and south-west resize one axis only) and it takes mouse presses before the
    /// page's own grips, so it is removed; the grips do all the resizing. UI thread only.
    pub fn remove_native_resize_borders(hwnd: HWND) {
        use windows::core::w;
        use windows::Win32::UI::Input::KeyboardAndMouse::EnableWindow;
        use windows::Win32::UI::WindowsAndMessaging::FindWindowExW;
        unsafe {
            let mut after = None;
            while let Ok(child) = FindWindowExW(
                Some(hwnd),
                after,
                w!("TAURI_DRAG_RESIZE_BORDERS"),
                windows::core::PCWSTR::null(),
            ) {
                // Not destroyed: Tauri keeps the handle and keeps positioning it. Hidden, disabled and
                // see-through to the mouse, it can never be hit.
                let _ = ShowWindow(child, SW_HIDE);
                let _ = EnableWindow(child, false);
                let ex = GetWindowLongPtrW(child, GWL_EXSTYLE);
                SetWindowLongPtrW(child, GWL_EXSTYLE, ex | WS_EX_TRANSPARENT.0 as isize);
                after = Some(child);
            }
        }
    }

    /// A tool window: no taskbar button and not in Alt+Tab (tao's skip-taskbar alone leaves it in
    /// Alt+Tab, because it sets WS_EX_APPWINDOW). Focus behaviour is left alone.
    pub fn make_toolwindow(hwnd: HWND) {
        unsafe {
            let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let ex = (ex | WS_EX_TOOLWINDOW.0 as isize) & !(WS_EX_APPWINDOW.0 as isize);
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex);
        }
    }

    /// Show without activating (the game keeps focus).
    ///
    /// The shell shows and hides its windows with plain `ShowWindow` and
    /// never through Tauri, because Tauri/tao's show always activates. tao
    /// then believes the window is hidden; that is harmless as long as no
    /// window *flag* changes afterwards (a flag change makes tao re-apply
    /// visibility), which is why always-on-top is also set here.
    pub fn show_noactivate(hwnd: HWND) {
        unsafe {
            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        }
    }

    /// Close a right-click menu open on this window (raw handle, so any thread can call it). Posting
    /// WM_CANCELMODE is what ends the menu loop; harmless when no menu is open.
    pub fn cancel_menu(hwnd: isize) {
        unsafe {
            let _ = PostMessageW(
                Some(HWND(hwnd as *mut core::ffi::c_void)),
                WM_CANCELMODE,
                Default::default(),
                Default::default(),
            );
        }
    }

    pub fn hide(hwnd: HWND) {
        unsafe {
            let _ = ShowWindow(hwnd, SW_HIDE);
        }
    }

    pub fn set_topmost(hwnd: HWND, on: bool) {
        unsafe {
            let after = if on { HWND_TOPMOST } else { HWND_NOTOPMOST };
            let _ = SetWindowPos(
                hwnd,
                Some(after),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            );
        }
    }

    /// When the page calls `window.close()`, WebView2 only raises WindowCloseRequested: close the
    /// window then (the briefing page closes itself on Esc).
    pub fn close_on_window_close(webview: &tauri::webview::PlatformWebview, hwnd: isize) {
        use webview2_com::WindowCloseRequestedEventHandler;
        use windows::Win32::Foundation::{LPARAM, WPARAM};
        use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_CLOSE};
        unsafe {
            let Ok(core) = webview.controller().CoreWebView2() else {
                return;
            };
            let handler = WindowCloseRequestedEventHandler::create(Box::new(move |_, _| {
                let _ = PostMessageW(Some(HWND(hwnd as *mut _)), WM_CLOSE, WPARAM(0), LPARAM(0));
                Ok(())
            }));
            let mut token = 0i64;
            let _ = core.add_WindowCloseRequested(&handler, &mut token);
        }
    }

    /// Move keyboard focus into the page (the window having focus isn't enough for WebView2).
    pub fn focus_webview(webview: &tauri::webview::PlatformWebview) {
        use webview2_com::Microsoft::Web::WebView2::Win32::COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC;
        unsafe {
            let _ = webview
                .controller()
                .MoveFocus(COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC);
        }
    }

    /// WebView2 memory target: LOW while paused, NORMAL otherwise
    /// (`ICoreWebView2_19`). Must run on the main thread (with_webview does).
    pub fn set_memory_low(webview: &tauri::webview::PlatformWebview, low: bool) {
        use webview2_com::Microsoft::Web::WebView2::Win32::{
            ICoreWebView2_19, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW,
            COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
        };
        use windows_core::Interface;
        unsafe {
            let Ok(core) = webview.controller().CoreWebView2() else {
                return;
            };
            // Older WebView2 runtimes don't have _19: nothing to do then.
            if let Ok(core19) = core.cast::<ICoreWebView2_19>() {
                let level = if low {
                    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW
                } else {
                    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL
                };
                let _ = core19.SetMemoryUsageTargetLevel(level);
            }
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use super::*;

    pub fn fullscreen(_monitors: &[Monitor]) -> Fullscreen {
        Fullscreen::default()
    }

    /// No global cursor API here; the app falls back to Tauri's cursor
    /// position and a "still for a moment" rule for the release.
    pub fn cursor_and_button() -> Option<((i32, i32), Option<bool>)> {
        None
    }

    pub fn set_memory_low(_webview: &tauri::webview::PlatformWebview, _low: bool) {}

    pub fn close_on_window_close(_webview: &tauri::webview::PlatformWebview, _hwnd: isize) {}

    pub fn focus_webview(_webview: &tauri::webview::PlatformWebview) {}

    pub fn set_banner_lock(_size: Option<(u32, u32)>) {}

    pub fn begin_resize(_hwnd: isize, _hit_test: u32) {}

    pub fn in_size_move() -> bool {
        false
    }
}

pub use imp::*;
