//! Window geometry: layout sizes, docking, snapping and off-screen recovery.
//!
//! Everything is in physical pixels (what Windows and Tauri report for
//! monitors and windows); layout sizes are logical and multiplied by the
//! monitor's scale factor, so mixed DPI (100 % + 125 %) stays right.

use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct Rect {
    pub x: i32,
    pub y: i32,
    pub w: u32,
    pub h: u32,
}

impl Rect {
    pub const fn new(x: i32, y: i32, w: u32, h: u32) -> Self {
        Self { x, y, w, h }
    }
    pub fn right(&self) -> i32 {
        self.x + self.w as i32
    }
    pub fn bottom(&self) -> i32 {
        self.y + self.h as i32
    }
    pub fn contains(&self, px: i32, py: i32) -> bool {
        px >= self.x && px < self.right() && py >= self.y && py < self.bottom()
    }
    pub fn intersection(&self, o: &Rect) -> Option<Rect> {
        let x = self.x.max(o.x);
        let y = self.y.max(o.y);
        let r = self.right().min(o.right());
        let b = self.bottom().min(o.bottom());
        (r > x && b > y).then(|| Rect::new(x, y, (r - x) as u32, (b - y) as u32))
    }
    pub fn area(&self) -> u64 {
        self.w as u64 * self.h as u64
    }
    pub fn center(&self) -> (i32, i32) {
        (self.x + self.w as i32 / 2, self.y + self.h as i32 / 2)
    }
}

/// A monitor as the shell sees it. `name` is the Windows device name
/// (e.g. `\\.\DISPLAY2`), which is how screens are remembered.
#[derive(Clone, Debug, PartialEq)]
pub struct Monitor {
    pub name: String,
    pub bounds: Rect,
    /// Bounds minus the taskbar.
    pub work: Rect,
    pub scale: f64,
    pub primary: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Layout {
    Full,
    Compact,
    BannerTop,
    BannerBottom,
    SideLeft,
    SideRight,
    Pill,
    MiniPill,
}

impl Layout {
    pub const ALL: [Layout; 8] = [
        Layout::Full,
        Layout::Compact,
        Layout::BannerTop,
        Layout::BannerBottom,
        Layout::SideLeft,
        Layout::SideRight,
        Layout::Pill,
        Layout::MiniPill,
    ];

    pub fn as_str(&self) -> &'static str {
        match self {
            Layout::Full => "full",
            Layout::Compact => "compact",
            Layout::BannerTop => "banner_top",
            Layout::BannerBottom => "banner_bottom",
            Layout::SideLeft => "side_left",
            Layout::SideRight => "side_right",
            Layout::Pill => "pill",
            Layout::MiniPill => "mini_pill",
        }
    }

    pub fn parse(s: &str) -> Option<Layout> {
        Layout::ALL.into_iter().find(|l| l.as_str() == s)
    }

    /// Size in logical pixels (CSS px at 100 %).
    pub fn logical_size(&self) -> (f64, f64) {
        match self {
            Layout::Full => (420.0, 800.0),
            Layout::Compact => (320.0, 170.0),
            Layout::BannerTop | Layout::BannerBottom => (1192.0, 96.0),
            // A narrow strip: 132 wide, 760 tall, trimmed to 60 % of the screen height by layout_size.
            Layout::SideLeft | Layout::SideRight => (132.0, 760.0),
            Layout::Pill => (320.0, 44.0),
            Layout::MiniPill => (140.0, 32.0),
        }
    }

    pub fn banner_edge(&self) -> Option<Edge> {
        match self {
            Layout::BannerTop => Some(Edge::Top),
            Layout::BannerBottom => Some(Edge::Bottom),
            Layout::SideLeft => Some(Edge::Left),
            Layout::SideRight => Some(Edge::Right),
            _ => None,
        }
    }

