// Right-click menu. In the app, a native Windows menu is used when the shell allows it (it can
// extend past a tiny window); otherwise, and in the mock, a menu drawn in the page.
import type { App } from './app';
import * as A from './actions';
import { h } from './dom';
import { LAYOUTS, type Layout } from './types';

export const LAYOUT_NAMES: Record<Layout, string> = {
  full: 'Full tile', compact: 'Compact', banner_top: 'Banner at top', banner_bottom: 'Banner at bottom', side_left: 'Dock on the left', side_right: 'Dock on the right', pill: 'Pill', mini_pill: 'Mini pill',
};

interface Entry { label: string; run?: () => void; checked?: boolean; radio?: boolean; sub?: Entry[]; sep?: boolean }

function entries(app: App, topOn: boolean, toggleTop: () => Promise<void>): Entry[] {
  const s = app.store.state;
  const muted = s.jarvis.state === 'muted';
  return [
    { label: 'Layout', sub: LAYOUTS.map((l) => ({ label: LAYOUT_NAMES[l], radio: true, checked: l === s.layout, run: () => void A.setLayout(l) })) },
    ...(A.stepTarget(s.layout, 1) ? [{ label: `Larger: ${A.FORM_NAMES[A.stepTarget(s.layout, 1)!]}`, run: () => void A.stepLayout(s.layout, 1) }] : []),
    ...(A.stepTarget(s.layout, -1) ? [{ label: `Smaller: ${A.FORM_NAMES[A.stepTarget(s.layout, -1)!]}`, run: () => void A.stepLayout(s.layout, -1) }] : []),
    { label: 'Always on top', checked: topOn, run: () => void toggleTop() },
    { label: 'Open console', run: () => void A.openConsole() },
    { label: muted ? 'Listen again' : 'Mute listening', run: () => void A.muteListening(!muted) },
    { label: '', sep: true },
    { label: 'Settings…', run: () => void A.openConsole('settings') },
    { label: 'Hide tile', run: () => void A.hideTile() },
  ];
}

interface TauriMenu { menu?: { Menu: { new: (o: unknown) => Promise<{ popup: () => Promise<void>; close?: () => Promise<void> }> } } }

async function nativeMenu(list: Entry[]): Promise<boolean> {
  const t = (window as unknown as { __TAURI__?: TauriMenu }).__TAURI__;
  if (!t?.menu?.Menu) return false;
  const conv = (e: Entry): unknown =>
    e.sep ? { item: 'Separator' }
      : e.sub ? { text: e.label, items: e.sub.map(conv) }
      : { text: (e.checked ? '✓ ' : '') + e.label, action: e.run };
  try {
    const m = await t.menu.Menu.new({ items: list.map(conv) });
    await m.popup();
    // Each menu holds shell resources and callback channels: free them once the chosen
    // item's action has had time to arrive (it comes as a separate event after popup()).
    window.setTimeout(() => { void m.close?.().catch(() => undefined); }, 3000);
    return true;
  } catch { return false; }
}

