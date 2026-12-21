// Dragging the tile to a screen edge docks it: a banner along the top or bottom, a strip down a side.
// The shell draws the outline; the UI says which edge the pointer is near.
export const DOCK_ZONE_PX = 24;
export type DockEdge = 'top' | 'bottom' | 'left' | 'right';

/** Top and bottom win in a corner. Without a horizontal position only the top and bottom are offered. */
export function edgeFor(pointerScreenY: number, screenTop: number, screenH: number, zone = DOCK_ZONE_PX,
  side?: { x: number; left: number; width: number }): DockEdge | null {
  if (pointerScreenY <= screenTop + zone) return 'top';
  if (pointerScreenY >= screenTop + screenH - zone) return 'bottom';
  if (side) {
    if (side.x <= side.left + zone) return 'left';
    if (side.x >= side.left + side.width - zone) return 'right';
  }
  return null;
}
