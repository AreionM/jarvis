// Notice stack rules (the notice window). Pure: the caller owns the clock and the timers.
import type { Notice } from './types';

export const MAX_NOTICES = 3;
export const FADE_MS = 6000;

export interface Shown extends Notice {
  /** When it was added, ms since epoch. */
  at: number;
  /** When it goes away, or null for sticky ones. */
  until: number | null;
}

/**
 * Newest on top. A notice with an id already shown replaces it in place (so a confirm that is
 * answered elsewhere, or an error that is fixed, can update/clear itself).
 * A non-sticky notice carrying `sticky: false` for an id that was sticky clears the old one ("fixed").
 * Over the limit, the oldest non-sticky notice goes first; only if all are sticky, the oldest sticky one.
 */
export function addNotice(stack: Shown[], n: Notice, now: number): Shown[] {
  const rest = stack.filter((s) => s.id !== n.id);
  const had = stack.find((s) => s.id === n.id);
  if (had?.sticky && n.sticky === false && n.level === had.level && n.title === '') return rest; // explicit clear
  const shown: Shown = { ...n, at: now, until: n.sticky ? null : now + FADE_MS };
  let out = [shown, ...rest];
  while (out.length > MAX_NOTICES) {
    let drop = -1;
    for (let i = out.length - 1; i >= 0; i--) if (out[i].until !== null) { drop = i; break; }
    if (drop < 0) drop = out.length - 1;
    out = out.filter((_, i) => i !== drop);
  }
  return out;
}

export function expire(stack: Shown[], now: number): Shown[] {
  return stack.filter((s) => s.until === null || s.until > now);
}

export function dismiss(stack: Shown[], id: string): Shown[] {
  return stack.filter((s) => s.id !== id);
}

/** Next time something expires, so one timer is enough; null when nothing is on a clock. */
export function nextExpiry(stack: Shown[]): number | null {
  let best: number | null = null;
  for (const s of stack) if (s.until !== null && (best === null || s.until < best)) best = s.until;
  return best;
}

export interface Look { label: string; c: string; ink: string; bg: string; line: string; track: string; ask?: boolean }
export const LOOKS: Record<Notice['level'], Look> = {
  done: { c: '#5ef6ff', label: 'DONE', ink: '#ffd9d5', bg: 'rgba(14,14,23,0.95)', line: 'rgba(247,80,73,0.5)', track: 'rgba(94,246,255,0.2)' },
  spotify: { c: '#1ded83', label: 'SPOTIFY', ink: '#ffd9d5', bg: 'rgba(14,14,23,0.95)', line: 'rgba(247,80,73,0.5)', track: 'rgba(29,237,131,0.2)' },
  steam: { c: '#ff9b94', label: 'STEAM', ink: '#ffd9d5', bg: 'rgba(14,14,23,0.95)', line: 'rgba(247,80,73,0.5)', track: 'rgba(247,80,73,0.2)' },
  quiet: { c: '#5ef6ff', label: 'QUIET REPLY', ink: '#ffd9d5', bg: 'rgba(14,14,23,0.95)', line: 'rgba(94,246,255,0.45)', track: 'rgba(94,246,255,0.2)' },
  confirm: { c: '#f1b537', label: 'NEEDS YOUR ANSWER', ink: '#ffe9c2', bg: 'rgba(30,22,10,0.96)', line: '#f1b537', track: 'rgba(241,181,55,0.25)', ask: true },
  error: { c: '#ff3b30', label: 'PROBLEM', ink: '#ffd1cd', bg: 'rgba(40,10,12,0.96)', line: '#ff3b30', track: 'rgba(255,59,48,0.25)' },
};
