// Invisible grips along every edge and corner: pressing one hands the resize to Windows
// (`start_resize` in the shell), so it is smooth, uses the real resize cursors and snaps (the shell adds the
// magnetic sizes and the limits). The tile's own look does not change. Not shown for a docked banner.
import type { App } from './app';
import { startResize } from './actions';

type Dir = 'North' | 'South' | 'East' | 'West' | 'NorthEast' | 'NorthWest' | 'SouthEast' | 'SouthWest';
const GRIPS: Array<{ dir: Dir; cls: string; cursor: string }> = [
  { dir: 'North', cls: 'n', cursor: 'ns-resize' }, { dir: 'South', cls: 's', cursor: 'ns-resize' },
  { dir: 'East', cls: 'e', cursor: 'ew-resize' }, { dir: 'West', cls: 'w', cursor: 'ew-resize' },
  { dir: 'NorthEast', cls: 'ne', cursor: 'nesw-resize' }, { dir: 'SouthWest', cls: 'sw', cursor: 'nesw-resize' },
  { dir: 'NorthWest', cls: 'nw', cursor: 'nwse-resize' }, { dir: 'SouthEast', cls: 'se', cursor: 'nwse-resize' },
];

export function mountResizeGrips(app: App): void {
  if (app.bridge.mock) return;
  const root = document.createElement('div');
  root.className = 'grips';
  for (const g of GRIPS) {
    const el = document.createElement('div');
    el.className = `grip ${g.cls}`;
    el.style.cursor = g.cursor;
    el.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      void startResize(g.dir);
    });
    root.append(el);
  }
  document.body.append(root);
  const sync = (layout: string) => { root.hidden = layout.startsWith('banner') || layout.startsWith('side'); };
  sync(app.store.state.layout);
  app.store.subscribe((s, prev) => { if (s.layout !== prev.layout) sync(s.layout); });
}