export async function openMenu(x: number, y: number, app: App, topOn: boolean, toggleTop: () => Promise<void>): Promise<void> {
  closeMenu();
  const list = entries(app, topOn, toggleTop);
  if (!app.bridge.mock && (await nativeMenu(list))) return;
  const menu = h('div', { class: 'menu', attrs: { role: 'menu', 'aria-label': 'Tile menu' } });
  const items: HTMLElement[] = [];
  const done = () => closeMenu(true);
  for (const e of list) {
    if (e.sep) { menu.append(h('hr', { attrs: { role: 'separator' } })); continue; }
    if (e.sub) {
      const sub = h('div', { class: 'sub', attrs: { role: 'menu' }, } );
      sub.hidden = true;
      for (const c of e.sub) {
        const b = h('button', { attrs: { type: 'button', role: 'menuitemradio', 'aria-checked': String(!!c.checked) }, text: c.label, on: { click: () => { c.run?.(); done(); } } });
        sub.append(b);
      }
      const host = h('div', { class: 'host' });
      const b = h('button', { attrs: { type: 'button', role: 'menuitem', 'aria-haspopup': 'menu', 'aria-expanded': 'false' } }, e.label, h('span', { class: 'arrow', text: '▸' }));
      const open = (v: boolean | string) => { sub.hidden = !v; b.setAttribute('aria-expanded', String(!!v)); };
      b.addEventListener('click', () => open(!!sub.hidden));
      host.addEventListener('mouseenter', () => open(true));
      host.addEventListener('mouseleave', () => open(false));
      host.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowRight') { open(true); (sub.firstElementChild as HTMLElement | null)?.focus(); ev.preventDefault(); }
        if (ev.key === 'ArrowLeft') { open(false); b.focus(); ev.preventDefault(); ev.stopPropagation(); }
      });
      host.append(b, sub);
      menu.append(host);
      items.push(b);
      continue;
    }
    const b = h('button', { attrs: { type: 'button', role: e.checked !== undefined ? 'menuitemcheckbox' : 'menuitem', 'aria-checked': e.checked !== undefined ? String(e.checked) : undefined }, text: e.label, on: { click: () => { e.run?.(); done(); } } });
    menu.append(b);
    items.push(b);
  }
  document.body.append(menu);
  const r = menu.getBoundingClientRect();
  const left = Math.max(0, Math.min(x, innerWidth - r.width - 2));
  const top = Math.max(0, Math.min(y, innerHeight - r.height - 2));
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  if (left + r.width * 2 > innerWidth) menu.classList.add('flip');
  items[0]?.focus();
  menu.addEventListener('keydown', (ev) => {
    const all = [...menu.querySelectorAll<HTMLElement>(':scope > button, :scope > .host > button')];
    const i = all.indexOf(document.activeElement as HTMLElement);
    if (ev.key === 'ArrowDown') { all[(i + 1) % all.length]?.focus(); ev.preventDefault(); }
    else if (ev.key === 'ArrowUp') { all[(i - 1 + all.length) % all.length]?.focus(); ev.preventDefault(); }
    else if (ev.key === 'Tab') { done(); }
  });
  // Everything that should dismiss the menu. All listeners are removed together in closeMenu, so a
  // click inside the menu (e.g. on "Layout") can never use up the one that handles clicks outside.
  const dismiss = () => closeMenu();
  const outside = (ev: Event) => { if (!menu.contains(ev.target as Node)) dismiss(); };
  const esc = (ev: KeyboardEvent) => { if (ev.key === 'Escape') { closeMenu(true); ev.preventDefault(); } };
  const hidden = () => { if (document.hidden) dismiss(); };
  const unsub = app.store.subscribe((s, prev) => { if (s.layout !== prev.layout) dismiss(); });
  window.addEventListener('pointerdown', outside, true);
  window.addEventListener('mousedown', outside, true);
  window.addEventListener('blur', dismiss);
  window.addEventListener('resize', dismiss);
  window.addEventListener('keydown', esc, true);
  document.addEventListener('visibilitychange', hidden);
  teardown = () => {
    window.removeEventListener('pointerdown', outside, true);
    window.removeEventListener('mousedown', outside, true);
    window.removeEventListener('blur', dismiss);
    window.removeEventListener('resize', dismiss);
    window.removeEventListener('keydown', esc, true);
    document.removeEventListener('visibilitychange', hidden);
    unsub();
  };
}

let lastFocus: Element | null = null;
let teardown: (() => void) | null = null;
export function closeMenu(refocus = false): void {
  teardown?.();
  teardown = null;
  const m = document.querySelector('.menu');
  if (!m) return;
  m.remove();
  if (refocus && lastFocus instanceof HTMLElement) lastFocus.focus();
}
document.addEventListener('contextmenu', () => { lastFocus = document.activeElement; }, true);
