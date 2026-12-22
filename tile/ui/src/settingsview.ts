// Settings, drawn from a schema: Jarvis's own (get_settings) and the tile's (tile_settings).
//
// Layout: a search bar on top, the pages on the left (General, Tile, Wake word, ...), the chosen
// page's settings on the right. Typing in search shows matching settings from every page at once,
// with the matched words highlighted. "Show advanced" reveals the fine-tuning settings (search
// always finds them), "Changed" lists everything that differs from the default, and each changed
// setting has a Reset with Undo. Settings that only apply after a restart collect in a bar with a
// "Restart Jarvis" button.
//
// Every field row is built once per load and then only shown or hidden, so a half-typed value
// survives a search or a page switch. One form builder covers all types; each field checks what
// you typed, sends it, and shows the answer right next to it.
import type { App } from './app';
import { errorText, h, icon, setHidden, setText } from './dom';
import { getBridge, request } from './bridge';
import {
  byGroup, choiceValues, highlightParts, hotkeyFromKeys, hotkeyLabel, isDefault, matchScore, screenChoices, shownValue,
  terms, TILE_GROUP, TILE_SCHEMA, validate,
} from './settings';
import * as A from './actions';
import type { AppState } from './state';
import type { SettingItem, SettingsPayload } from './types';

type Backend = 'jarvis' | 'tile';

interface Field {
  item: SettingItem;
  backend: Backend;
  row: HTMLElement;
  labelEl: HTMLElement;
  helpEl: HTMLElement;
  /** The value as saved (what "changed" and Reset compare with). */
  value: unknown;
  /** Show a value from the server (skipped while the user is editing). */
  show(v: unknown): void;
  /** Focused, or holding edits not saved yet (a list or map with Save showing). */
  isEditing(): boolean;
}

interface GroupView { name: string; block: HTMLElement; head: HTMLElement; sections: Array<{ el: HTMLElement; fields: Field[] }>; nav: HTMLButtonElement; navCount: HTMLElement; navDot: HTMLElement }

/** One line under each page's title: what lives there. */
const BLURB: Record<string, string> = {
  General: 'Your name, starting Jarvis, web lookups and question history.',
  Tile: 'How the tile looks, where it sits, and where alerts pop up.',
  'Wake word': 'When Jarvis wakes up, and how sure it must be that you said its name.',
  Listening: 'Your microphone, how long Jarvis listens, and follow-up questions.',
  'Speech recognition': 'How Jarvis turns what you say into words.',
  Voice: 'How much Jarvis says, and the voice it says it in.',
  Hotkeys: 'Keys that work everywhere, even inside a game.',
  Music: 'Spotify and music playing in a browser.',
  'Apps and games': 'What Jarvis may open and close, nicknames, and the PC readout.',
  'Audio mixer': 'Turning other sound down while you talk, and which mixer channels are which.',
  Discord: 'Keeping your commands off a call, the link to the Discord app, call alerts and nicknames.',
  Briefing: 'The daily briefing: when it’s offered, weather, news and the page.',
};

/** Hints for the two boxes of a row in a name -> value list, so an empty row says what goes where. */
const MAP_HINTS: Record<string, [string, string]> = {
  'spotify.playlists': ['Name you say', 'Share link or id'],
  'apps.programs': ['Name you say', 'Program'],
  'apps.nicknames': ['Nickname', 'App'],
  'apps.processes': ['App', 'Program to close'],
  'games.aliases': ['Nickname', 'Game'],
  'discord.nicknames': ['Nickname', 'Discord name'],
};

const LS_ADV = 'jarvis.settings.advanced';
const LS_PAGE = 'jarvis.settings.page';
const store = {
  get(k: string): string | null { try { return localStorage.getItem(k); } catch { return null; } },
  set(k: string, v: string): void { try { localStorage.setItem(k, v); } catch { /* private mode: not remembered */ } },
};

/** A list with more allowed entries than this becomes a drop-down with search instead of toggle chips. */
const MANY_CHOICES = 6;

export class SettingsView {
  el: HTMLElement;
  private fields: Field[] = [];
  private groups = new Map<string, GroupView>();
  private loaded = false;
  private page = store.get(LS_PAGE) || 'General';
  private showAdvanced = store.get(LS_ADV) === '1';
  private changedOnly = false;
  private pending = new Set<string>();
  private canRestart = false;
  private jarvisUp = false;
  private loadSeq = 0;
  private lastRev = -1;

