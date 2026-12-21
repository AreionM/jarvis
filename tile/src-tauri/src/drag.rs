//! Drag-to-dock as a small state machine, fed by cursor samples.
//!
//! The app samples the cursor every ~50 ms while a drag is on (Windows'
//! own move loop does the moving). When the cursor comes within
//! `DOCK_THRESHOLD` of a monitor's screen edge (not a seam between screens), a preview is shown;
//! releasing there docks the tile (banner or side strip) on that monitor.

use crate::geometry::{dock_edge, Edge, Monitor};
use std::time::Duration;

/// How often the cursor is sampled during a drag.
pub const SAMPLE_EVERY: Duration = Duration::from_millis(50);
/// Give up on a drag that never ends (lost mouse-up).
pub const MAX_DRAG: Duration = Duration::from_secs(60);
/// Without a button state (non-Windows), a still cursor this long ends the drag.
pub const STILL_ENDS_DRAG: Duration = Duration::from_millis(400);

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Dock {
    pub monitor: usize,
    pub edge: Edge,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum DragStep {
    /// Nothing changed.
    None,
    /// Show (Some) or clear (None) the dock preview.
    Preview(Option<Dock>),
}

pub struct DragTracker {
    monitors: Vec<Monitor>,
    current: Option<Dock>,
    /// A preview the UI asked for (`dock_preview` command); used when the
    /// cursor isn't near an edge, e.g. a keyboard-driven move.
    forced: Option<Edge>,
}

impl DragTracker {
    pub fn new(monitors: Vec<Monitor>) -> Self {
        Self {
            monitors,
            current: None,
            forced: None,
        }
    }

    /// A new cursor sample (physical pixels).
    pub fn sample(&mut self, cursor: (i32, i32)) -> DragStep {
        let next = dock_edge(&self.monitors, cursor).map(|(monitor, edge)| Dock { monitor, edge });
        if next == self.current {
            DragStep::None
        } else {
            self.current = next.clone();
            DragStep::Preview(next)
        }
    }

    pub fn force(&mut self, edge: Option<Edge>) {
        self.forced = edge;
    }

    /// The button was released: dock here, or `None` to stay floating.
    /// `fallback_monitor` is the tile's monitor, used for a forced edge.
    pub fn release(self, fallback_monitor: Option<usize>) -> Option<Dock> {
        self.current.or_else(|| {
            let edge = self.forced?;
            Some(Dock {
                monitor: fallback_monitor?,
                edge,
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::tests::two;

    #[test]
    fn preview_appears_changes_and_clears() {
        let mut d = DragTracker::new(two());
        assert_eq!(d.sample((500, 500)), DragStep::None);
        assert_eq!(
            d.sample((500, 10)),
            DragStep::Preview(Some(Dock {
                monitor: 0,
                edge: Edge::Top
            }))
        );
        assert_eq!(d.sample((520, 5)), DragStep::None);
        assert_eq!(
            d.sample((3000, 1050)),
            DragStep::Preview(Some(Dock {
                monitor: 1,
                edge: Edge::Bottom
            }))
        );
        assert_eq!(d.sample((3000, 500)), DragStep::Preview(None));
        assert_eq!(d.release(Some(0)), None);
    }

    #[test]
    fn release_on_edge_docks() {
        let mut d = DragTracker::new(two());
        d.sample((3000, 2));
        assert_eq!(
            d.release(Some(0)),
            Some(Dock {
                monitor: 1,
                edge: Edge::Top
            })
        );
    }

    #[test]
    fn forced_preview_uses_tile_monitor() {
        let mut d = DragTracker::new(two());
        d.force(Some(Edge::Bottom));
        assert_eq!(
            d.release(Some(1)),
            Some(Dock {
                monitor: 1,
                edge: Edge::Bottom
            })
        );
        let mut d = DragTracker::new(two());
        d.force(Some(Edge::Bottom));
        assert_eq!(d.release(None), None);
    }
}
