// @vitest-environment jsdom
// The settings page against a stand-in Jarvis that uses the real schema (src/schema.json).
import { beforeAll, describe, expect, it, vi } from 'vitest';
import schemaJson from '../src/schema.json';
import type { SettingItem } from '../src/types';

const SCHEMA = schemaJson.schema as SettingItem[];
const values: Record<string, unknown> = Object.fromEntries(SCHEMA.map((i) => [i.key, 'default' in i ? i.default : i.type === 'map' ? {} : false]));
values['wake.threshold'] = 0.35;
values['voicemeeter.mic'] = 'Strip[0]';
const tile: Record<string, unknown> = { layout: 'full', screen: null, notice_screen: null, alerts_on: 'screen2', pause_when: 'never', fullscreen_scope: 'same_monitor', always_on_top: true, remember_position: true };
const sent: Array<[string, unknown]> = [];
let restarts = 0;
let pending: string[] = [];

beforeAll(() => {
  const invoke = vi.fn(async (cmd: string, args?: { name?: string; args?: { key: string; value: unknown }; key?: string; value?: unknown }) => {
    if (cmd === 'tile_settings') return { ...tile };
    if (cmd === 'set_tile_setting') { sent.push([`tile:${args!.key}`, args!.value]); tile[args!.key!] = args!.value; return null; }
    if (cmd === 'screens') return [{ name: 'D1', label: 'Screen 1 (1920x1080)', primary: true }, { name: 'D2', label: 'Screen 2 (1050x1680)', primary: false }];
    if (cmd === 'bus_request') {
      const a = args!.args!;
      if (args!.name === 'get_settings') return { values: { ...values }, schema: SCHEMA, groups: schemaJson.groups, pending_restart: pending, can_restart: true };
      if (args!.name === 'set_setting') {
        if (a.key === 'wake.threshold' && Number(a.value) > 0.9) throw 'Wake sensitivity must be between 0.1 and 0.9';
        sent.push([a.key, a.value]);
        const restart = !!SCHEMA.find((s) => s.key === a.key)?.restart && JSON.stringify(values[a.key]) !== JSON.stringify(a.value);
        values[a.key] = a.value;
        return { ok: true, restart };
      }
      if (args!.name === 'restart_jarvis') { restarts++; return { ok: true }; }
    }
    return null;
  });
  (window as unknown as { __TAURI__: unknown }).__TAURI__ = { core: { invoke }, event: { listen: vi.fn(async () => () => {}) } };
  try { localStorage.clear(); } catch { /* none */ }
});

async function view() {
  const { SettingsView } = await import('../src/settingsview');
  const v = new SettingsView(null as never);
  document.body.replaceChildren(v.el);
  await v.load();
  const rows = () => [...v.el.querySelectorAll<HTMLElement>('.frow')].filter((r) => !r.hidden && !r.closest('[hidden]'));
  const keys = () => rows().map((r) => r.dataset.key);
  const search = (q: string) => { const s = v.el.querySelector<HTMLInputElement>('.ssearch')!; s.value = q; s.dispatchEvent(new Event('input')); };
  const tick = () => new Promise((r) => setTimeout(r, 0));
  return { v, rows, keys, search, tick };
}