  private search = h('input', { class: 'field ssearch', attrs: { type: 'search', placeholder: 'Search settings', 'aria-label': 'Search settings', spellcheck: 'false', autocomplete: 'off', id: 'settings-search' } });
  private advBtn = h('button', { class: 'chip', text: 'Show advanced', attrs: { type: 'button', 'aria-pressed': 'false' } });
  private chgBtn = h('button', { class: 'chip', text: 'Changed', attrs: { type: 'button', 'aria-pressed': 'false', title: 'Only settings that differ from the default' } });
  private rail = h('nav', { class: 'srail', attrs: { 'aria-label': 'Settings pages' } });
  private pane = h('div', { class: 'spane', attrs: { tabindex: '-1' } });
  private title = h('h1', { class: 'stitle' });
  private blurb = h('div', { class: 'sblurb' });
  private empty = h('div', { class: 'sempty', attrs: { role: 'status' } });
  private msg = h('div', { class: 'smsg', attrs: { role: 'status', 'aria-live': 'polite' } });
  private count = h('div', { class: 'scount', attrs: { 'aria-live': 'polite' } });
  private restartText = h('span', { class: 'rbtext' });
  private restartBtn = h('button', { class: 'pbtn', text: 'Restart Jarvis', attrs: { type: 'button' } });
  private restartBar = h('div', { class: 'restartbar', attrs: { role: 'status' } }, this.restartText, this.restartBtn);
  private body = h('div', { class: 'sbody' }, this.rail, this.pane);

