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
        GetWindowLongPtrW, GetWindowRect, GetWindowThreadProcessId, IsIconic, PostMessageW, SetWindowLongPtrW,
        SetWindowPos, ShowWindow, GWL_EXSTYLE, HWND_NOTOPMOST, HWND_TOPMOST, SM_SWAPBUTTON,
        SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SW_HIDE, SW_SHOWNOACTIVATE, WS_EX_NOACTIVATE,
        WS_EX_APPWINDOW, WS_EX_TOOLWINDOW, WM_CANCELMODE,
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

    /// Make a window a non-activating tool window (no taskbar button, never
    /// takes focus). Call before the first show.
    pub fn make_noactivate(hwnd: HWND) {
        unsafe {
            let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let add = (WS_EX_NOACTIVATE.0 | WS_EX_TOOLWINDOW.0) as isize;
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | add);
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
}

pub use imp::*;
