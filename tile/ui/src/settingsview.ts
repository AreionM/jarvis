// Settings, drawn from a schema: Jarvis's own (get_settings) and the tile's (tile_settings).
// One form builder for all types; each field checks what you typed, sends it, and shows the answer
// right next to it.
import type { App } from './app';
import { h, setText } from './dom';
import { request } from './bridge';
import { bySection, choiceValues, hotkeyFromKeys, hotkeyLabel, TILE_SCHEMA, validate } from './settings';
import * as A from './actions';
import type { AppState } from './state';
import type { SettingItem, SettingsPayload } from './types';

interface Field {
  item: SettingItem;
  backend: 'jarvis' | 'tile';
  el: HTMLElement;
  /** Show a value from the server (skipped while the user is editing). */
  show(v: unknown): void;
  isEditing(): boolean;
}

export class SettingsView {
  el: HTMLElement;
  private fields = new Map<string, Field>();
  private loaded = false;
  private msg = h('div', { class: 'smsg', attrs: { role: 'status', 'aria-live': 'polite' } });

  constructor(_app: App) {
    this.el = h('div', { class: 'settings' });
  }

  async load(): Promise<void> {
    this.el.replaceChildren(h('div', { class: 'smsg', text: 'Loading settings…' }));
    let payload: SettingsPayload | null = null;
    let tile: Record<string, unknown> = {};
    try { tile = await A.tileSettings(); } catch { /* the tile settings stay out */ }
    let err = '';
    try { payload = await request<SettingsPayload>('get_settings'); } catch (e) { err = e instanceof Error ? e.message : 'Could not read the settings.'; }
    this.fields.clear();
    const kids: HTMLElement[] = [];
    // Tile settings first (they work without Jarvis).
    const screens = Array.isArray(tile.screens) ? (tile.screens as string[]) : [];
    const tileSchema = TILE_SCHEMA.map((i) => (i.key === 'screen' ? { ...i, type: (screens.length ? 'choice' : 'text') as SettingItem['type'], choices: screens } : i));
    if (Object.keys(tile).length) kids.push(...this.build(tileSchema, tile, 'tile'));
    if (err) kids.push(h('div', { class: 'smsg err', text: `${err} Jarvis settings need Jarvis running.` }));
    else if (payload) kids.push(...this.build(payload.schema, payload.values, 'jarvis'));
    this.loaded = true;
    this.el.replaceChildren(this.msg, ...kids);
  }

  refresh(s: AppState): void {
    if (!this.loaded) return;
    for (const f of this.fields.values()) {
      if (f.backend !== 'jarvis') continue;
      if (f.isEditing()) continue;
      if (s.settingsValues && f.item.key in s.settingsValues) f.show(s.settingsValues[f.item.key]);
    }
  }

  private build(schema: SettingItem[], values: Record<string, unknown>, backend: 'jarvis' | 'tile'): HTMLElement[] {
    const out: HTMLElement[] = [];
    const sections = bySection(schema);
    for (const sec of sections) {
      const body = h('div', { class: 'ssec' }, h('h2', { class: 'shead', text: `${backend === 'tile' && sec.section !== 'Tile' ? 'TILE // ' : ''}${sec.section.toUpperCase()}` }));
      for (const item of sec.items) {
        const f = this.field(item, backend, values[item.key]);
        this.fields.set(`${backend}:${item.key}`, f);
        body.append(f.el);
      }
      out.push(body);
    }
    return out;
  }

