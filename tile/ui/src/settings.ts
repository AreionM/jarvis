// Settings: checking what the user typed before it is sent, and a few helpers for the form.
// Jarvis checks again with the typed config; this is only so the mistake is shown right next to the field.
import type { SettingItem } from './types';

export type Checked = { ok: true; value: unknown } | { ok: false; error: string };

const MODS = ['ctrl', 'alt', 'shift', 'cmd'];

export function choiceValues(item: SettingItem): Array<{ value: string; label: string }> {
  return (item.choices ?? []).map((c) => (typeof c === 'string' ? { value: c, label: c } : c));
}

/** "<ctrl>+<alt>+m" -> "Ctrl + Alt + M" */
export function hotkeyLabel(v: string): string {
  if (!v) return 'Not set';
  return v.split('+').map((p) => {
    const k = p.replace(/[<>]/g, '');
    return k.length === 1 ? k.toUpperCase() : k.charAt(0).toUpperCase() + k.slice(1);
  }).join(' + ');
}

export function parseHotkey(v: string): { mods: string[]; key: string } | null {
  const parts = v.split('+').map((p) => p.trim()).filter(Boolean);
  if (!parts.length) return null;
  const mods: string[] = [];
  let key = '';
  for (const p of parts) {
    const m = /^<(.+)>$/.exec(p);
    if (m && MODS.includes(m[1])) mods.push(m[1]);
    else if (key === '') key = p.replace(/^<(.+)>$/, '$1');
    else return null;
  }
  return key ? { mods, key } : null;
}

/** Build "<ctrl>+<alt>+j" from a keyboard event's parts. Returns null while only modifiers are held. */
export function hotkeyFromKeys(e: { ctrlKey: boolean; altKey: boolean; shiftKey: boolean; metaKey: boolean; key: string }): string | null {
  const k = e.key;
  if (['Control', 'Alt', 'Shift', 'Meta', 'Dead', 'Unidentified'].includes(k)) return null;
  const mods = [e.ctrlKey && 'ctrl', e.altKey && 'alt', e.shiftKey && 'shift', e.metaKey && 'cmd'].filter(Boolean) as string[];
  const key = k.length === 1 ? k.toLowerCase() : k.toLowerCase().replace('arrow', '').replace(' ', 'space');
  const named = key.length > 1;
  return [...mods.map((m) => `<${m}>`), named ? `<${key}>` : key].join('+');
}

export function validate(item: SettingItem, raw: unknown): Checked {
  switch (item.type) {
    case 'bool':
      return { ok: true, value: !!raw };
    case 'int':
    case 'float': {
      const s = String(raw ?? '').trim().replace(',', '.');
      if (s === '') return { ok: false, error: 'Type a number.' };
      if (!/^-?\d+(\.\d+)?$/.test(s)) return { ok: false, error: 'That is not a number.' };
      const n = Number(s);
      if (item.type === 'int' && !Number.isInteger(n)) return { ok: false, error: 'Use a whole number.' };
      if (item.min != null && n < item.min) return { ok: false, error: `Must be ${item.min} or more.` };
      if (item.max != null && n > item.max) return { ok: false, error: `Must be ${item.max} or less.` };
      return { ok: true, value: n };
    }
    case 'choice':
    case 'device': {
      const v = String(raw ?? '');
      const all = choiceValues(item);
      if (all.length && !all.some((c) => c.value === v)) return { ok: false, error: 'Pick one from the list.' };
      return { ok: true, value: v };
    }
    case 'text': {
      const v = String(raw ?? '').trim();
      if (v.length > 500) return { ok: false, error: 'That is too long.' };
      return { ok: true, value: v };
    }
    case 'hotkey': {
      const v = String(raw ?? '').trim();
      if (v === '') return { ok: true, value: '' }; // turns the hotkey off
      const p = parseHotkey(v);
      if (!p) return { ok: false, error: 'Press the keys you want.' };
      if (!p.mods.length) return { ok: false, error: 'Add Ctrl, Alt or Shift so normal typing is not caught.' };
      return { ok: true, value: v };
    }
    case 'list': {
      const arr = Array.isArray(raw) ? raw : String(raw ?? '').split('\n');
      const items = arr.map((x) => String(x).trim()).filter(Boolean);
      const dup = items.find((x, i) => items.findIndex((y) => y.toLowerCase() === x.toLowerCase()) !== i);
      if (dup) return { ok: false, error: `“${dup}” is in the list twice.` };
      return { ok: true, value: items };
    }
    case 'map': {
      const pairs: Array<[string, string]> = Array.isArray(raw) ? (raw as Array<[string, string]>) : Object.entries((raw ?? {}) as Record<string, string>);
      const out: Record<string, string> = {};
      for (const [k0, v0] of pairs) {
        const k = String(k0).trim();
        const v = String(v0).trim();
        if (!k && !v) continue;
        if (!k) return { ok: false, error: 'Every row needs a name on the left.' };
        if (!v) return { ok: false, error: `“${k}” needs a value on the right.` };
        if (Object.keys(out).some((x) => x.toLowerCase() === k.toLowerCase())) return { ok: false, error: `“${k}” is there twice.` };
        out[k] = v;
      }
      return { ok: true, value: out };
    }
  }
}