  constructor(_app: App) {
    const bar = h('div', { class: 'stop' }, h('div', { class: 'ssw' }, this.search, withClass(icon('search', 16), 'sicon'), h('kbd', { class: 'skbd', text: 'Ctrl F', attrs: { 'aria-hidden': 'true' } })), this.chgBtn, this.advBtn);
    this.restartBar.hidden = true;
    this.el = h('div', { class: 'settings' }, bar, this.restartBar, this.body);
    this.search.addEventListener('input', () => this.apply());
    this.search.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.search.value) { this.search.value = ''; this.apply(); e.stopPropagation(); }
      else if (e.key === 'Enter') { this.firstVisible()?.focus(); }
      else if (e.key === 'ArrowDown') { this.rail.querySelector<HTMLButtonElement>('.snav:not([hidden])')?.focus(); e.preventDefault(); }
    });
    this.advBtn.addEventListener('click', () => { this.showAdvanced = !this.showAdvanced; store.set(LS_ADV, this.showAdvanced ? '1' : '0'); this.apply(); });
    this.chgBtn.addEventListener('click', () => { this.changedOnly = !this.changedOnly; this.apply(); });
    this.restartBtn.addEventListener('click', () => void this.restart());
    this.rail.addEventListener('keydown', (e) => {
      const btns = [...this.rail.querySelectorAll<HTMLButtonElement>('.snav:not([hidden])')];
      const i = btns.indexOf(document.activeElement as HTMLButtonElement);
      const next = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? i - 1 : NaN;
      if (Number.isNaN(next)) return;
      e.preventDefault();
      if (next < 0) { this.search.focus(); return; }
      btns[Math.min(next, btns.length - 1)]?.focus();
    });
    document.addEventListener('keydown', (e) => {
      if (!this.el.isConnected) return;
      const inField = (document.activeElement as HTMLElement | null)?.closest('.frow, input, textarea, select');
      if ((e.ctrlKey && !e.altKey && e.key.toLowerCase() === 'f') || (e.key === '/' && !inField)) {
        if (document.activeElement?.classList.contains('hotkey')) return; // capturing a hotkey
        e.preventDefault();
        this.search.focus();
        this.search.select();
      }
    });
  }

  async load(): Promise<void> {
    const seq = ++this.loadSeq;
    this.pane.replaceChildren(h('div', { class: 'smsg', text: 'Loading settings…' }));
    let payload: SettingsPayload | null = null;
    let tile: Record<string, unknown> = {};
    let screens: Array<{ name: string; label?: string; primary?: boolean }> = [];
    try { tile = await A.tileSettings(); } catch { /* the tile settings stay out */ }
    try { screens = await (await getBridge()).invoke<typeof screens>('screens'); } catch { /* no picker: shown as automatic only */ }
    let err = '';
    try { payload = await request<SettingsPayload>('get_settings'); } catch (e) { err = e instanceof Error ? e.message : 'Could not read the settings.'; }
    if (seq !== this.loadSeq) return; // a newer load started meanwhile
    this.fields = [];
    this.groups.clear();
    this.jarvisUp = !!payload;
    this.canRestart = !!payload?.can_restart;
    this.pending = new Set(payload?.pending_restart ?? []);

    const tileSchema = TILE_SCHEMA.map((i) => (i.key === 'screen' || i.key === 'notice_screen' ? { ...i, choices: screenChoices(Array.isArray(screens) ? screens : [], true) } : i));
    const tileVals: Record<string, unknown> = { ...tile, screen: tile.screen ?? '', notice_screen: tile.notice_screen ?? '' };
    const items: Array<{ item: SettingItem; backend: Backend; value: unknown }> = [];
    if (Object.keys(tile).length) for (const it of tileSchema) items.push({ item: it, backend: 'tile', value: tileVals[it.key] });
    if (payload) for (const it of payload.schema) items.push({ item: it, backend: 'jarvis', value: payload.values[it.key] });

    // Page order: General first, then the tile's page, then Jarvis's own order.
    const order = [...(payload?.groups ?? [])];
    const gi = order.indexOf('General');
    order.splice(gi >= 0 ? gi + 1 : 0, 0, TILE_GROUP);
    const pages = byGroup(items.map((x) => x.item), order);
    const byItem = new Map(items.map((x) => [x.item, x]));
    const blocks: HTMLElement[] = [];
    this.rail.replaceChildren();
    for (const pg of pages) {
      const head = h('h2', { class: 'ghead', text: pg.group.toUpperCase() });
      const block = h('section', { class: 'gblock', attrs: { 'aria-label': pg.group } }, head);
      const sections: GroupView['sections'] = [];
      let cur: { el: HTMLElement; fields: Field[]; name: string } | null = null;
      for (const it of pg.items) {
        if (!cur || cur.name !== it.section) {
          // A section named like its page needs no second heading.
          const head = it.section === pg.group ? null : h('h3', { class: 'shead', text: it.section.toUpperCase() });
          const sec = h('div', { class: 'ssec' + (head ? '' : ' plain') }, head);
          cur = { el: sec, fields: [], name: it.section };
          sections.push(cur);
          block.append(sec);
        }
        const src = byItem.get(it)!;
        const f = this.field(src.item, src.backend, src.value);
        this.fields.push(f);
        cur.fields.push(f);
        cur.el.append(f.row);
      }
      const navCount = h('span', { class: 'ncount' });
      const navDot = h('span', { class: 'ndot', attrs: { title: 'Has changed settings' } });
      const nav = h('button', { class: 'snav', attrs: { type: 'button', 'data-group': pg.group } }, h('span', { class: 'nname', text: pg.group }), navDot, navCount);
      nav.addEventListener('click', () => this.goTo(pg.group));
      this.rail.append(nav);
      this.groups.set(pg.group, { name: pg.group, block, head, sections, nav, navCount, navDot });
      blocks.push(block);
    }
    if (!this.groups.has(this.page)) this.page = pages[0]?.group ?? 'General';
    const notes: HTMLElement[] = [];
    if (err) notes.push(h('div', { class: 'smsg err', text: `${err} Jarvis’s own settings need Jarvis running; the tile’s are below.` }));
    this.pane.replaceChildren(this.msg, ...notes, h('div', { class: 'phead' }, this.title, this.count), this.blurb, ...blocks, this.empty);
    this.loaded = true;
    this.apply();
  }

  refresh(s: AppState): void {
    if (!this.loaded || s.settingsRev === this.lastRev) return; // only when Jarvis sent new settings
    this.lastRev = s.settingsRev;
    for (const f of this.fields) {
      if (f.backend !== 'jarvis' || f.isEditing()) continue;
      if (s.settingsValues && f.item.key in s.settingsValues) { f.value = s.settingsValues[f.item.key]; f.show(f.value); }
    }
    if (s.pendingRestart) this.pending = new Set(s.pendingRestart);
    this.apply();
  }

  /** Open a page (or, while searching or listing changes, scroll to its part of the list). */
  goTo(group: string): void {
    const g = this.groups.get(group);
    if (!g) return;
    if (this.crossPage()) { g.block.scrollIntoView({ block: 'start' }); return; }
    this.page = group;
    store.set(LS_PAGE, group);
    this.apply();
    this.pane.scrollTop = 0;
  }

  private crossPage(): boolean {
    return this.changedOnly || terms(this.search.value).length > 0;
  }

  private changed(f: Field): boolean {
    return !isDefault(f.item, f.value);
  }

  /** Show and hide rows, pages, counts and highlights for the current search and filters. */
  private apply(): void {
    if (!this.loaded) return;
    const words = terms(this.search.value);
    const cross = this.crossPage();
    this.advBtn.setAttribute('aria-pressed', String(this.showAdvanced));
    this.chgBtn.setAttribute('aria-pressed', String(this.changedOnly));
    this.el.classList.toggle('searching', cross);
    let shown = 0;
    let hiddenAdvanced = 0;
    // While searching, the best matches come first: CSS `order` sorts rows, sections and pages
    // by score without moving any nodes (so focus and half-typed values stay put).
    const rank = (el: HTMLElement, score: number) => { el.style.order = words.length && score ? String(-score) : ''; };
    for (const g of this.groups.values()) {
      let inGroup = 0;
      let changedHere = 0;
      let bestG = 0;
      for (const sec of g.sections) {
        let inSec = 0;
        let bestS = 0;
        for (const f of sec.fields) {
          const changed = this.changed(f);
          if (changed) changedHere++;
          f.row.classList.toggle('changed', changed);
          let vis: boolean;
          if (cross) {
            const score = words.length ? matchScore(f.item, words) : 0;
            vis = (!words.length || score > 0) && (!this.changedOnly || changed);
            rank(f.row, vis ? score : 0);
            if (vis) bestS = Math.max(bestS, score);
          } else {
            rank(f.row, 0);
            vis = g.name === this.page && (this.showAdvanced || !f.item.advanced || changed);
            if (g.name === this.page && !vis) hiddenAdvanced++;
          }
          setHidden(f.row, !vis);
          paint(f.labelEl, f.item.label, vis && words.length ? words : []);
          paint(f.helpEl, f.item.help, vis && words.length ? words : []);
          if (vis) inSec++;
        }
        setHidden(sec.el, inSec === 0);
        rank(sec.el, bestS);
        bestG = Math.max(bestG, bestS);
        inGroup += inSec;
      }
      setHidden(g.block, inGroup === 0);
      rank(g.block, bestG);
      setHidden(g.head, !cross);
      shown += inGroup;
      g.nav.setAttribute('aria-current', String(!cross && g.name === this.page));
      g.nav.classList.toggle('none', cross && inGroup === 0);
      setText(g.navCount, cross && inGroup ? String(inGroup) : '');
      setHidden(g.navDot, changedHere === 0);
    }
    if (cross) {
      const what = this.changedOnly ? (words.length ? 'changed settings match' : 'settings differ from the default') : 'settings match';
      setText(this.title, words.length ? `“${this.search.value.trim()}”` : 'Changed settings');
      setText(this.count, `${shown} ${shown === 1 ? what.replace('settings', 'setting').replace('differ', 'differs').replace(' match', ' matches') : what}`);
      setText(this.blurb, '');
    } else {
      setText(this.title, this.page);
      setText(this.count, hiddenAdvanced ? `${hiddenAdvanced} advanced hidden` : '');
      setText(this.blurb, BLURB[this.page] ?? '');
    }
    setHidden(this.blurb, !this.blurb.textContent);
    if (shown === 0) {
      setText(this.empty, this.changedOnly && !words.length ? 'Everything is at its default.'
        : words.length ? `Nothing matches “${this.search.value.trim()}”. Try a simpler word, like “mic”, “volume” or “voice”.` : 'Nothing here.');
    } else setText(this.empty, '');
    setHidden(this.empty, shown > 0);
    this.paintRestart();
  }

  private paintRestart(): void {
    const keys = [...this.pending];
    if (!keys.length || !this.jarvisUp) { this.restartBar.hidden = true; return; }
    const names = keys.map((k) => this.fields.find((f) => f.backend === 'jarvis' && f.item.key === k)?.item.label ?? k);
    const list = names.length > 3 ? `${names.slice(0, 3).join(', ')} and ${names.length - 3} more` : names.join(', ');
    setText(this.restartText, `${names.length === 1 ? 'One change waits' : `${names.length} changes wait`} for a restart: ${list}.${this.canRestart ? '' : ' Quit Jarvis from the tray icon and start it again to apply.'}`);
    this.restartBtn.hidden = !this.canRestart;
    this.restartBar.hidden = false;
  }

  private async restart(): Promise<void> {
    this.restartBtn.disabled = true;
    setText(this.restartText, 'Restarting Jarvis… the tile comes back in a few seconds.');
    try {
      await request('restart_jarvis');
    } catch (e) {
      this.restartBtn.disabled = false;
      setText(this.restartText, errorText(e));
    }
  }

  private firstVisible(): HTMLElement | null {
    for (const f of this.fields) if (!f.row.hidden && f.row.offsetParent !== null) return f.row.querySelector<HTMLElement>('input, button.switch, .segb, select, textarea, button.hotkey, .chipt');
    return null;
  }

  private field(item: SettingItem, backend: Backend, initial: unknown): Field {
    const status = h('div', { class: 'fstat', attrs: { role: 'status', 'aria-live': 'polite' } });
    const id = `f-${backend}-${item.key}`.replace(/[^a-z0-9_-]/gi, '-');
    const tag = h('span', { class: 'rtag', text: 'AFTER RESTART', attrs: { title: 'Saved straight away, but Jarvis uses it after a restart' } });
    tag.hidden = !(backend === 'jarvis' && item.restart);
    const adv = h('span', { class: 'atag', text: 'ADVANCED' });
    adv.hidden = !item.advanced;
    const hasDefault = 'default' in item;
    const reset = h('button', { class: 'reset', text: 'Reset', attrs: { type: 'button', title: hasDefault ? `Back to the default: ${shownValue(item, item.default)}` : '' } });
    reset.hidden = !hasDefault;
    let clear = 0;
    const say = (text: string, kind: 'ok' | 'err' | '', undo?: () => void) => {
      clearTimeout(clear);
      status.className = `fstat ${kind}`;
      status.replaceChildren(text);
      if (undo) status.append(' ', h('button', { class: 'undo', text: 'Undo', attrs: { type: 'button' }, on: { click: undo } }));
      if (kind === 'ok') clear = window.setTimeout(() => status.replaceChildren(), undo ? 8000 : 2200);
    };
    const f: Field = {
      item, backend, value: initial, row: null!, labelEl: null!, helpEl: null!,
      show: () => undefined, isEditing: () => false,
    };
    const commit = async (raw: unknown, how: 'set' | 'reset' | 'undo' = 'set'): Promise<boolean> => {
      const c = validate(item, raw);
      if (!c.ok) { say(c.error, 'err'); return false; }
      const before = f.value;
      try {
        let restart = false;
        if (backend === 'jarvis') {
          const r = await request<{ ok?: boolean; restart?: boolean } | undefined>('set_setting', { key: item.key, value: c.value });
          restart = r && typeof r.restart === 'boolean' ? r.restart : !!item.restart;
        } else {
          await A.setTileSetting(item.key, c.value);
        }
        f.value = c.value;
        if (restart) this.pending.add(item.key);
        const when = restart ? ' Applies after a restart.' : '';
        if (how === 'reset') {
          ctl.show(c.value);
          say(`Back to the default.${when}`, 'ok', () => { void commit(before, 'undo').then((ok) => { if (ok) ctl.show(before); }); });
        } else say(how === 'undo' ? `Put back.${when}` : `Saved.${when}`, 'ok');
        this.apply();
        return true;
      } catch (e) {
        say(errorText(e), 'err');
        return false;
      }
    };
    reset.addEventListener('click', () => void commit(item.default, 'reset'));

    const ctl = this.control(item, id, initial, (raw) => commit(raw), (t) => say(t, 'err'), () => say('', ''));
    f.show = ctl.show;
    const label = h('label', { class: 'flabel', attrs: { for: id } });
    label.textContent = item.label;
    const help = h('div', { class: 'fhelp', attrs: { id: `${id}-help` } });
    help.textContent = item.help;
    label.id = `${id}-label`;
    const group = ctl.el.getAttribute('role') === 'group' ? ctl.el : null;
    if (group) group.setAttribute('aria-labelledby', label.id); // a label's `for` can't name a group
    (group ?? ctl.input).setAttribute('aria-describedby', `${id}-help ${id}-stat`);
    status.id = `${id}-stat`;
    const mark = h('span', { class: 'cmark', attrs: { 'aria-hidden': 'true' } });
    const row = h('div', { class: 'frow', attrs: { 'data-type': item.type, 'data-key': item.key } },
      h('div', { class: 'fhead' }, mark, label, adv, tag, h('span', { class: 'sp' }), reset), help, ctl.el, status);
    f.row = row;
    f.labelEl = label;
    f.helpEl = help;
    f.isEditing = () => row.contains(document.activeElement) || !!row.querySelector('.pbtn.save:not([hidden])');
    return f;
  }

  /** A list with many allowed entries (servers, people): a drop-down of ticks with a search box. */
  private multiSelect(item: SettingItem, id: string, initial: unknown, commit: (raw: unknown) => Promise<boolean>): { el: HTMLElement; input: HTMLElement; show: (v: unknown) => void } {
    let cur: string[] = Array.isArray(initial) ? initial.map(String) : [];
    const choices = item.item_choices ?? [];
    const btn = h('button', { class: 'field msbtn', attrs: { type: 'button', id, 'aria-haspopup': 'listbox', 'aria-expanded': 'false', 'aria-label': item.label } });
    const search = h('input', { class: 'field mssearch', attrs: { type: 'search', placeholder: 'Search', spellcheck: 'false', 'aria-label': `Search ${item.label}` } });
    const listEl = h('div', { class: 'mslist', attrs: { role: 'listbox', 'aria-multiselectable': 'true' } });
    const panel = h('div', { class: 'mspanel' }, search, listEl);
    panel.hidden = true;
    const wrap = h('div', { class: 'msel' }, btn, panel);
    const summary = () => (cur.length === 0 ? 'None chosen' : cur.length <= 2 ? cur.join(', ') : `${cur.slice(0, 2).join(', ')} and ${cur.length - 2} more`);
    const render = () => {
      const q = search.value.trim().toLowerCase();
      listEl.replaceChildren(...choices.filter((c) => !q || c.toLowerCase().includes(q)).map((c) => {
        const on = cur.includes(c);
        return h('button', { class: 'msopt', text: c, attrs: { type: 'button', role: 'option', 'aria-selected': String(on), 'data-v': c }, on: { click: async () => {
          const prev = cur;
          const next = cur.includes(c) ? cur.filter((x) => x !== c) : [...cur, c];
          show(next);
          if (!(await commit(next))) show(prev);
        } } });
      }));
      if (!listEl.childElementCount) listEl.append(h('div', { class: 'msnone', text: 'No match' }));
    };
    const show = (v: unknown) => { cur = Array.isArray(v) ? v.map(String) : []; btn.textContent = summary(); render(); };
    const close = () => { panel.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
    btn.addEventListener('click', () => {
      panel.hidden = !panel.hidden;
      btn.setAttribute('aria-expanded', String(!panel.hidden));
      if (!panel.hidden) { search.value = ''; render(); search.focus(); }
    });
    search.addEventListener('input', render);
    wrap.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !panel.hidden) { e.stopPropagation(); close(); btn.focus(); } });
    // composedPath, not contains(target): a tick re-renders the list, so the clicked option is already detached.
    document.addEventListener('click', (e) => { if (!panel.hidden && !e.composedPath().includes(wrap)) close(); });
    show(initial);
    return { el: wrap, input: btn, show };
  }

  private control(item: SettingItem, id: string, initial: unknown, commit: (raw: unknown) => Promise<boolean>, fail: (t: string) => void, clearMsg: () => void): { el: HTMLElement; input: HTMLElement; show: (v: unknown) => void } {
    switch (item.type) {
      case 'bool': {
        const b = h('button', { class: 'switch', attrs: { type: 'button', role: 'switch', id, 'aria-checked': String(!!initial) } }, h('span', { class: 'knob' }), h('span', { class: 'sw-t' }));
        const show = (v: unknown) => { b.setAttribute('aria-checked', String(!!v)); b.querySelector('.sw-t')!.textContent = v ? 'ON' : 'OFF'; };
        show(initial);
        b.addEventListener('click', async () => {
          const next = b.getAttribute('aria-checked') !== 'true';
          show(next);
          if (!(await commit(next))) show(!next);
        });
        return { el: b, input: b, show };
      }
      case 'choice':
      case 'device': {
        const opts = choiceValues(item);
        if (item.type === 'choice' && opts.length > 0 && opts.length <= 4 && opts.every((o) => o.label.length <= 26)) {
          const wrap = h('div', { class: 'seg', attrs: { role: 'group', id } });
          let cur = String(initial ?? '');
          const btns = opts.map((o) => h('button', { class: 'segb', text: o.label, attrs: { type: 'button', 'data-v': o.value }, on: { click: async () => {
            const prev = cur;
            show(o.value);
            if (!(await commit(o.value))) show(prev);
          } } }));
          const show = (v: unknown) => { cur = String(v ?? ''); for (const b of btns) b.setAttribute('aria-pressed', String(b.dataset.v === cur)); };
          wrap.append(...btns);
          show(initial);
          return { el: wrap, input: btns[0], show };
        }
        const sel = h('select', { class: 'field', attrs: { id } });
        const fill = (v: string) => {
          const all = [...opts];
          if (v && !all.some((o) => o.value === v)) all.push({ value: v, label: v });
          sel.replaceChildren(...all.map((o) => h('option', { text: o.label, attrs: { value: o.value } })));
        };
        const show = (v: unknown) => { const s = String(v ?? ''); fill(s); sel.value = s; };
        show(initial);
        let prev = sel.value;
        sel.addEventListener('change', async () => { if (!(await commit(sel.value))) sel.value = prev; else prev = sel.value; });
        return { el: sel, input: sel, show };
      }
      case 'int':
      case 'float':
      case 'text': {
        const num = item.type !== 'text';
        const inp = h('input', { class: 'field', attrs: { id, type: 'text', inputmode: num ? 'decimal' : 'text', spellcheck: 'false', autocomplete: 'off', placeholder: item.optional ? 'Not set' : undefined } });
        let saved = '';
        const show = (v: unknown) => { inp.value = v == null ? '' : String(v); saved = inp.value; };
        show(initial);
        const range = num && (item.min != null || item.max != null) ? h('div', { class: 'frange', text: `${item.min ?? ''} to ${item.max ?? ''}` }) : null;
        inp.addEventListener('input', () => { const c = validate(item, inp.value); if (!c.ok) fail(c.error); else clearMsg(); });
        const save = () => { if (inp.value !== saved) void commit(inp.value).then((ok) => { if (ok) saved = inp.value; }); };
        inp.addEventListener('change', save);
        inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(); else if (e.key === 'Escape' && inp.value !== saved) { inp.value = saved; clearMsg(); e.stopPropagation(); } });
        if (num) inp.classList.add('short');
        return { el: h('div', { class: 'num' }, inp, range), input: inp, show };
      }
      case 'hotkey': {
        const b = h('button', { class: 'field hotkey', attrs: { type: 'button', id } });
        const off = h('button', { class: 'pbtn ghost', text: 'Turn off', attrs: { type: 'button', 'aria-label': `Turn off ${item.label}` } });
        let cur = String(initial ?? '');
        let capturing = false;
        const show = (v: unknown) => { cur = String(v ?? ''); b.textContent = capturing ? 'Press the keys…  (Esc to cancel)' : hotkeyLabel(cur); off.hidden = !cur; };
        show(initial);
        b.addEventListener('click', () => { capturing = true; show(cur); });
        b.addEventListener('blur', () => { if (capturing) { capturing = false; show(cur); } });
        b.addEventListener('keydown', async (e) => {
          if (!capturing) return;
          e.preventDefault();
          e.stopPropagation();
          if (e.key === 'Escape') { capturing = false; show(cur); return; }
          const k = hotkeyFromKeys(e);
          if (!k) return;
          const prev = cur;
          capturing = false;
          show(k);
          if (!(await commit(k))) show(prev);
        });
        off.addEventListener('click', async () => {
          const prev = cur;
          show('');
          if (!(await commit(''))) show(prev);
        });
        return { el: h('div', { class: 'hkrow' }, b, off), input: b, show };
      }
      case 'list': {
        if (item.item_choices && (item.item_choices.length > MANY_CHOICES || item.key.startsWith('discord.'))) {
          return this.multiSelect(item, id, initial, commit);
        }
        if (item.item_choices?.length) {
          // A few allowed entries: toggles instead of typing.
          const wrap = h('div', { class: 'seg', attrs: { role: 'group', id } });
          let cur: string[] = Array.isArray(initial) ? initial.map(String) : [];
          const btns = item.item_choices.map((c) => h('button', { class: 'segb chipt', text: c.replace(/_/g, ' '), attrs: { type: 'button', 'data-v': c }, on: { click: async () => {
            const prev = cur;
            const next = cur.includes(c) ? cur.filter((x) => x !== c) : [...cur, c];
            show(next);
            if (!(await commit(next))) show(prev);
          } } }));
          const show = (v: unknown) => { cur = Array.isArray(v) ? v.map(String) : []; for (const b of btns) b.setAttribute('aria-pressed', String(cur.includes(b.dataset.v!))); };
          wrap.append(...btns);
          show(initial);
          return { el: wrap, input: btns[0], show };
        }
        const ta = h('textarea', { class: 'field area', attrs: { id, rows: 3, spellcheck: 'false', 'aria-label': `${item.label}, one per line` } });
        const save = h('button', { class: 'pbtn save', text: 'Save', attrs: { type: 'button' } });
        save.hidden = true;
        const show = (v: unknown) => { ta.value = Array.isArray(v) ? v.join('\n') : ''; ta.rows = Math.min(8, Math.max(2, (Array.isArray(v) ? v.length : 0) + 1)); save.hidden = true; };
        show(initial);
        ta.addEventListener('input', () => { save.hidden = false; const c = validate(item, ta.value); if (!c.ok) fail(c.error); else clearMsg(); });
        save.addEventListener('click', async () => { if (await commit(ta.value)) save.hidden = true; });
        return { el: h('div', { class: 'listc' }, h('div', { class: 'fhint', text: 'One per line' }), ta, save), input: ta, show };
      }
      case 'map': {
        const rowsEl = h('div', { class: 'maprows' });
        const save = h('button', { class: 'pbtn save', text: 'Save', attrs: { type: 'button' } });
        const add = h('button', { class: 'pbtn ghost', text: 'Add row', attrs: { type: 'button' } });
        const first = h('input', { class: 'field', attrs: { id, type: 'text', 'aria-label': `${item.label}: first name`, spellcheck: 'false' } });
        const mark = () => { save.hidden = false; };
        const [hk, hv] = MAP_HINTS[item.key] ?? ['', ''];
        const pair = (k = '', v = '', input?: HTMLInputElement) => {
          const a = input ?? h('input', { class: 'field', attrs: { type: 'text', 'aria-label': hk || 'name', spellcheck: 'false' } });
          a.value = k;
          if (hk) a.placeholder = hk;
          const b = h('input', { class: 'field', attrs: { type: 'text', 'aria-label': hv || 'value', spellcheck: 'false', ...(hv ? { placeholder: hv } : {}) } });
          b.value = v;
          const rm = h('button', { class: 'btn small', text: '×', attrs: { type: 'button', 'aria-label': 'Remove this row' }, on: { click: () => { r.remove(); mark(); check(); } } });
          const r = h('div', { class: 'maprow' }, a, h('span', { class: 'arrow', text: '→' }), b, rm);
          a.addEventListener('input', () => { mark(); check(); }); b.addEventListener('input', () => { mark(); check(); });
          return r;
        };
        const raw = (): Array<[string, string]> => [...rowsEl.children].map((r) => { const i = r.querySelectorAll('input'); return [i[0].value, i[1].value] as [string, string]; });
        const check = () => { const c = validate(item, raw()); if (!c.ok) fail(c.error); else clearMsg(); };
        const show = (v: unknown) => {
          rowsEl.replaceChildren(...Object.entries((v ?? {}) as Record<string, string>).map(([k, x], i) => pair(k, String(x), i === 0 ? first : undefined)));
          if (!rowsEl.children.length) rowsEl.append(pair('', '', first));
          save.hidden = true;
        };
        show(initial);
        add.addEventListener('click', () => { const r = pair(); rowsEl.append(r); (r.querySelector('input') as HTMLInputElement).focus(); });
        save.addEventListener('click', async () => { if (await commit(raw())) save.hidden = true; });
        return { el: h('div', { class: 'mapc' }, rowsEl, h('div', { class: 'mapacts' }, add, save)), input: first, show };
      }
    }
  }
}

/** Label or help text with the searched words highlighted (text nodes only, never HTML). */
function paint(el: HTMLElement, text: string, words: string[]): void {
  const key = words.join(' ');
  if (el.dataset.hl === key) return;
  el.dataset.hl = key;
  if (!words.length) { el.textContent = text; return; }
  el.replaceChildren(...highlightParts(text, words).map((p) => (p.hit ? h('mark', { text: p.text }) : document.createTextNode(p.text))));
}

function withClass<T extends Element>(el: T, cls: string): T {
  el.classList.add(cls);
  return el;
}
