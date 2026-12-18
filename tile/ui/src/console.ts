// The pop-out console: All / Commands / Timings, a typed command box, and the settings tab.
import { App } from './app';
import { h, setText } from './dom';
import { VList } from './vlist';
import { hhmmss, routeLabel, type Row } from './log';
import type { ConsoleLine, AppState } from './state';
import { viewState, wordFor } from './state';
import { typed } from './actions';
import { SettingsView } from './settingsview';

type Tab = 'all' | 'commands' | 'timings' | 'settings';
const TABS: Array<[Tab, string]> = [['all', 'ALL'], ['commands', 'COMMANDS'], ['timings', 'TIMINGS'], ['settings', 'SETTINGS']];
const LINE_H = 21;

export async function startConsole(root: HTMLElement): Promise<App> {
  const app = new App(false);
  await app.start();
  let tab: Tab = (location.hash.slice(1) as Tab) || 'all';
  if (!TABS.some(([k]) => k === tab)) tab = 'all';

  const status = h('div', { class: 'cstate' });
  const tablist = h('div', { class: 'tabs', attrs: { role: 'tablist' } });
  const tabBtns = new Map<Tab, HTMLButtonElement>();
  for (const [k, label] of TABS) {
    const b = h('button', { class: 'tab', text: label, attrs: { type: 'button', role: 'tab', id: `tab-${k}` }, on: { click: () => select(k) } });
    b.addEventListener('keydown', (e) => {
      const i = TABS.findIndex(([x]) => x === tab);
      const j = e.key === 'ArrowRight' ? (i + 1) % TABS.length : e.key === 'ArrowLeft' ? (i - 1 + TABS.length) % TABS.length : -1;
      if (j >= 0) { select(TABS[j][0]); tabBtns.get(TABS[j][0])?.focus(); e.preventDefault(); }
    });
    tabBtns.set(k, b);
    tablist.append(b);
  }
  tablist.append(h('div', { class: 'sp' }), status);

  const lines = new VList<ConsoleLine>(LINE_H, (n, l) => {
    n.className = 'vrow line';
    n.replaceChildren(h('span', { class: 'ts', text: hhmmss(l.ts) }), h('span', { class: `kind ${l.kind}`, text: l.kind }), h('span', { class: 'msg', text: l.msg }));
  }, 'Everything Jarvis did, newest first');
  const cmds = new VList<Row>(LINE_H * 2, (n, r) => {
    n.className = 'vrow cmd' + (r.ok ? '' : ' failed');
    n.replaceChildren(
      h('span', { class: 'ts', text: hhmmss(r.ts) }),
      h('span', { class: 'cm' }, h('span', { class: 'said', text: r.said ? `“${r.said}”` : '(reply)' }), h('span', { class: 'did', text: r.did })),
      h('span', { class: 'rt', text: routeLabel(r.route, r.seconds) }));
  }, 'Commands, newest first');
  const timings = new VList<Row>(LINE_H, (n, r) => {
    const secs = r.seconds ?? 0;
    const bar = h('i'); bar.style.transform = `scaleX(${Math.min(1, secs / 8).toFixed(3)})`;
    n.className = 'vrow tim' + (secs > 4 ? ' slow' : '');
    n.replaceChildren(h('span', { class: 'ts', text: hhmmss(r.ts) }), h('span', { class: 'msg', text: r.said || r.did }), h('span', { class: 'rt', text: r.route || '—' }), h('span', { class: 'sec', text: r.seconds == null ? '—' : `${secs.toFixed(1)} s` }), h('span', { class: 'meter' }, bar));
  }, 'Command timings, newest first');
  cmds.onNearEnd = timings.onNearEnd = () => void app.loadMore();

  const summary = h('div', { class: 'tsum' });
  const settings = new SettingsView(app);
  const body = h('div', { class: 'cbody', attrs: { role: 'tabpanel' } });

  const input = h('input', { class: 'field cmdin', attrs: { id: 'cmd', placeholder: 'play my liked songs', autocomplete: 'off', spellcheck: 'false' } });
  const result = h('div', { class: 'cres', attrs: { role: 'status', 'aria-live': 'polite' } });
  const hist: string[] = [];
  let hi = -1;
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowUp' && hist.length) { hi = Math.min(hist.length - 1, hi + 1); input.value = hist[hi]; e.preventDefault(); }
    else if (e.key === 'ArrowDown') { hi = Math.max(-1, hi - 1); input.value = hi < 0 ? '' : hist[hi]; e.preventDefault(); }
  });
  const form = h('form', { class: 'cinput', on: { submit: async (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    hist.unshift(text); hi = -1; input.value = '';
    setText(result, 'Sending…');
    try { await typed(text); setText(result, ''); } catch (err) { setText(result, err instanceof Error ? err.message : 'That did not work.'); }
  } } }, h('label', { class: 'kicker', text: 'TYPE A COMMAND', attrs: { for: 'cmd' } }), input, result);

  const el = h('div', { class: 'console' }, h('div', { class: 'chead' }, h('div', { class: 'brand', text: 'JARVIS // CONSOLE' })), tablist, body, form);
  root.replaceChildren(el);

  function select(t: Tab): void {
    tab = t;
    history.replaceState(null, '', `#${t}`);
    for (const [k, b] of tabBtns) { b.setAttribute('aria-selected', String(k === t)); b.tabIndex = k === t ? 0 : -1; b.classList.toggle('on', k === t); }
    body.setAttribute('aria-labelledby', `tab-${t}`);
    form.hidden = t === 'settings';
    body.replaceChildren(...(t === 'all' ? [lines.el] : t === 'commands' ? [cmds.el] : t === 'timings' ? [summary, timings.el] : [settings.el]));
    paint(app.store.state);
    if (t === 'settings') void settings.load();
  }

  let lastSig = '';
  function paint(s: AppState): void {
    const v = viewState(s);
    setText(status, `${wordFor(s).toUpperCase()}${v === 'offline' ? '' : ''}`);
    status.dataset.state = v;
    if (tab === 'all') lines.set(s.lines, `a${s.lines.length}:${s.lines[0]?.ts}:${s.lines[0]?.msg}`);
    if (tab === 'commands') cmds.set(s.rows, `c${s.rows.length}:${s.rows[0]?.key}:${s.rows[0]?.did}`);
    if (tab === 'timings') {
      const timed = s.rows.filter((r) => r.seconds != null);
      timings.set(timed, `t${timed.length}:${timed[0]?.key}`);
      const avg = (rt: (r: Row) => boolean) => { const x = timed.filter(rt); return x.length ? (x.reduce((a, r) => a + (r.seconds ?? 0), 0) / x.length).toFixed(1) + ' s' : '—'; };
      setText(summary, `FAST PATH AVG ${avg((r) => r.route === 'fast')}  ·  CLAUDE AVG ${avg((r) => r.route === 'claude')}  ·  ${timed.length} COMMANDS`);
    }
    if (tab === 'settings' && s.settingsRev) settings.refresh(s);
    lastSig = String(s.linkUp);
  }
  void lastSig;
  app.store.subscribe(paint);
  select(tab);
  return app;
}