  private field(item: SettingItem, backend: 'jarvis' | 'tile', initial: unknown): Field {
    const status = h('div', { class: 'fstat', attrs: { role: 'status', 'aria-live': 'polite' } });
    const id = `f-${backend}-${item.key}`.replace(/[^a-z0-9_-]/gi, '-');
    let restartNeeded = false;
    const tag = h('span', { class: 'rtag', text: 'APPLIES AFTER RESTART' });
    tag.hidden = !item.restart;
    let clear = 0;
    const say = (text: string, kind: 'ok' | 'err' | '') => {
      clearTimeout(clear);
      status.className = `fstat ${kind}`;
      setText(status, text);
      if (kind === 'ok') clear = window.setTimeout(() => { if (!restartNeeded) setText(status, ''); else setText(status, 'Saved. Applies after you restart Jarvis.'); }, 2200);
    };
    const commit = async (raw: unknown): Promise<boolean> => {
      const c = validate(item, raw);
      if (!c.ok) { say(c.error, 'err'); return false; }
      try {
        let restart = !!item.restart;
        if (backend === 'jarvis') {
          const r = await request<{ ok?: boolean; restart?: boolean } | undefined>('set_setting', { key: item.key, value: c.value });
          restart = !!(r && r.restart) || !!item.restart;
        } else {
          await A.setTileSetting(item.key, c.value);
        }
        restartNeeded = restart;
        tag.hidden = !restart;
        say(restart ? 'Saved. Applies after you restart Jarvis.' : 'Saved.', 'ok');
        return true;
      } catch (e) {
        say(e instanceof Error ? e.message : 'That did not work.', 'err');
        return false;
      }
    };

    const ctl = this.control(item, id, initial, commit, (t) => say(t, 'err'), () => say('', ''));
    const label = h('label', { class: 'flabel', text: item.label, attrs: { for: id } });
    const help = h('div', { class: 'fhelp', text: item.help, attrs: { id: `${id}-help` } });
    ctl.input.setAttribute('aria-describedby', `${id}-help ${id}-stat`);
    status.id = `${id}-stat`;
    const row = h('div', { class: 'frow', attrs: { 'data-type': item.type } }, h('div', { class: 'fhead' }, label, tag), help, ctl.el, status);
    return { item, backend, el: row, show: ctl.show, isEditing: () => row.contains(document.activeElement) };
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
        if (item.type === 'choice' && opts.length > 0 && opts.length <= 6) {
          const wrap = h('div', { class: 'seg', attrs: { role: 'group', id, 'aria-label': item.label } });
          const btns = opts.map((o) => h('button', { class: 'segb', text: o.label, attrs: { type: 'button', 'data-v': o.value }, on: { click: async () => {
            const prev = cur;
            show(o.value);
            if (!(await commit(o.value))) show(prev);
          } } }));
          let cur = String(initial ?? '');
          const show = (v: unknown) => { cur = String(v ?? ''); for (const b of btns) b.setAttribute('aria-pressed', String(b.dataset.v === cur)); };
          wrap.append(...btns);
          show(initial);
          return { el: wrap, input: btns[0], show };
        }
        const sel = h('select', { class: 'field', attrs: { id } });
        for (const o of opts) sel.append(h('option', { text: o.label, attrs: { value: o.value } }));
        const show = (v: unknown) => { sel.value = String(v ?? ''); };
        show(initial);
        let prev = sel.value;
        sel.addEventListener('change', async () => { if (!(await commit(sel.value))) sel.value = prev; else prev = sel.value; });
        return { el: sel, input: sel, show };
      }
      case 'int':
      case 'float':
      case 'text': {
        const inp = h('input', { class: 'field', attrs: { id, type: 'text', inputmode: item.type === 'text' ? 'text' : 'decimal', spellcheck: 'false', autocomplete: 'off' } });
        const show = (v: unknown) => { inp.value = v == null ? '' : String(v); };
        show(initial);
        const range = item.min != null || item.max != null ? h('div', { class: 'frange', text: `${item.min ?? ''} to ${item.max ?? ''}` }) : null;
        inp.addEventListener('input', () => { const c = validate(item, inp.value); if (!c.ok) fail(c.error); else clearMsg(); });
        inp.addEventListener('change', () => void commit(inp.value));
        inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') void commit(inp.value); });
        return { el: h('div', { class: 'num' }, inp, range), input: inp, show };
      }
      case 'hotkey': {
        const b = h('button', { class: 'field hotkey', attrs: { type: 'button', id } });
        let cur = String(initial ?? '');
        let capturing = false;
        const show = (v: unknown) => { cur = String(v ?? ''); b.textContent = capturing ? 'Press the keys…  (Esc to cancel)' : hotkeyLabel(cur); };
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
        return { el: b, input: b, show };
      }
      case 'list': {
        const ta = h('textarea', { class: 'field area', attrs: { id, rows: 3, spellcheck: 'false', 'aria-label': `${item.label}, one per line` } });
        const save = h('button', { class: 'pbtn', text: 'Save', attrs: { type: 'button' } });
        save.hidden = true;
        const show = (v: unknown) => { ta.value = Array.isArray(v) ? v.join('\n') : ''; save.hidden = true; };
        show(initial);
        ta.addEventListener('input', () => { save.hidden = false; const c = validate(item, ta.value); if (!c.ok) fail(c.error); else clearMsg(); });
        save.addEventListener('click', async () => { if (await commit(ta.value)) save.hidden = true; });
        return { el: h('div', { class: 'listc' }, ta, save), input: ta, show };
      }
      case 'map': {
        const rowsEl = h('div', { class: 'maprows' });
        const save = h('button', { class: 'pbtn', text: 'Save', attrs: { type: 'button' } });
        const add = h('button', { class: 'pbtn ghost', text: 'Add row', attrs: { type: 'button' } });
        const first = h('input', { class: 'field', attrs: { id, type: 'text', 'aria-label': `${item.label}: first name`, spellcheck: 'false' } });
        let dirty = false;
        const mark = () => { dirty = true; save.hidden = false; };
        const pair = (k = '', v = '', input?: HTMLInputElement) => {
          const a = input ?? h('input', { class: 'field', attrs: { type: 'text', 'aria-label': 'name', spellcheck: 'false' } });
          a.value = k;
          const b = h('input', { class: 'field', attrs: { type: 'text', 'aria-label': 'value', spellcheck: 'false' } });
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
          dirty = false; save.hidden = true;
        };
        show(initial);
        add.addEventListener('click', () => { const r = pair(); rowsEl.append(r); (r.querySelector('input') as HTMLInputElement).focus(); });
        save.addEventListener('click', async () => { if (await commit(raw())) { dirty = false; save.hidden = true; } });
        void dirty;
        return { el: h('div', { class: 'mapc' }, rowsEl, h('div', { class: 'mapacts' }, add, save)), input: first, show };
      }
    }
  }
}
