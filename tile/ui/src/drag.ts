// Dragging the tile to a screen edge docks it as a banner. The shell draws the outline;
// the UI says which edge the pointer is near.
export const DOCK_ZONE_PX = 24;

export function edgeFor(pointerScreenY: number, screenTop: number, screenH: number, zone = DOCK_ZONE_PX): 'top' | 'bottom' | null {
  if (pointerScreenY <= screenTop + zone) return 'top';
  if (pointerScreenY >= screenTop + screenH - zone) return 'bottom';
  return null;
}
