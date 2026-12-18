//! Decisions with no Windows calls in them: when to pause, where notices go
//! and when to skip them. The Windows side (`winplat`) only gathers facts.

use crate::geometry::{find_by_name, primary_index, Layout, Monitor};
use crate::settings::{AlertsOn, FullscreenScope, PauseWhen};

/// What the full-screen check found.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Fullscreen {
    /// Something is full screen (exclusive D3D, a busy full-screen app, or a
    /// borderless window covering its monitor).
    pub active: bool,
    /// The monitor it covers, when known.
    pub monitor: Option<String>,
}

/// Should the tile pause (stop levels, polls, readouts; WebView memory low)?
pub fn should_pause(
    when: PauseWhen,
    scope: FullscreenScope,
    tile_visible: bool,
    tile_monitor: Option<&str>,
    fs: &Fullscreen,
) -> bool {
    match when {
        PauseWhen::Never => false,
        PauseWhen::Hidden => !tile_visible,
        PauseWhen::HiddenOrFullscreen => {
            if !tile_visible {
                return true;
            }
            if !fs.active {
                return false;
            }
            match scope {
                FullscreenScope::AnyMonitor => true,
                // Unknown monitor on either side: assume it's ours.
                FullscreenScope::SameMonitor => match (fs.monitor.as_deref(), tile_monitor) {
                    (Some(a), Some(b)) => a == b,
                    _ => true,
                },
            }
        }
    }
}

/// Which monitor a notice goes to.
///
/// - `alerts_on = tile`: the tile's monitor.
/// - `alerts_on = screen2`: the chosen notice screen if it is plugged in,
///   else the first monitor that isn't the primary, else the tile's.
pub fn notice_monitor(
    alerts_on: AlertsOn,
    notice_screen: Option<&str>,
    tile_monitor: Option<usize>,
    monitors: &[Monitor],
) -> Option<usize> {
    let fallback = tile_monitor
        .filter(|&i| i < monitors.len())
        .or_else(|| primary_index(monitors));
    match alerts_on {
        AlertsOn::Tile => fallback,
        AlertsOn::Screen2 => notice_screen
            .and_then(|n| find_by_name(monitors, n))
            .or_else(|| {
                monitors
                    .iter()
                    .position(|m| !m.primary)
                    .filter(|_| monitors.len() > 1)
            })
            .or(fallback),
    }
}

/// A notice is skipped only when the full tile is visible on the screen the
/// notice would go to (its log already shows it).
pub fn skip_notice(
    layout: Layout,
    tile_visible: bool,
    tile_monitor: Option<usize>,
    notice_monitor: Option<usize>,
) -> bool {
    layout == Layout::Full
        && tile_visible
        && tile_monitor.is_some()
        && tile_monitor == notice_monitor
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::tests::two;

    fn fs(monitor: Option<&str>) -> Fullscreen {
        Fullscreen {
            active: true,
            monitor: monitor.map(String::from),
        }
    }

    #[test]
    fn pause_rules() {
        use FullscreenScope::*;
        use PauseWhen::*;
        let none = Fullscreen::default();
        assert!(!should_pause(Never, SameMonitor, false, None, &fs(None)));
        assert!(should_pause(Hidden, SameMonitor, false, None, &none));
        assert!(!should_pause(
            Hidden,
            SameMonitor,
            true,
            None,
            &fs(Some("A"))
        ));
        assert!(should_pause(
            HiddenOrFullscreen,
            SameMonitor,
            false,
            Some("A"),
            &none
        ));
        assert!(!should_pause(
            HiddenOrFullscreen,
            SameMonitor,
            true,
            Some("A"),
            &none
        ));
        // Game on screen A, tile on screen B: keep running with same_monitor.
        assert!(!should_pause(
            HiddenOrFullscreen,
            SameMonitor,
            true,
            Some("B"),
            &fs(Some("A"))
        ));
        assert!(should_pause(
            HiddenOrFullscreen,
            SameMonitor,
            true,
            Some("A"),
            &fs(Some("A"))
        ));
        assert!(should_pause(
            HiddenOrFullscreen,
            AnyMonitor,
            true,
            Some("B"),
            &fs(Some("A"))
        ));
        // Exclusive full screen with no monitor known counts as ours.
        assert!(should_pause(
            HiddenOrFullscreen,
            SameMonitor,
            true,
            Some("B"),
            &fs(None)
        ));
    }

    #[test]
    fn notice_screen_choice() {
        let ms = two();
        // Default: the second monitor, wherever the tile is.
        assert_eq!(
            notice_monitor(AlertsOn::Screen2, None, Some(0), &ms),
            Some(1)
        );
        assert_eq!(
            notice_monitor(AlertsOn::Screen2, None, Some(1), &ms),
            Some(1)
        );
        // Chosen by name; a missing one falls back to the second monitor.
        assert_eq!(
            notice_monitor(AlertsOn::Screen2, Some("\\\\.\\DISPLAY1"), Some(1), &ms),
            Some(0)
        );
        assert_eq!(
            notice_monitor(AlertsOn::Screen2, Some("gone"), Some(0), &ms),
            Some(1)
        );
        // One monitor: follow the tile.
        let one = vec![ms[0].clone()];
        assert_eq!(
            notice_monitor(AlertsOn::Screen2, None, Some(0), &one),
            Some(0)
        );
        assert_eq!(notice_monitor(AlertsOn::Screen2, None, None, &one), Some(0));
        // alerts_on = tile.
        assert_eq!(notice_monitor(AlertsOn::Tile, None, Some(1), &ms), Some(1));
        assert_eq!(notice_monitor(AlertsOn::Tile, None, None, &ms), Some(0));
        assert_eq!(notice_monitor(AlertsOn::Tile, None, None, &[]), None);
    }

    #[test]
    fn skip_only_for_visible_full_tile_on_same_screen() {
        assert!(skip_notice(Layout::Full, true, Some(1), Some(1)));
        assert!(!skip_notice(Layout::Full, true, Some(0), Some(1)));
        assert!(!skip_notice(Layout::Full, false, Some(1), Some(1)));
        assert!(!skip_notice(Layout::Compact, true, Some(1), Some(1)));
        assert!(!skip_notice(Layout::Pill, true, Some(1), Some(1)));
        assert!(!skip_notice(Layout::Full, true, None, None));
    }
}
