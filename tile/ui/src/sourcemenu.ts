// The music card's source menu: Auto first, then each live player with what it is playing.
// A cyan dot marks the current pick. Drawn in the page, under the label that opened it.
import * as A from './actions';
import { h } from './dom';
import type { NowPlaying } from './types';

let open: HTMLElement | null = null;
let watch = 0;
const close = () => { clearInterval(watch); open?.remove(); open = null; document.removeEventListener('mousedown', outside, true); document.removeEventListener('keydown', onKey, true); };
const outside = (e: Event) => { if (open && !open.contains(e.target as Node)) close(); };
const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };

/** The pick shown in the menu: Auto, or the one player chosen by hand. */
export const pickOf = (n: NowPlaying | null) => (n?.pick && n.pick !== 'auto' ? n.pick : 'auto');

export function openSourceMenu(anchor: HTMLElement, n: NowPlaying | null) {
  close();
  const pick = pickOf(n);
  const item = (label: string, sub: string, on: boolean, run: () => void) => h('button', { class: 'src-item', attrs: { type: 'button', role: 'menuitemradio', 'aria-checked': String(on) }, on: { click: () => { close(); run(); } } },
    h('i', { class: on ? 'dot on' : 'dot' }), h('span', { class: 'l', text: label }), h('span', { class: 'd', text: sub }));
  const live = n?.sources ?? [];
  const entries = [
    item('Auto', 'most recent', pick === 'auto', () => void A.pickSource('auto')),
    ...live.map((s) => item(s.label, s.title, pick === s.id, () => void A.pickSource(s.id === 'browser' ? 'youtube' : 'spotify'))),
  ];
  const menu = h('div', { class: 'src-menu', attrs: { role: 'menu' } }, ...entries);
  const r = anchor.getBoundingClientRect();
  menu.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - 244))}px`;
  menu.style.top = `${r.bottom + 2}px`;
  document.body.append(menu);
  open = menu;
  watch = window.setInterval(() => { if (!anchor.isConnected) close(); }, 400); // the layout changed under it
  document.addEventListener('mousedown', outside, true);
  document.addEventListener('keydown', onKey, true);
}