describe('settings page', () => {
  it('opens on General with the tile page second and every page in the list', async () => {
    const { v, keys } = await view();
    const pages = [...v.el.querySelectorAll<HTMLElement>('.snav')].map((b) => b.dataset.group);
    expect(pages.slice(0, 2)).toEqual(['General', 'Tile']);
    expect(pages).toEqual(expect.arrayContaining(schemaJson.groups));
    expect(keys()).toEqual(['user.name', 'startup.logon', 'tile.enabled', 'web.enabled', 'web.daily_cap', 'history.enabled']); // the rest are advanced
    expect(v.el.querySelector('.stitle')!.textContent).toBe('General');
  });

  it('switches pages and hides advanced settings until asked', async () => {
    const { v, keys } = await view();
    v.goTo('Wake word');
    expect(keys()).toContain('wake.threshold');
    expect(keys()).not.toContain('wake.peak_frames');
    const adv = [...v.el.querySelectorAll<HTMLButtonElement>('.chip')].find((b) => b.textContent === 'Show advanced')!;
    adv.click();
    expect(keys()).toContain('wake.peak_frames');
    adv.click();
  });

  it('search finds settings on every page, best match first, and highlights the words', async () => {
    const { v, keys, search } = await view();
    search('microphone');
    expect(keys()[0]).toBe('audio.input_device');
    search('volume');
    expect(keys()).toEqual(expect.arrayContaining(['replies.volume', 'spotify.music_volume']));
    search('timeout'); // a search word, not in the label
    expect(keys()).toContain('record.start_timeout_s');
    search('pause when'); // a tile setting
    expect(keys()).toContain('pause_when');
    search('peak frames'); // advanced, still found
    expect(keys()).toEqual(['wake.peak_frames']);
    search('turn the music down'); // little words dropped
    expect(keys()).toContain('spotify.music_volume');
    search('mic');
    const marks = [...v.el.querySelectorAll('.frow:not([hidden]) .flabel mark')].map((m) => m.textContent?.toLowerCase());
    expect(marks.length).toBeGreaterThan(0);
    expect(marks.every((m) => m === 'mic')).toBe(true);
    search('zzzz');
    expect(keys()).toEqual([]);
    expect(v.el.querySelector('.sempty')!.textContent).toContain('Nothing matches');
    search('');
    expect(v.el.querySelector('.flabel mark')).toBeNull();
  });

  it('lists changed settings and resets one with undo', async () => {
    const { v, keys, tick } = await view();
    const chg = [...v.el.querySelectorAll<HTMLButtonElement>('.chip')].find((b) => b.textContent === 'Changed')!;
    chg.click();
    expect(keys()).toEqual(['wake.threshold']);
    const row = v.el.querySelector<HTMLElement>('.frow[data-key="wake.threshold"]')!;
    expect(row.classList.contains('changed')).toBe(true);
    row.querySelector<HTMLButtonElement>('.reset')!.click();
    await tick(); await tick();
    expect(sent.at(-1)).toEqual(['wake.threshold', 0.5]);
    expect(row.querySelector('input')!.value).toBe('0.5');
    expect(row.classList.contains('changed')).toBe(false);
    expect(keys()).toEqual([]);
    expect(v.el.querySelector('.restartbar')!.hasAttribute('hidden')).toBe(false); // threshold needs a restart
    row.querySelector<HTMLButtonElement>('.undo')!.click();
    await tick(); await tick();
    expect(sent.at(-1)).toEqual(['wake.threshold', 0.35]);
    expect(row.querySelector('input')!.value).toBe('0.35');
    chg.click();
  });

  it('shows server errors next to the field and restarts Jarvis from the bar', async () => {
    const { v, tick } = await view();
    v.goTo('Wake word');
    const inp = v.el.querySelector<HTMLInputElement>('.frow[data-key="wake.threshold"] input')!;
    inp.value = '0.8'; inp.dispatchEvent(new Event('change'));
    await tick(); await tick();
    expect(sent.at(-1)).toEqual(['wake.threshold', 0.8]);
    inp.value = '5'; inp.dispatchEvent(new Event('input'));
    expect(v.el.querySelector('.frow[data-key="wake.threshold"] .fstat')!.textContent).toMatch(/0.9 or less/);
    const bar = v.el.querySelector<HTMLElement>('.restartbar')!;
    expect(bar.hidden).toBe(false);
    expect(bar.textContent).toContain('Wake sensitivity');
    bar.querySelector<HTMLButtonElement>('.pbtn')!.click();
    await tick();
    expect(restarts).toBe(1);
  });

  it('tile settings go to the shell, screens come from the shell', async () => {
    const { v, tick } = await view();
    v.goTo('Tile');
    const sel = v.el.querySelector<HTMLSelectElement>('.frow[data-key="screen"] select')!;
    expect([...sel.options].map((o) => o.textContent)).toEqual(['Automatic', 'Screen 1 (1920x1080) (main)', 'Screen 2 (1050x1680)']);
    sel.value = 'D2'; sel.dispatchEvent(new Event('change'));
    await tick(); await tick();
    expect(sent.at(-1)).toEqual(['tile:screen', 'D2']);
    const never = v.el.querySelector<HTMLButtonElement>('.frow[data-key="pause_when"] .segb[data-v="never"]')!;
    expect(never.getAttribute('aria-pressed')).toBe('true');
  });

  it('list with fixed entries uses toggles', async () => {
    const { v, tick } = await view();
    v.goTo('Audio mixer');
    const music = v.el.querySelector<HTMLButtonElement>('.frow[data-key="ducking.targets"] .segb[data-v="music"]')!;
    music.click();
    await tick(); await tick();
    expect(sent.at(-1)).toEqual(['ducking.targets', ['pc_audio', 'music']]);
  });

  it('a long list of choices is a drop-down with search', async () => {
    const item = SCHEMA.find((i) => i.key === 'discord.friends')!;
    item.item_choices = ['Freya', 'Tintaro', 'AmericanSalad', 'Kyle', 'Sam', 'Bo', 'Alex'];
    values['discord.friends'] = ['Freya'];
    const { v, tick } = await view();
    v.goTo('Discord');
    const row = v.el.querySelector<HTMLElement>('.frow[data-key="discord.friends"]')!;
    const btn = row.querySelector<HTMLButtonElement>('.msbtn')!;
    const panel = row.querySelector<HTMLElement>('.mspanel')!;
    expect(btn.textContent).toBe('Freya');
    expect(panel.hidden).toBe(true);
    btn.click();
    expect(panel.hidden).toBe(false);
    const search = row.querySelector<HTMLInputElement>('.mssearch')!;
    search.value = 'ty'; search.dispatchEvent(new Event('input'));
    expect([...row.querySelectorAll('.msopt')].map((o) => o.textContent)).toEqual([]);
    search.value = 'k'; search.dispatchEvent(new Event('input'));
    row.querySelector<HTMLButtonElement>('.msopt[data-v="Kyle"]')!.click();
    await tick(); await tick();
    expect(sent.at(-1)).toEqual(['discord.friends', ['Freya', 'Kyle']]);
    expect(btn.textContent).toBe('Freya, Kyle');
    // In the page (where clicks reach document), ticking keeps the drop-down open for the next tick.
    document.body.append(v.el);
    row.querySelector<HTMLButtonElement>('.msopt[data-v="Kyle"]')!.click();
    await tick(); await tick();
    expect(panel.hidden).toBe(false);
    expect(sent.at(-1)).toEqual(['discord.friends', ['Freya']]);
    document.body.click();
    expect(panel.hidden).toBe(true);
    v.el.remove();
    delete item.item_choices;
  });

  it('a settings update from Jarvis keeps unsaved list edits', async () => {
    const { v } = await view();
    v.goTo('Speech recognition');
    const ta = v.el.querySelector<HTMLTextAreaElement>('.frow[data-key="stt.vocabulary"] textarea')!;
    ta.value = 'Valheim'; ta.dispatchEvent(new Event('input'));
    const st = { settingsRev: 1, settingsValues: { ...values, 'stt.vocabulary': ['Other'], 'wake.threshold': 0.4 }, pendingRestart: null } as never;
    v.refresh(st);
    expect(ta.value).toBe('Valheim');
    v.goTo('Wake word');
    expect(v.el.querySelector<HTMLInputElement>('.frow[data-key="wake.threshold"] input')!.value).toBe('0.4');
  });
});
