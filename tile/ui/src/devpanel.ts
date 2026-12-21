// Development only (never in the production build): switch layout and state, fire sample events.
import type { MockCtl } from './mock';
import { h } from './dom';
import { LAYOUTS, VIEW_STATES, type NoticeLevel } from './types';

export function mountDevPanel(ctl: MockCtl): void {
  const sel = <T extends string>(label: string, opts: readonly T[], get: () => T, set: (v: T) => void) => {
    const s = h('select', { attrs: { 'aria-label': label } }, ...opts.map((o) => h('option', { text: o, attrs: { value: o } })));
    s.value = get();
    s.addEventListener('change', () => set(s.value as T));
    return h('label', {}, label, s);
  };
  const btn = (t: string, f: () => void) => h('button', { text: t, attrs: { type: 'button' }, on: { click: f } });
  const levels: NoticeLevel[] = ['done', 'spotify', 'quiet', 'confirm', 'steam', 'error'];
  const panel = h('details', { class: 'devpanel' },
    h('summary', { text: 'DEV' }),
    sel('layout', LAYOUTS, () => ctl.state().layout, (v) => ctl.setLayout(v)),
    sel('state', VIEW_STATES, () => ctl.state().view, (v) => ctl.setView(v)),
    h('div', { class: 'dp-row' }, ...levels.map((l) => btn(l, () => ctl.notice({ level: l, title: l === 'confirm' ? 'Close Discord?' : `Sample ${l} notice`, text: l === 'confirm' ? 'Say yes or no' : undefined, sticky: l === 'confirm' || l === 'error' })))),
    h('div', { class: 'dp-row' },
      btn('command', () => ctl.command(`test ${Date.now() % 1000}`)), btn('quiet reply', () => ctl.command('what is the weather', true)),
      btn('music on', () => ctl.nowPlaying(true)), btn('music off', () => ctl.nowPlaying(false)),
      btn('game on', () => ctl.game(true)), btn('game off', () => ctl.game(false))),
    h('div', { class: 'dp-row' }, btn('dock top', () => ctl.dockPreview('top')), btn('dock bottom', () => ctl.dockPreview('bottom')), btn('dock left', () => ctl.dockPreview('left')), btn('dock right', () => ctl.dockPreview('right')), btn('dock off', () => ctl.dockPreview(null))));
  document.body.append(panel);
}
