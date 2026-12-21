// The scrollable log: rows model, paging and windowing. Pure functions, no DOM.
import type { BusEvent, HistoryItem } from './types';

export interface Row {
  /** Stable key: used to drop duplicates when the backlog and a history page overlap. */
  key: string;
  ts: string;
  /** What was heard, without quotes. */
  said: string;
  /** What Jarvis did or answered. */
  did: string;
  route: string;
  tool: string;
  ok: boolean;
  seconds: number | null;
  /** A reply that was shown but not spoken. */
  quiet: boolean;
  /** Reply seen (so a later reply does not attach to this row). */
  replied: boolean;
  /** Heard in a follow-up window, without the wake word. */
  followup?: boolean;
}

export const ROW_H = 34;
export const LOG_ROWS_VISIBLE = 10;
export const MAX_ROWS = 2000;
export const PAGE_SIZE = 50;

export function rowKey(ts: string, said: string): string {
  return `${ts}|${said}`;
}

export function routeLabel(route: string, seconds: number | null): string {
  const names: Record<string, string> = { fast: 'Fast path', claude: 'Claude', offline: 'Offline', chime: 'Chime', spoken: 'Spoken' };
  const r = route ? names[route] ?? route : '';
  const s = seconds == null ? '' : `${seconds.toFixed(1)} s`;
  return [r, s].filter(Boolean).join(' · ');
}

export function rowNote(row: Row): string {
  if (row.quiet) return 'Quiet reply';
  return routeLabel(row.route, row.seconds);
}

export function fromCommand(ev: Extract<BusEvent, { kind: 'command' }>, fallbackTs: string): Row {
  const ts = ev.ts ?? fallbackTs;
  return {
    key: rowKey(ts, ev.text),
    ts,
    said: ev.text,
    did: ev.result ?? ev.tool ?? '',
    route: ev.route ?? '',
    tool: ev.tool ?? '',
    ok: ev.ok !== false,
    seconds: ev.seconds ?? null,
    quiet: false,
    replied: false,
    followup: ev.followup === true,
  };
}

export function fromHistory(it: HistoryItem): Row {
  const said = it.text ?? '';
  const did = it.reply ?? it.result ?? it.outcome ?? it.tool ?? '';
  return {
    key: rowKey(it.ts, said),
    ts: it.ts,
    said,
    did,
    route: it.route ?? '',
    tool: it.tool ?? '',
    ok: it.ok !== false,
    seconds: it.seconds ?? null,
    quiet: it.spoken === false && !!it.reply,
    replied: !!it.reply,
    followup: it.followup === true,
  };
}

/**
 * A reply attaches to the newest row that has not had one, if that row is recent (within 90 s).
 * Otherwise (a reply with no command, e.g. a proactive message) it becomes its own row.
 */
export function applyReply(rows: Row[], ev: Extract<BusEvent, { kind: 'reply' }>, nowTs: string): Row[] {
  const ts = ev.ts ?? nowTs;
  const head = rows[0];
  if (head && !head.replied && Date.parse(ts) - Date.parse(head.ts) < 90_000) {
    const next: Row = { ...head, did: ev.text, quiet: !ev.spoken, replied: true };
    return [next, ...rows.slice(1)];
  }
  const row: Row = {
    key: rowKey(ts, ev.text), ts, said: '', did: ev.text, route: '', tool: '', ok: true, seconds: null, quiet: !ev.spoken, replied: true,
  };
  return addRow(rows, row);
}

/** Newest first. Same key replaces. Keeps at most MAX_ROWS (drops the oldest). */
export function addRow(rows: Row[], row: Row): Row[] {
  const i = rows.findIndex((r) => r.key === row.key);
  let out: Row[];
  if (i >= 0) {
    out = rows.slice();
    out[i] = { ...out[i], ...row, replied: out[i].replied || row.replied, did: row.did || out[i].did };
  } else {
    out = rows.slice();
    // insert in order of ts (descending); live rows are nearly always newest
    let at = 0;
    while (at < out.length && out[at].ts > row.ts) at++;
    out.splice(at, 0, row);
  }
  return out.length > MAX_ROWS ? out.slice(0, MAX_ROWS) : out;
}

/** Add an older page (history response, newest first) at the end, skipping rows we already have. */
export function mergeOlder(rows: Row[], items: HistoryItem[]): Row[] {
  const have = new Set(rows.map((r) => r.key));
  const add: Row[] = [];
  for (const it of items) {
    const r = fromHistory(it);
    if (!have.has(r.key)) {
      have.add(r.key);
      add.push(r);
    }
  }
  const out = rows.concat(add);
  return out.length > MAX_ROWS ? out.slice(0, MAX_ROWS) : out;
}

export function oldestTs(rows: Row[]): string | null {
  return rows.length ? rows[rows.length - 1].ts : null;
}

export interface Range { start: number; end: number; offset: number }

/** Which rows to build for a scroll position: a few extra above and below so scrolling never shows a gap. */
export function windowRange(scrollTop: number, viewportH: number, total: number, rowH = ROW_H, overscan = 3): Range {
  if (total <= 0) return { start: 0, end: 0, offset: 0 };
  const first = Math.floor(Math.max(0, scrollTop) / rowH);
  const last = Math.ceil((Math.max(0, scrollTop) + viewportH) / rowH);
  const start = Math.max(0, first - overscan);
  const end = Math.min(total, last + overscan);
  return { start, end, offset: start * rowH };
}

/** True when the user has scrolled close enough to the end that the next page should be asked for. */
export function nearEnd(scrollTop: number, viewportH: number, total: number, rowH = ROW_H, rows = 3): boolean {
  return scrollTop + viewportH >= total * rowH - rows * rowH;
}

export function hhmm(ts: string): string {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '--:--';
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
export function hhmmss(ts: string): string {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '--:--:--';
  return `${hhmm(ts)}:${String(d.getSeconds()).padStart(2, '0')}`;
}