/** Group schema items by section, keeping the order the schema gave. */
export function bySection(schema: SettingItem[]): Array<{ section: string; items: SettingItem[] }> {
  const out: Array<{ section: string; items: SettingItem[] }> = [];
  for (const it of schema) {
    let g = out.find((x) => x.section === it.section);
    if (!g) out.push((g = { section: it.section, items: [] }));
    g.items.push(it);
  }
  return out;
}

/** The page an item is on. Jarvis versions before the revamp sent only a section. */
export const groupOf = (it: SettingItem): string => it.group || it.section;

/** Pages in order: `order` first (Jarvis's list), then any others as the schema meets them. */
export function byGroup(schema: SettingItem[], order: string[] = []): Array<{ group: string; items: SettingItem[] }> {
  const out = new Map<string, SettingItem[]>();
  for (const g of order) out.set(g, []);
  for (const it of schema) {
    const g = groupOf(it);
    if (!out.has(g)) out.set(g, []);
    out.get(g)!.push(it);
  }
  return [...out].filter(([, items]) => items.length).map(([group, items]) => ({ group, items }));
}

// ---- search ----

/** Lower case, accents and punctuation gone, so "Wake-word" finds "wake word" and "café" finds "cafe". */
export function fold(text: string): string {
  return text.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9+.%]+/g, ' ').trim();
}

/** The words of a search. Very common little words are dropped so "turn the music down" still finds things. */
const STOP = new Set(['the', 'a', 'an', 'to', 'of', 'my', 'i', 'is', 'and', 'or', 'for', 'in', 'on', 'it', 'how', 'do', 'what', 'when', 'jarvis']);
export function terms(query: string): string[] {
  const words = fold(query).split(' ').filter(Boolean);
  const kept = words.filter((w) => !STOP.has(w));
  return kept.length ? kept : words;
}

const startsWord = (hay: string, t: string) => hay.startsWith(t) || hay.includes(' ' + t);

/**
 * How well an item matches the search words: 0 means it doesn't (every word must be found
 * somewhere). Higher is better: a word at the start of a word in the label counts most, then the
 * label anywhere, the search words, the section and page names, choice names, the help text, and
 * last the setting's key (so "end_silence" finds it too).
 */
export function matchScore(it: SettingItem, words: string[]): number {
  if (!words.length) return 0;
  const label = fold(it.label);
  const keys = fold((it.keywords ?? []).join(' '));
  const place = fold(`${it.section} ${groupOf(it)}`);
  const choices = fold(choiceValues(it).map((c) => `${c.label} ${c.value}`).join(' '));
  const help = fold(it.help);
  const key = fold(it.key.replace(/[._]/g, ' '));
  let score = 0;
  for (const t of words) {
    let best = 0;
    if (startsWord(label, t)) best = 10;
    else if (label.includes(t)) best = 7;
    if (best < 6 && startsWord(keys, t)) best = 6;
    if (best < 5 && startsWord(place, t)) best = 5;
    if (best < 4 && startsWord(choices, t)) best = 4;
    if (best < 3 && startsWord(help, t)) best = 3;
    if (best < 2 && (keys.includes(t) || help.includes(t))) best = 2;
    if (best < 1 && (key.includes(t) || it.key.toLowerCase().includes(t))) best = 1;
    if (!best) return 0;
    score += best;
  }
  return score;
}

/** Text split into plain and matched parts, for drawing the matches highlighted. */
export function highlightParts(text: string, words: string[]): Array<{ text: string; hit: boolean }> {
  if (!words.length || !text) return [{ text, hit: false }];
  // Compare on a folded copy that keeps the same length as the original (one char each).
  const low = [...text].map((ch) => { const f = ch.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase(); return f.length === 1 ? f : ch.toLowerCase().slice(0, 1) || ' '; }).join('');
  const marks = new Array<boolean>(low.length).fill(false);
  for (const t of words) {
    if (t.length < 2 && words.length > 1) continue;
    let from = 0;
    for (;;) {
      const at = low.indexOf(t, from);
      if (at < 0) break;
      const before = at === 0 ? ' ' : low[at - 1];
      if (!/[a-z0-9]/.test(before)) for (let k = at; k < at + t.length; k++) marks[k] = true;
      from = at + 1;
    }
  }
  const chars = [...text];
  const out: Array<{ text: string; hit: boolean }> = [];
  for (let k = 0; k < chars.length; k++) {
    const last = out[out.length - 1];
    if (last && last.hit === marks[k]) last.text += chars[k];
    else out.push({ text: chars[k], hit: marks[k] });
  }
  return out;
}

// ---- defaults ----