    /// Docked to a screen edge (a banner along the top or bottom, or a strip down one side).
    pub fn is_banner(&self) -> bool {
        self.banner_edge().is_some()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Edge {
    Top,
    Bottom,
    Left,
    Right,
}

impl Edge {
    pub fn banner(&self) -> Layout {
        match self {
            Edge::Top => Layout::BannerTop,
            Edge::Bottom => Layout::BannerBottom,
            Edge::Left => Layout::SideLeft,
            Edge::Right => Layout::SideRight,
        }
    }
}

/// A side strip is never taller than this share of the work area.
pub const SIDE_MAX_HEIGHT: f64 = 0.6;
/// Where a screen edge is also the seam to the next screen, docking needs the cursor this close
/// (logical px), so dragging across the seam does not dock by accident.
pub const SEAM_THRESHOLD: f64 = 6.0;
/// Margin from screen edges for recovered windows and notices (logical px).
pub const MARGIN: f64 = 16.0;
/// How close the cursor must get to a top/bottom edge to offer docking.
pub const DOCK_THRESHOLD: f64 = 24.0;
/// Edges and corners snap within this distance after a move.
pub const SNAP_THRESHOLD: f64 = 16.0;
/// At least this much of the window (physical px at 100 %) must be on a
/// screen to count as reachable.
const MIN_VISIBLE: (f64, f64) = (48.0, 24.0);

fn px(logical: f64, scale: f64) -> u32 {
    (logical * scale).round().max(1.0) as u32
}

/// Window size for a layout on a monitor, never larger than its work area.
pub fn layout_size(layout: Layout, m: &Monitor) -> (u32, u32) {
    let (w, h) = layout.logical_size();
    let margin = px(MARGIN, m.scale);
    let (max_w, max_h) = if matches!(layout, Layout::SideLeft | Layout::SideRight) {
        (m.work.w, (m.work.h as f64 * SIDE_MAX_HEIGHT).round() as u32)
    } else if layout.is_banner() {
        (m.work.w, m.work.h)
    } else {
        (
            m.work.w.saturating_sub(2 * margin).max(1),
            m.work.h.saturating_sub(2 * margin).max(1),
        )
    };
    (px(w, m.scale).min(max_w), px(h, m.scale).min(max_h))
}

/// A banner: centred on the work area, flush with its top or bottom edge.
pub fn banner_rect(edge: Edge, m: &Monitor) -> Rect {
    let layout = edge.banner();
    let (w, h) = layout_size(layout, m);
    match edge {
        // A side strip sits against the edge, centred up and down.
        Edge::Left | Edge::Right => {
            let y = m.work.y + (m.work.h.saturating_sub(h) / 2) as i32;
            let x = if edge == Edge::Left {
                m.work.x
            } else {
                m.work.right() - w as i32
            };
            return Rect::new(x, y, w, h);
        }
        _ => {}
    }
    let x = m.work.x + (m.work.w.saturating_sub(w) / 2) as i32;
    let y = match edge {
        Edge::Bottom => m.work.bottom() - h as i32,
        _ => m.work.y,
    };
    Rect::new(x, y, w, h)
}

/// Where the briefing page opens (`tile/PROTOCOL.md`, "Briefing window"). `second`: a non-primary
/// monitor, a portrait one first, else the largest; with none (or `main`) the primary. Full work-area
/// height at the monitor's left edge; a landscape monitor gets a page-shaped width.
pub fn briefing_rect(monitors: &[Monitor], screen: &str) -> Option<Rect> {
    let portrait = |m: &Monitor| m.work.h > m.work.w;
    let pick = if screen == "second" {
        let others = || monitors.iter().enumerate().filter(|(_, m)| !m.primary);
        others()
            .filter(|(_, m)| portrait(m))
            .max_by_key(|(_, m)| m.work.area())
            .or_else(|| others().max_by_key(|(_, m)| m.work.area()))
            .map(|(i, _)| i)
    } else {
        None
    };
    let m = &monitors[pick.or_else(|| primary_index(monitors))?];
    let w = &m.work;
    let width = if portrait(m) {
        w.w
    } else {
        w.w.min(px(720.0, m.scale).max((w.h as f64 * 0.5625).round() as u32))
    };
    Some(Rect::new(w.x, w.y, width, w.h))
}

/// `r` without the part a tile window `t` covers: the largest piece of `r` left above, below,
/// left or right of `t`. If `t` doesn't touch `r`, or no piece keeps at least half of `r`, `r`
/// comes back as it was (better to be covered a little than squeezed).
pub fn avoid(r: Rect, t: Option<Rect>) -> Rect {
    let Some(t) = t else { return r };
    if r.intersection(&t).is_none() {
        return r;
    }
    let span = |a: i32, b: i32| (b - a).max(0) as u32;
    let pieces = [
        Rect::new(r.x, r.y, r.w, span(r.y, t.y)),
        Rect::new(r.x, t.bottom(), r.w, span(t.bottom(), r.bottom())),
        Rect::new(r.x, r.y, span(r.x, t.x), r.h),
        Rect::new(t.right(), r.y, span(t.right(), r.right()), r.h),
    ];
    pieces
        .into_iter()
        .filter(|p| p.area() * 2 >= r.area())
        .max_by_key(Rect::area)
        .unwrap_or(r)
}

/// The monitor under a point, if any.
pub fn monitor_at(monitors: &[Monitor], x: i32, y: i32) -> Option<usize> {
    monitors.iter().position(|m| m.bounds.contains(x, y))
}

/// The monitor a window is mostly on (largest overlap), else the nearest.
pub fn monitor_for_rect(monitors: &[Monitor], r: &Rect) -> Option<usize> {
    let best = monitors
        .iter()
        .enumerate()
        .filter_map(|(i, m)| m.bounds.intersection(r).map(|x| (i, x.area())))
        .max_by_key(|&(_, a)| a)
        .map(|(i, _)| i);
    best.or_else(|| {
        let (cx, cy) = r.center();
        monitors
            .iter()
            .enumerate()
            .min_by_key(|(_, m)| {
                let (mx, my) = m.bounds.center();
                (mx as i64 - cx as i64).pow(2) + (my as i64 - cy as i64).pow(2)
            })
            .map(|(i, _)| i)
    })
}

pub fn primary_index(monitors: &[Monitor]) -> Option<usize> {
    monitors
        .iter()
        .position(|m| m.primary)
        .or(if monitors.is_empty() { None } else { Some(0) })
}

pub fn find_by_name(monitors: &[Monitor], name: &str) -> Option<usize> {
    monitors.iter().position(|m| m.name == name)
}

/// While dragging: is the cursor close enough to a screen edge to
/// dock there (top, bottom, or a side that is not a seam between screens)? Uses the work area, so the bottom edge is the top of the
/// taskbar (the cursor over the taskbar counts too).
/// How close to a side edge the cursor must be to dock. A seam to another screen (the edge you drag
/// across to reach it) needs a much closer cursor, so crossing it does not dock by accident.
fn side_threshold(monitors: &[Monitor], m: &Monitor, past_x: i32, y: i32, th: i32) -> i32 {
    if monitors.iter().any(|o| o.bounds.contains(past_x, y)) {
        (SEAM_THRESHOLD * m.scale).round() as i32
    } else {
        th
    }
}

pub fn dock_edge(monitors: &[Monitor], cursor: (i32, i32)) -> Option<(usize, Edge)> {
    let i = monitor_at(monitors, cursor.0, cursor.1)?;
    let m = &monitors[i];
    let th = (DOCK_THRESHOLD * m.scale).round() as i32;
    if cursor.1 <= m.work.y + th {
        Some((i, Edge::Top))
    } else if cursor.1 >= m.work.bottom() - th {
        Some((i, Edge::Bottom))
    } else if cursor.0 <= m.work.x + side_threshold(monitors, m, m.bounds.x - 1, cursor.1, th) {
        Some((i, Edge::Left))
    } else if cursor.0
        >= m.work.right() - side_threshold(monitors, m, m.bounds.right(), cursor.1, th)
    {
        Some((i, Edge::Right))
    } else {
        None
    }
}

/// Is enough of the window on some screen to grab it?
pub fn is_reachable(monitors: &[Monitor], r: &Rect) -> bool {
    monitors.iter().any(|m| {
        m.work.intersection(r).is_some_and(|i| {
            i.w as f64 >= (MIN_VISIBLE.0 * m.scale).min(r.w as f64)
                && i.h as f64 >= (MIN_VISIBLE.1 * m.scale).min(r.h as f64)
        })
    })
}

/// Move `r` the least amount so it lies inside `area` (top-left wins if it
/// is bigger than the area).
pub fn clamp_into(r: Rect, area: &Rect) -> Rect {
    let max_x = area.right() - r.w as i32;
    let max_y = area.bottom() - r.h as i32;
    Rect::new(
        r.x.min(max_x).max(area.x),
        r.y.min(max_y).max(area.y),
        r.w,
        r.h,
    )
}

/// After a move: stick to the work area's edges when within the threshold.
pub fn snap(r: Rect, m: &Monitor) -> Rect {
    let th = (SNAP_THRESHOLD * m.scale).round() as i32;
    let mut out = r;
    if (r.x - m.work.x).abs() <= th {
        out.x = m.work.x;
    } else if (m.work.right() - r.right()).abs() <= th {
        out.x = m.work.right() - r.w as i32;
    }
    if (r.y - m.work.y).abs() <= th {
        out.y = m.work.y;
    } else if (m.work.bottom() - r.bottom()).abs() <= th {
        out.y = m.work.bottom() - r.h as i32;
    }
    out
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Corner {
    TopLeft,
    #[default]
    TopRight,
    BottomLeft,
    BottomRight,
}

/// Which corner of the monitor's work area the window is nearest.
pub fn nearest_corner(r: &Rect, m: &Monitor) -> Corner {
    let (cx, cy) = r.center();
    let (mx, my) = m.work.center();
    match (cx < mx, cy < my) {
        (true, true) => Corner::TopLeft,
        (false, true) => Corner::TopRight,
        (true, false) => Corner::BottomLeft,
        (false, false) => Corner::BottomRight,
    }
}

/// A rect of size (w, h) in a corner of a monitor's work area.
pub fn corner_rect(corner: Corner, w: u32, h: u32, m: &Monitor) -> Rect {
    let margin = px(MARGIN, m.scale) as i32;
    let left = m.work.x + margin;
    let top = m.work.y + margin;
    let right = m.work.right() - margin - w as i32;
    let bottom = m.work.bottom() - margin - h as i32;
    let (x, y) = match corner {
        Corner::TopLeft => (left, top),
        Corner::TopRight => (right, top),
        Corner::BottomLeft => (left, bottom),
        Corner::BottomRight => (right, bottom),
    };
    clamp_into(Rect::new(x, y, w, h), &m.work)
}

/// A remembered position: relative to the named monitor's work area, so it
/// survives a monitor moving in the arrangement or changing its number.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SavedPos {
    pub monitor: String,
    pub dx: i32,
    pub dy: i32,
    #[serde(default)]
    pub corner: Corner,
}

impl SavedPos {
    pub fn capture(r: &Rect, monitors: &[Monitor]) -> Option<SavedPos> {
        let m = &monitors[monitor_for_rect(monitors, r)?];
        Some(SavedPos {
            monitor: m.name.clone(),
            dx: r.x - m.work.x,
            dy: r.y - m.work.y,
            corner: nearest_corner(r, m),
        })
    }
}

/// Where to put a window of size (w, h) for a saved position.
///
/// - Monitor still there: same spot relative to it, pulled fully on screen.
/// - Monitor gone or no saved spot: the same corner of the primary monitor
///   (top-right when nothing was saved).
pub fn restore(saved: Option<&SavedPos>, w: u32, h: u32, monitors: &[Monitor]) -> Option<Rect> {
    if let Some(s) = saved {
        if let Some(i) = find_by_name(monitors, &s.monitor) {
            let m = &monitors[i];
            let r = Rect::new(m.work.x + s.dx, m.work.y + s.dy, w, h);
            return Some(clamp_into(r, &m.work));
        }
    }
    let p = &monitors[primary_index(monitors)?];
    let corner = saved.map(|s| s.corner).unwrap_or_default();
    Some(corner_rect(corner, w, h, p))
}

/// If a window has ended up unreachable (monitor unplugged while open),
/// where should it go? `None` when it is fine where it is.
pub fn recover_if_offscreen(r: &Rect, corner: Corner, monitors: &[Monitor]) -> Option<Rect> {
    if monitors.is_empty() || is_reachable(monitors, r) {
        return None;
    }
    let p = &monitors[primary_index(monitors)?];
    Some(corner_rect(corner, r.w, r.h, p))
}

/// Where notices go: top-right of the work area, moved left of `avoid` (a side strip docked on the
/// right) when they would overlap it.
pub fn notice_rect(m: &Monitor, logical: (f64, f64), avoid: Option<Rect>) -> Rect {
    let w = px(logical.0, m.scale).min(m.work.w);
    let h = px(logical.1, m.scale).min(m.work.h);
    let mut r = corner_rect(Corner::TopRight, w, h, m);
    if let Some(a) = avoid {
        if a.intersection(&r).is_some() {
            r.x = (a.x - r.w as i32).max(m.work.x);
        }
    }
    r
}

// -- free resize: forms, snapping, limits -----------------------------------------

/// Height (logical px) where the pill forms give way to compact, and compact to full.
const FORM_BOUNDS: [f64; 2] = [110.0, 440.0];
/// Width (logical px) where a short tile is a mini pill rather than a pill.
const PILL_WIDTH_BOUND: f64 = 230.0;
/// A boundary has to be crossed by this much before the form changes, so it never flickers at the line.
pub const FORM_HYSTERESIS: f64 = 10.0;
/// While resizing, a size this close (logical px) to a preset sticks to it. Alt turns it off.
pub const SIZE_SNAP: f64 = 12.0;
/// Smallest size: the mini pill.
pub const MIN_LOGICAL: (f64, f64) = (140.0, 32.0);
/// Largest size, before the screen's own limit.
pub const MAX_LOGICAL: (f64, f64) = (900.0, 1600.0);

/// The floating forms, smallest first: a resize steps through them.
pub const LADDER: [Layout; 4] = [
    Layout::MiniPill,
    Layout::Pill,
    Layout::Compact,
    Layout::Full,
];

/// Which form a free-sized window (logical px) is, given the form it is now.
/// A boundary is only crossed once the size is `FORM_HYSTERESIS` past it. A banner counts as compact.
pub fn form_for(w: f64, h: f64, current: Layout) -> Layout {
    let mut tier: usize = match current {
        Layout::MiniPill | Layout::Pill => 0,
        Layout::Full => 2,
        _ => 1,
    };
    loop {
        if tier < 2 && h >= FORM_BOUNDS[tier] + FORM_HYSTERESIS {
            tier += 1;
        } else if tier > 0 && h < FORM_BOUNDS[tier - 1] - FORM_HYSTERESIS {
            tier -= 1;
        } else {
            break;
        }
    }
    match tier {
        2 => Layout::Full,
        1 => Layout::Compact,
        _ => {
            let was_mini = current == Layout::MiniPill;
            let bound = if was_mini {
                PILL_WIDTH_BOUND + FORM_HYSTERESIS
            } else {
                PILL_WIDTH_BOUND - FORM_HYSTERESIS
            };
            // Coming from a taller form there is no history: use the plain boundary.
            let from_pill_form = matches!(current, Layout::MiniPill | Layout::Pill);
            let bound = if from_pill_form {
                bound
            } else {
                PILL_WIDTH_BOUND
            };
            if w >= bound {
                Layout::Pill
            } else {
                Layout::MiniPill
            }
        }
    }
}

/// Presets a free resize sticks to, per axis (logical px).
fn snap_values(axis_height: bool) -> Vec<f64> {
    LADDER
        .iter()
        .map(|l| {
            let (w, h) = l.logical_size();
            if axis_height {
                h
            } else {
                w
            }
        })
        .collect()
}

/// Stick a size (logical px) to the nearest preset on each axis within `SIZE_SNAP`.
pub fn snap_size(w: f64, h: f64) -> (f64, f64) {
    fn one(v: f64, presets: Vec<f64>) -> f64 {
        presets
            .into_iter()
            .filter(|p| (v - p).abs() <= SIZE_SNAP)
            .min_by(|a, b| (v - a).abs().total_cmp(&(v - b).abs()))
            .unwrap_or(v)
    }
    (one(w, snap_values(false)), one(h, snap_values(true)))
}

/// Smallest and largest window size (physical px) on a monitor: the mini pill up to the work area
/// minus the margin (and never beyond `MAX_LOGICAL`).
pub fn size_limits(m: &Monitor) -> ((u32, u32), (u32, u32)) {
    let min = (px(MIN_LOGICAL.0, m.scale), px(MIN_LOGICAL.1, m.scale));
    let margin = px(MARGIN, m.scale);
    let max = (
        px(MAX_LOGICAL.0, m.scale)
            .min(m.work.w.saturating_sub(2 * margin))
            .max(min.0),
        px(MAX_LOGICAL.1, m.scale)
            .min(m.work.h.saturating_sub(2 * margin))
            .max(min.1),
    );
    (min, max)
}

/// A free size (logical px) clamped into the limits on `m`, as physical px.
pub fn clamp_size(w: f64, h: f64, m: &Monitor) -> (u32, u32) {
    let (min, max) = size_limits(m);
    (
        px(w, m.scale).clamp(min.0, max.0),
        px(h, m.scale).clamp(min.1, max.1),
    )
}

/// A remembered size for a form, in logical px (so it survives a change of scaling).
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct SavedSize {
    pub w: f64,
    pub h: f64,
}

#[cfg(test)]
pub mod tests {
    use super::*;

    pub fn mon(name: &str, x: i32, y: i32, w: u32, h: u32, scale: f64, primary: bool) -> Monitor {
        // 48 px taskbar at the bottom, scaled.
        let tb = (48.0 * scale) as u32;
        Monitor {
            name: name.into(),
            bounds: Rect::new(x, y, w, h),
            work: Rect::new(x, y, w, h - tb),
            scale,
            primary,
        }
    }

    /// 1440p primary at 100 % plus a 1080p screen on the right at 125 %.
    pub fn two() -> Vec<Monitor> {
        vec![
            mon("\\\\.\\DISPLAY1", 0, 0, 2560, 1440, 1.0, true),
            mon("\\\\.\\DISPLAY2", 2560, 0, 1920, 1080, 1.25, false),
        ]
    }

    #[test]
    fn briefing_prefers_a_portrait_second_screen() {
        // Aaron's desk: 1080p primary, a portrait screen to its left.
        let ms = vec![
            Monitor {
                name: "1".into(),
                bounds: Rect::new(0, 0, 1920, 1080),
                work: Rect::new(0, 0, 1920, 1032),
                scale: 1.0,
                primary: true,
            },
            Monitor {
                name: "2".into(),
                bounds: Rect::new(-1050, -161, 1050, 1680),
                work: Rect::new(-1050, -161, 1050, 1632),
                scale: 1.0,
                primary: false,
            },
        ];
        assert_eq!(
            briefing_rect(&ms, "second"),
            Some(Rect::new(-1050, -161, 1050, 1632))
        );
        // "main" (or anything else) is the primary: landscape, so page-shaped at its left edge.
        assert_eq!(briefing_rect(&ms, "main"), Some(Rect::new(0, 0, 720, 1032)));
    }

    #[test]
    fn briefing_second_falls_back() {
        let ms = two();
        // The other screen is landscape: largest non-primary, width max(720 * 1.25, h * 0.5625).
        let r = briefing_rect(&ms, "second").unwrap();
        assert_eq!((r.x, r.y, r.w, r.h), (2560, 0, 900, 1020));
        // One screen only: the primary.
        let one = vec![ms[0].clone()];
        assert_eq!(
            briefing_rect(&one, "second"),
            Some(Rect::new(0, 0, 783, 1392))
        );
        assert_eq!(briefing_rect(&[], "second"), None);
    }

    #[test]
    fn layout_names_round_trip() {
        for l in Layout::ALL {
            assert_eq!(Layout::parse(l.as_str()), Some(l));
            let json = serde_json::to_string(&l).unwrap();
            assert_eq!(json, format!("\"{}\"", l.as_str()));
        }
        assert_eq!(Layout::parse("huge"), None);
    }

    #[test]
    fn sizes_scale_with_dpi_and_fit_work_area() {
        let ms = two();
        assert_eq!(layout_size(Layout::Full, &ms[0]), (420, 800));
        assert_eq!(layout_size(Layout::Pill, &ms[1]), (400, 55));
        // Full at 125 % is 1000 tall; the 1080p work area (1020) minus margins caps it.
        assert_eq!(layout_size(Layout::Full, &ms[1]), (525, 1020 - 40));
        // A small laptop screen narrower than a banner: banner fits the width.
        let small = mon("S", 0, 0, 1366, 768, 1.25, true);
        assert_eq!(layout_size(Layout::BannerTop, &small).0, 1366);
    }

    #[test]
    fn banner_docks_to_work_area() {
        let ms = two();
        let top = banner_rect(Edge::Top, &ms[0]);
        assert_eq!(top, Rect::new((2560 - 1192) / 2, 0, 1192, 96));
        let bottom = banner_rect(Edge::Bottom, &ms[0]);
        assert_eq!(bottom.bottom(), 1440 - 48);
        // Second monitor at 125 %: 1490 x 120, centred on it.
        let b2 = banner_rect(Edge::Bottom, &ms[1]);
        assert_eq!((b2.w, b2.h), (1490, 120));
        assert_eq!(b2.x, 2560 + (1920 - 1490) / 2);
        assert_eq!(b2.bottom(), ms[1].work.bottom());
    }

    #[test]
    fn dock_edge_near_top_and_bottom_only() {
        let ms = two();
        assert_eq!(dock_edge(&ms, (1000, 3)), Some((0, Edge::Top)));
        assert_eq!(dock_edge(&ms, (1000, 24)), Some((0, Edge::Top)));
        assert_eq!(dock_edge(&ms, (1000, 25)), None);
        assert_eq!(dock_edge(&ms, (1000, 700)), None);
        // Bottom edge is the top of the taskbar; over the taskbar counts.
        assert_eq!(dock_edge(&ms, (1000, 1392 - 10)), Some((0, Edge::Bottom)));
        assert_eq!(dock_edge(&ms, (1000, 1420)), Some((0, Edge::Bottom)));
        // Second monitor: threshold scales to 30 px.
        assert_eq!(dock_edge(&ms, (3000, 30)), Some((1, Edge::Top)));
        assert_eq!(dock_edge(&ms, (3000, 31)), None);
        // Off every monitor.
        assert_eq!(dock_edge(&ms, (-50, 0)), None);
    }

    #[test]
    fn side_docking_edges_and_rects() {
        let ms = two();
        // Left edge of the first screen, mid-height.
        assert_eq!(dock_edge(&ms, (3, 700)), Some((0, Edge::Left)));
        assert_eq!(dock_edge(&ms, (25, 700)), None);
        // The seam between the two screens docks only at the very edge (6 px), from either side.
        let seam = ms[0].bounds.right();
        assert_eq!(dock_edge(&ms, (seam - 3, 700)), Some((0, Edge::Right)));
        assert_eq!(dock_edge(&ms, (seam - 10, 700)), None);
        assert_eq!(dock_edge(&ms, (seam + 3, 700)), Some((1, Edge::Left)));
        assert_eq!(dock_edge(&ms, (seam + 10, 700)), None);
        // Top and bottom still win in a corner.
        assert_eq!(dock_edge(&ms, (3, 3)), Some((0, Edge::Top)));
        // A narrow strip, centred up and down, against the edge.
        let left = banner_rect(Edge::Left, &ms[0]);
        assert_eq!((left.x, left.w), (ms[0].work.x, 132));
        assert_eq!(left.h, 760);
        assert_eq!(left.y, ms[0].work.y + ((ms[0].work.h - 760) / 2) as i32);
        let right = banner_rect(Edge::Right, &ms[0]);
        assert_eq!(right.x + right.w as i32, ms[0].work.right());
        // On a short screen it is cut to 60 % of the height.
        let short = mon("short", 0, 0, 1920, 900, 1.0, true);
        assert_eq!(
            banner_rect(Edge::Right, &short).h,
            (short.work.h as f64 * 0.6).round() as u32
        );
        assert!(Layout::SideLeft.is_banner() && Layout::SideRight.is_banner());
        assert_eq!(Layout::parse("side_right"), Some(Layout::SideRight));
    }

    #[test]
    fn monitor_for_rect_prefers_largest_overlap() {
        let ms = two();
        assert_eq!(
            monitor_for_rect(&ms, &Rect::new(2400, 100, 420, 800)),
            Some(1)
        );
        assert_eq!(
            monitor_for_rect(&ms, &Rect::new(2300, 100, 420, 800)),
            Some(0)
        );
        // Entirely off screen: nearest.
        assert_eq!(
            monitor_for_rect(&ms, &Rect::new(9000, 100, 420, 800)),
            Some(1)
        );
    }

    #[test]
    fn saved_position_is_relative_to_its_monitor() {
        let mut ms = two();
        let r = Rect::new(2560 + 100, 50, 420, 800);
        let s = SavedPos::capture(&r, &ms).unwrap();
        assert_eq!(
            (s.monitor.as_str(), s.dx, s.dy),
            ("\\\\.\\DISPLAY2", 100, 50)
        );
        assert_eq!(s.corner, Corner::TopLeft);
        // The second screen is moved to the left of the primary.
        ms[1].bounds.x = -1920;
        ms[1].work.x = -1920;
        assert_eq!(
            restore(Some(&s), 420, 800, &ms),
            Some(Rect::new(-1820, 50, 420, 800))
        );
    }

    #[test]
    fn restore_pulls_back_on_screen_after_resolution_change() {
        let mut ms = two();
        let s = SavedPos {
            monitor: "\\\\.\\DISPLAY1".into(),
            dx: 2000,
            dy: 900,
            corner: Corner::BottomRight,
        };
        ms[0] = mon("\\\\.\\DISPLAY1", 0, 0, 1920, 1080, 1.0, true);
        let r = restore(Some(&s), 420, 800, &ms).unwrap();
        assert_eq!(r, Rect::new(1920 - 420, 1032 - 800, 420, 800));
    }

    #[test]
    fn missing_monitor_goes_to_same_corner_of_primary() {
        let ms = two();
        let s = SavedPos {
            monitor: "\\\\.\\DISPLAY7".into(),
            dx: 10,
            dy: 10,
            corner: Corner::BottomLeft,
        };
        let r = restore(Some(&s), 320, 44, &ms).unwrap();
        assert_eq!(r, Rect::new(16, 1392 - 16 - 44, 320, 44));
        // Nothing saved: top-right of the primary.
        let r = restore(None, 420, 800, &ms).unwrap();
        assert_eq!(r, Rect::new(2560 - 16 - 420, 16, 420, 800));
        assert_eq!(restore(None, 1, 1, &[]), None);
    }

    #[test]
    fn offscreen_recovery() {
        let ms = two();
        // Fully on screen, or mostly hanging off but grabbable: leave it.
        assert_eq!(
            recover_if_offscreen(&Rect::new(100, 100, 420, 800), Corner::TopLeft, &ms),
            None
        );
        assert_eq!(
            recover_if_offscreen(&Rect::new(-370, 100, 420, 800), Corner::TopLeft, &ms),
            None
        );
        // Only a 20 px sliver on screen: recover.
        let r = recover_if_offscreen(&Rect::new(-400, 100, 420, 800), Corner::TopLeft, &ms);
        assert_eq!(r, Some(Rect::new(16, 16, 420, 800)));
        // Where the unplugged second monitor used to be.
        let one = vec![ms[0].clone()];
        let r = recover_if_offscreen(&Rect::new(3000, 50, 320, 44), Corner::TopRight, &one);
        assert_eq!(r, Some(Rect::new(2560 - 16 - 320, 16, 320, 44)));
        // A window only in the taskbar strip is not reachable.
        assert!(!is_reachable(&ms, &Rect::new(100, 1400, 320, 40)));
    }

    #[test]
    fn snapping() {
        let ms = two();
        let m = &ms[0];
        assert_eq!(
            snap(Rect::new(10, 12, 420, 800), m),
            Rect::new(0, 0, 420, 800)
        );
        assert_eq!(
            snap(Rect::new(2560 - 430, 1392 - 805, 420, 800), m),
            Rect::new(2560 - 420, 1392 - 800, 420, 800)
        );
        assert_eq!(
            snap(Rect::new(500, 300, 420, 800), m),
            Rect::new(500, 300, 420, 800)
        );
    }

    #[test]
    fn clamp_and_notice_placement() {
        let ms = two();
        assert_eq!(
            clamp_into(Rect::new(-50, -50, 100, 100), &ms[0].work),
            Rect::new(0, 0, 100, 100)
        );
        let n = notice_rect(&ms[1], (360.0, 400.0), None);
        assert_eq!((n.w, n.h), (450, 500));
        assert_eq!(n.right(), ms[1].work.right() - 20);
        assert_eq!(n.y, 20);
        // Beside a right-hand strip that reaches the notice, it moves left of it.
        let strip = banner_rect(Edge::Right, &ms[1]);
        let beside = notice_rect(
            &ms[1],
            (360.0, 400.0),
            Some(Rect::new(strip.x, 0, strip.w, 1000)),
        );
        assert_eq!(beside.right(), strip.x);
        assert_eq!(beside.y, 20);
        // A strip that is clear of the notice leaves it where it was.
        let clear = notice_rect(
            &ms[1],
            (360.0, 400.0),
            Some(Rect::new(strip.x, 900, strip.w, 100)),
        );
        assert_eq!(clear, n);
    }

    #[test]
    fn forms_follow_height_with_hysteresis() {
        // Growing: compact until 10 past the line, then full; and not back until 10 under it.
        assert_eq!(form_for(420.0, 445.0, Layout::Compact), Layout::Compact);
        assert_eq!(form_for(420.0, 451.0, Layout::Compact), Layout::Full);
        assert_eq!(form_for(420.0, 435.0, Layout::Full), Layout::Full);
        assert_eq!(form_for(420.0, 429.0, Layout::Full), Layout::Compact);
        // Pill <-> compact.
        assert_eq!(form_for(320.0, 115.0, Layout::Pill), Layout::Pill);
        assert_eq!(form_for(320.0, 121.0, Layout::Pill), Layout::Compact);
        assert_eq!(form_for(320.0, 105.0, Layout::Compact), Layout::Compact);
        assert_eq!(form_for(320.0, 99.0, Layout::Compact), Layout::Pill);
        // Mini pill by width.
        assert_eq!(form_for(200.0, 40.0, Layout::Pill), Layout::MiniPill);
        assert_eq!(form_for(235.0, 40.0, Layout::MiniPill), Layout::MiniPill);
        assert_eq!(form_for(241.0, 40.0, Layout::MiniPill), Layout::Pill);
        // Several boundaries in one jump, and the presets map to themselves.
        assert_eq!(form_for(420.0, 800.0, Layout::MiniPill), Layout::Full);
        assert_eq!(form_for(140.0, 32.0, Layout::Full), Layout::MiniPill);
        for l in LADDER {
            let (w, h) = l.logical_size();
            assert_eq!(form_for(w, h, l), l, "{l:?}");
        }
    }

    #[test]
    fn no_flicker_walking_across_every_boundary() {
        // Sweep the height up and down in 1 px steps: the form may change at most once per boundary
        // each way, never back and forth.
        let mut form = Layout::MiniPill;
        let mut changes = 0;
        for h in 30..=900 {
            let f = form_for(320.0, h as f64, form);
            if f != form {
                changes += 1;
                form = f;
            }
        }
        for h in (30..=900).rev() {
            let f = form_for(320.0, h as f64, form);
            if f != form {
                changes += 1;
                form = f;
            }
        }
        // mini -> pill (the width is 320), pill -> compact -> full, then back down: 5 changes, none twice.
        assert_eq!(changes, 5);
    }

    #[test]
    fn sizes_snap_to_presets_within_twelve_pixels() {
        assert_eq!(snap_size(428.0, 790.0), (420.0, 800.0));
        assert_eq!(snap_size(300.0, 180.0), (300.0, 170.0));
        assert_eq!(snap_size(330.0, 50.0), (320.0, 44.0));
        assert_eq!(snap_size(380.0, 400.0), (380.0, 400.0));
        // Nearest wins when two are close (44 and 32 are 12 apart).
        assert_eq!(snap_size(150.0, 37.0), (140.0, 32.0));
    }

    #[test]
    fn size_limits_follow_the_screen() {
        let ms = two();
        let ((min_w, min_h), (max_w, max_h)) = size_limits(&ms[0]);
        assert_eq!((min_w, min_h), (140, 32));
        assert_eq!((max_w, max_h), (900, 1392 - 32));
        // Smaller screen: the work area wins. 125 %: limits scale.
        let ((mw, _), (xw, xh)) = size_limits(&ms[1]);
        assert_eq!(mw, 175);
        assert_eq!((xw, xh), (1125, 1020 - 40));
        let tiny = mon("T", 0, 0, 500, 400, 1.0, true);
        assert_eq!(size_limits(&tiny).1 .0, 468);
        assert_eq!(clamp_size(5000.0, 5000.0, &tiny), (468, 400 - 48 - 32));
        assert_eq!(clamp_size(1.0, 1.0, &tiny), (140, 32));
    }

    #[test]
    fn briefing_avoids_the_docked_tile() {
        let page = Rect::new(-1050, -161, 1050, 1632);
        // Banner along the top of the portrait screen.
        let banner = Rect::new(-1050, -161, 1050, 96);
        assert_eq!(avoid(page, Some(banner)), Rect::new(-1050, -65, 1050, 1536));
        // Banner along the bottom.
        let bottom = Rect::new(-1050, 1375, 1050, 96);
        assert_eq!(
            avoid(page, Some(bottom)),
            Rect::new(-1050, -161, 1050, 1536)
        );
        // Slim side strip on the left.
        let side = Rect::new(-1050, 275, 132, 760);
        assert_eq!(avoid(page, Some(side)), Rect::new(-918, -161, 918, 1632));
        // Tile elsewhere, or none: unchanged.
        assert_eq!(avoid(page, Some(Rect::new(0, 0, 400, 200))), page);
        assert_eq!(avoid(page, None), page);
        // A big tile in the middle: no piece keeps half, so the page stays whole.
        assert_eq!(avoid(page, Some(Rect::new(-900, 300, 750, 700))), page);
    }
}
