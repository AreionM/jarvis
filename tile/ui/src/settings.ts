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

/** The settings the shell owns: shown with the same form code as Jarvis's own. */
export const TILE_SCHEMA: SettingItem[] = [
  { key: 'layout', section: 'Tile', label: 'Layout', help: 'How big the tile is. A banner docks along the top or bottom of the screen, a side dock down the left or right.', type: 'choice',
    choices: [{ value: 'full', label: 'Full' }, { value: 'compact', label: 'Compact' }, { value: 'banner_top', label: 'Banner top' }, { value: 'banner_bottom', label: 'Banner bottom' }, { value: 'side_left', label: 'Dock left' }, { value: 'side_right', label: 'Dock right' }, { value: 'pill', label: 'Pill' }, { value: 'mini_pill', label: 'Mini pill' }] },
  { key: 'screen', section: 'Tile', label: 'Screen', help: 'Which monitor the tile lives on.', type: 'choice', choices: [] },
  { key: 'alerts_on', section: 'Tile', label: 'Alerts show on', help: 'Screen 2 keeps pop-ups out of a full-screen game on screen 1. “With the tile” puts them next to it.', type: 'choice',
    choices: [{ value: 'screen2', label: 'Screen 2' }, { value: 'tile', label: 'With the tile' }] },
  { key: 'pause_when', section: 'Pause the tile', label: 'Pause when', help: 'Paused means no animation, no Spotify polling, and less memory used.', type: 'choice',
    choices: [{ value: 'never', label: 'Never' }, { value: 'hidden', label: 'When hidden' }, { value: 'hidden_or_fullscreen', label: 'Hidden or full-screen game' }] },
  { key: 'fullscreen_scope', section: 'Pause the tile', label: 'Count a game as in front on', help: 'With the tile on a second monitor you may want it to keep running while you game on the main one.', type: 'choice',
    choices: [{ value: 'same_monitor', label: 'Same monitor' }, { value: 'any_monitor', label: 'Any monitor' }] },
  { key: 'always_on_top', section: 'Tile', label: 'Always on top', help: 'Keep the tile above other windows.', type: 'bool' },
  { key: 'remember_position', section: 'Tile', label: 'Remember position and size', help: 'Open where you left it, for each screen.', type: 'bool' },
];
