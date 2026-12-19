//! The dock preview: while the tile is dragged near the top or bottom edge, a dashed outline of the
//! banner it would become, drawn on that screen.
//!
//! It is a small native layered window (no WebView, so no memory cost and no start-up delay), made
//! on its own thread with its own message loop. It is click-through, never takes focus, and is not
//! in the taskbar or Alt+Tab. `show`/`hide` only call `SetWindowPos`/`ShowWindow`, which are safe
//! from any thread, so the drag loop never waits for it.

use crate::geometry::Rect;

#[cfg(windows)]
mod imp {
    use super::Rect;
    use std::sync::mpsc;
    use windows::core::{w, PCWSTR};
    use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, RECT, WPARAM};
    use windows::Win32::Graphics::Gdi::{
        BeginPaint, CreateFontW, CreatePen, CreateSolidBrush, DeleteObject, DrawTextW, EndPaint,
        FillRect, Rectangle, SelectObject, SetBkMode, SetTextColor, DT_CENTER, DT_SINGLELINE,
        DT_VCENTER, PAINTSTRUCT, PS_DASH, TRANSPARENT,
    };
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetClientRect,
        GetMessageW, PostMessageW, PostQuitMessage, RegisterClassW, SetLayeredWindowAttributes,
        SetWindowPos, ShowWindow, TranslateMessage, HWND_TOPMOST, LWA_ALPHA, MSG, SWP_NOACTIVATE,
        SWP_SHOWWINDOW, SW_HIDE, WM_CLOSE, WM_DESTROY, WM_ERASEBKGND, WM_PAINT, WNDCLASSW,
        WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT,
        WS_POPUP,
    };

    /// BGR: the tile's cyan (#5ef6ff) and a dark fill.
    const CYAN: COLORREF = COLORREF(0x00FF_F65E);
    const FILL: COLORREF = COLORREF(0x0040_2a10);

    pub struct Preview {
        hwnd: isize,
    }

    unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
        match msg {
            WM_ERASEBKGND => LRESULT(1),
            WM_PAINT => {
                let mut ps = PAINTSTRUCT::default();
                let dc = BeginPaint(hwnd, &mut ps);
                let mut r = RECT::default();
                let _ = GetClientRect(hwnd, &mut r);
                let fill = CreateSolidBrush(FILL);
                FillRect(dc, &r, fill);
                let pen = CreatePen(PS_DASH, 2, CYAN);
                let old_pen = SelectObject(dc, pen.into());
                let hollow = windows::Win32::Graphics::Gdi::GetStockObject(
                    windows::Win32::Graphics::Gdi::NULL_BRUSH,
                );
                let old_brush = SelectObject(dc, hollow);
                let _ = Rectangle(dc, r.left + 2, r.top + 2, r.right - 2, r.bottom - 2);
                SelectObject(dc, old_brush);
                SelectObject(dc, old_pen);
                let font = CreateFontW(
                    (r.bottom - r.top).clamp(16, 40) / 2,
                    0,
                    0,
                    0,
                    700,
                    0,
                    0,
                    0,
                    Default::default(),
                    Default::default(),
                    Default::default(),
                    Default::default(),
                    Default::default(),
                    w!("Segoe UI"),
                );
                let old_font = SelectObject(dc, font.into());
                SetBkMode(dc, TRANSPARENT);
                SetTextColor(dc, CYAN);
                let mut text: Vec<u16> = "RELEASE TO DOCK".encode_utf16().collect();
                DrawTextW(
                    dc,
                    &mut text,
                    &mut r,
                    DT_CENTER | DT_VCENTER | DT_SINGLELINE,
                );
                SelectObject(dc, old_font);
                let _ = DeleteObject(font.into());
                let _ = DeleteObject(pen.into());
                let _ = DeleteObject(fill.into());
                let _ = EndPaint(hwnd, &ps);
                LRESULT(0)
            }
            WM_CLOSE => {
                let _ = DestroyWindow(hwnd);
                LRESULT(0)
            }
            WM_DESTROY => {
                PostQuitMessage(0);
                LRESULT(0)
            }
            _ => DefWindowProcW(hwnd, msg, wp, lp),
        }
    }

    impl Preview {
        /// Make the (hidden) overlay on its own thread. `None` if Windows refuses.
        pub fn start() -> Option<Self> {
            let (tx, rx) = mpsc::channel();
            std::thread::Builder::new()
                .name("tile-preview".into())
                .spawn(move || unsafe {
                    let Ok(inst) = GetModuleHandleW(PCWSTR::null()) else {
                        let _ = tx.send(0isize);
                        return;
                    };
                    let class = w!("JarvisTileDockPreview");
                    let wc = WNDCLASSW {
                        lpfnWndProc: Some(wndproc),
                        hInstance: inst.into(),
                        lpszClassName: class,
                        ..Default::default()
                    };
                    RegisterClassW(&wc); // already registered on a later drag: fine
                    let ex = WS_EX_LAYERED
                        | WS_EX_TRANSPARENT
                        | WS_EX_TOOLWINDOW
                        | WS_EX_NOACTIVATE
                        | WS_EX_TOPMOST;
                    let hwnd = CreateWindowExW(
                        ex,
                        class,
                        w!("Jarvis dock preview"),
                        WS_POPUP,
                        0,
                        0,
                        10,
                        10,
                        None,
                        None,
                        Some(inst.into()),
                        None,
                    );
                    let Ok(hwnd) = hwnd else {
                        let _ = tx.send(0isize);
                        return;
                    };
                    let _ = SetLayeredWindowAttributes(hwnd, COLORREF(0), 150, LWA_ALPHA);
                    let _ = tx.send(hwnd.0 as isize);
                    let mut msg = MSG::default();
                    while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                        let _ = TranslateMessage(&msg);
                        DispatchMessageW(&msg);
                    }
                })
                .ok()?;
            match rx.recv_timeout(std::time::Duration::from_secs(2)) {
                Ok(h) if h != 0 => Some(Self { hwnd: h }),
                _ => None,
            }
        }

        fn h(&self) -> HWND {
            HWND(self.hwnd as *mut core::ffi::c_void)
        }

        /// Place the outline over `r` (physical pixels) and show it without taking focus.
        pub fn show(&self, r: Rect) {
            unsafe {
                let _ = SetWindowPos(
                    self.h(),
                    Some(HWND_TOPMOST),
                    r.x,
                    r.y,
                    r.w as i32,
                    r.h as i32,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                );
            }
        }

        pub fn hide(&self) {
            unsafe {
                let _ = ShowWindow(self.h(), SW_HIDE);
            }
        }
    }

    impl Drop for Preview {
        fn drop(&mut self) {
            unsafe {
                let _ = PostMessageW(Some(self.h()), WM_CLOSE, WPARAM(0), LPARAM(0));
            }
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use super::Rect;

    /// No overlay off Windows (development only).
    pub struct Preview;

    impl Preview {
        pub fn start() -> Option<Self> {
            Some(Self)
        }
        pub fn show(&self, _r: Rect) {}
        pub fn hide(&self) {}
    }
}

pub use imp::Preview;