function norm(item: SettingItem, v: unknown): unknown {
  if (v == null) return item.type === 'list' ? [] : item.type === 'bool' ? false : '';
  if (item.type === 'int' || item.type === 'float') return typeof v === 'number' ? v : Number(v);
  if (item.type === 'list') return Array.isArray(v) ? v.map(String) : [];
  if (item.type === 'map') return Object.entries(v as Record<string, unknown>).map(([k, x]) => [k, String(x)]).sort();
  return v;
}

/** True when the value is the same as the item's default. Items without a default never count as changed. */
export function isDefault(item: SettingItem, value: unknown): boolean {
  if (!('default' in item)) return true;
  const a = norm(item, value);
  const b = norm(item, item.default);
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) < 1e-9;
  return JSON.stringify(a) === JSON.stringify(b);
}

/** A value as the page would show it in a sentence ("Default: Smart"). */
export function shownValue(item: SettingItem, v: unknown): string {
  if (item.type === 'bool') return v ? 'On' : 'Off';
  if (item.type === 'hotkey') return hotkeyLabel(String(v ?? ''));
  if (item.type === 'list') return Array.isArray(v) && v.length ? v.join(', ') : 'none';
  if (item.type === 'choice') { const c = choiceValues(item).find((x) => x.value === v); return c ? c.label : String(v ?? ''); }
  if (v === '' || v == null) return 'empty';
  return String(v);
}

/** The settings the shell owns: shown with the same form code as Jarvis's own. */
export const TILE_GROUP = 'Tile';
export const TILE_SCHEMA: SettingItem[] = [
  { key: 'layout', group: TILE_GROUP, section: 'Look', label: 'Layout', help: 'How big the tile is. A banner docks along the top or bottom of the screen, a side dock down the left or right.', type: 'choice', default: 'full', keywords: ['size', 'form', 'banner', 'dock', 'pill', 'compact', 'widget'],
    choices: [{ value: 'full', label: 'Full' }, { value: 'compact', label: 'Compact' }, { value: 'banner_top', label: 'Banner top' }, { value: 'banner_bottom', label: 'Banner bottom' }, { value: 'side_left', label: 'Dock left' }, { value: 'side_right', label: 'Dock right' }, { value: 'pill', label: 'Pill' }, { value: 'mini_pill', label: 'Mini pill' }] },
  { key: 'screen', group: TILE_GROUP, section: 'Look', label: 'Screen', help: 'Which monitor the tile lives on.', type: 'choice', choices: [], keywords: ['monitor', 'display'] },
  { key: 'always_on_top', group: TILE_GROUP, section: 'Look', label: 'Always on top', help: 'Keep the tile above other windows.', type: 'bool', default: true, keywords: ['front', 'pin', 'above'] },
  { key: 'remember_position', group: TILE_GROUP, section: 'Look', label: 'Remember position and size', help: 'Open where you left it, for each screen.', type: 'bool', default: true, keywords: ['place', 'where'] },
  { key: 'alerts_on', group: TILE_GROUP, section: 'Alerts', label: 'Alerts show on', help: 'Screen 2 keeps pop-ups out of a full-screen game on screen 1. “With the tile” puts them next to it.', type: 'choice', default: 'screen2', keywords: ['notifications', 'popups', 'notices'],
    choices: [{ value: 'screen2', label: 'Screen 2' }, { value: 'tile', label: 'With the tile' }] },
  { key: 'notice_screen', group: TILE_GROUP, section: 'Alerts', label: 'Screen for alerts', help: 'Which screen “Screen 2” means. Automatic picks the first screen that isn’t the main one.', type: 'choice', choices: [], keywords: ['notifications', 'popups', 'monitor', 'display'] },
  { key: 'pause_when', group: TILE_GROUP, section: 'Pause the tile', label: 'Pause when', help: 'Paused means no animation, no music checks, and less memory used.', type: 'choice', default: 'never', keywords: ['performance', 'memory', 'cpu', 'game', 'fullscreen'],
    choices: [{ value: 'never', label: 'Never' }, { value: 'hidden', label: 'When hidden' }, { value: 'hidden_or_fullscreen', label: 'Hidden or full-screen game' }] },
  { key: 'fullscreen_scope', group: TILE_GROUP, section: 'Pause the tile', label: 'Count a game as in front on', help: 'With the tile on a second monitor you may want it to keep running while you game on the main one.', type: 'choice', default: 'same_monitor', advanced: true, keywords: ['fullscreen', 'monitor'],
    choices: [{ value: 'same_monitor', label: 'Same monitor' }, { value: 'any_monitor', label: 'Any monitor' }] },
];

/** Screen choices from the shell's `screens` list. `auto` adds an "Automatic" entry (stored as empty). */
export function screenChoices(screens: Array<{ name: string; label?: string; primary?: boolean }>, auto: boolean): Array<{ value: string; label: string }> {
  const out = auto ? [{ value: '', label: 'Automatic' }] : [];
  screens.forEach((s, i) => out.push({ value: s.name, label: `${s.label || `Screen ${i + 1}`}${s.primary ? ' (main)' : ''}` }));
  return out;
}
