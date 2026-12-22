// The one state object the views draw from, and the pure reducer that updates it.
import type { BusMessage, HistoryPage, JarvisState, Layout, LayoutEvent, NowPlaying, SteamInfo, ViewState } from './types';
import { addRow, applyReply, fromCommand, hhmmss, mergeOlder, oldestTs, rowNote, type Row } from './log';

export interface ConsoleLine { ts: string; kind: string; msg: string; seconds?: number | null; said?: string; route?: string; ok?: boolean }

export interface AppState {
  linkUp: boolean;
  jarvis: { state: JarvisState; line: string; prompt: string; word: string };
  now: NowPlaying | null;
  /** performance.now()-style clock reading when `now` arrived, so progress can tick locally. */
  nowAt: number;
  steam: SteamInfo | null;
  cpu: number | null;
  gpu: number | null;
  /** Round trip of `ping`, ms. */
  linkMs: number | null;
  rows: Row[];
  hasMore: boolean;
  loadingMore: boolean;
  lines: ConsoleLine[];
  layout: Layout;
  screen: string;
  paused: boolean;
  settingsValues: Record<string, unknown>;
  /** Bumped when a `settings` event arrives, so the settings view knows to refresh. */
  settingsRev: number;
  /** Saved settings waiting for a restart, as Jarvis last said (null until it says). */
  pendingRestart: string[] | null;
  /** Last confirm prompt time, for the "waiting N s" counter. */
  confirmAt: number | null;
  /** An open follow-up window: when it opened (page clock), how long it lasts, and which turn of how many. */
  followup: { at: number; windowS: number; turn: number; max: number } | null;
  /** Today's briefing as Jarvis last said (null until it says). */
  briefing: { ready: boolean; seen: boolean } | null;
}

export const MAX_LINES = 500;

export function initialState(): AppState {
  return {
    linkUp: false,
    jarvis: { state: 'stopped', line: '', prompt: '', word: '' },
    now: null,
    nowAt: 0,
    steam: null,
    cpu: null,
    gpu: null,
    linkMs: null,
    rows: [],
    hasMore: true,
    loadingMore: false,
    lines: [],
    layout: 'full',
    screen: '',
    paused: false,
    settingsValues: {},
    settingsRev: 0,
    pendingRestart: null,
    confirmAt: null,
    followup: null,
    briefing: null,
  };
}

export type Action =
  | { t: 'bus'; msg: BusMessage; now: number }
  | { t: 'link'; up: boolean }
  | { t: 'layout'; ev: LayoutEvent }
  | { t: 'history'; page: HistoryPage }
  | { t: 'historyStart' }
  | { t: 'historyFail' }
  | { t: 'playing'; on: boolean; now: number }
  | { t: 'ping'; ms: number | null };

export function viewState(s: AppState): ViewState {
  if (!s.linkUp || s.jarvis.state === 'stopped') return 'offline';
  return s.jarvis.state;
}

function pushLine(lines: ConsoleLine[], l: ConsoleLine): ConsoleLine[] {
  const out = [l, ...lines];
  return out.length > MAX_LINES ? out.slice(0, MAX_LINES) : out;
}

export function reduce(s: AppState, a: Action): AppState {
  switch (a.t) {
    case 'link': {
      if (a.up === s.linkUp) return s;
      // Going down keeps everything shown ("last known state"); coming back up asks for fresh data.
      return { ...s, linkUp: a.up, linkMs: a.up ? s.linkMs : null };
    }
    case 'layout':
      return { ...s, layout: a.ev.layout, screen: a.ev.screen ?? s.screen, paused: !!a.ev.paused };
    case 'ping':
      return s.linkMs === a.ms ? s : { ...s, linkMs: a.ms };
    case 'playing':
      return s.now ? { ...s, now: { ...s.now, is_playing: a.on, progress_ms: progressNow(s, a.now) }, nowAt: a.now } : s;
    case 'historyStart':
      return s.loadingMore || !s.hasMore ? s : { ...s, loadingMore: true };
    case 'historyFail':
      return { ...s, loadingMore: false };
    case 'history':
      return { ...s, rows: mergeOlder(s.rows, a.page.items), hasMore: a.page.more, loadingMore: false };
    case 'bus':
      return reduceBus(s, a.msg, a.now);
  }
}

export function progressNow(s: AppState, now: number): number {
  const n = s.now;
  if (!n) return 0;
  if (!n.is_playing) return n.progress_ms;
  return Math.min(n.duration_ms || Infinity, n.progress_ms + Math.max(0, now - s.nowAt));
}

function reduceBus(s: AppState, m: BusMessage, now: number): AppState {
  if (m.type !== 'event') return s;
  const ts = m.ts ?? new Date().toISOString();
  switch (m.kind) {
    case 'state': {
      const prev = s.jarvis.state;
      const lines = prev === m.state && s.jarvis.line === (m.line ?? '')
        ? s.lines
        : pushLine(s.lines, { ts, kind: 'state', msg: `${m.state}${m.line ? ' - ' + m.line : ''}` });
      return {
        ...s,
        lines,
        jarvis: { state: m.state, line: m.line ?? '', prompt: m.prompt ?? '', word: m.word ?? '' },
        confirmAt: m.state === 'confirm' ? (prev === 'confirm' && s.confirmAt != null ? s.confirmAt : now) : null,
        followup: m.state === 'followup' ? { at: now, windowS: m.window_s ?? 6, turn: m.turn ?? 1, max: m.max_turns ?? 3 } : null,
      };
    }
    case 'command': {
      const row = fromCommand(m, ts);
      let lines = pushLine(s.lines, { ts, kind: 'heard', msg: `"${m.text}"`, said: m.text });
      if (m.route) lines = pushLine(lines, { ts, kind: m.route === 'claude' ? 'claude' : 'route', msg: `${m.route}${m.tool ? ' -> ' + m.tool : ''}`, route: m.route });
      lines = pushLine(lines, { ts, kind: m.ok === false ? 'failed' : 'done', msg: `${m.result ?? (m.ok === false ? 'did not work' : 'ok')}${m.seconds != null ? `   total ${m.seconds.toFixed(1)} s` : ''}`, seconds: m.seconds ?? null, said: m.text, route: m.route ?? '', ok: m.ok !== false });
      return { ...s, rows: addRow(s.rows, row), lines };
    }
    case 'reply': {
      const lines = pushLine(s.lines, { ts, kind: m.spoken ? 'said' : 'quiet', msg: m.text });
      return { ...s, rows: applyReply(s.rows, m, ts), lines };
    }
    case 'notice':
      return { ...s, lines: pushLine(s.lines, { ts, kind: 'notice', msg: `${m.title}${m.text ? ' - ' + m.text : ''}` }) };
    case 'now_playing': {
      if ('none' in m && m.none) return s.now === null ? s : { ...s, now: null };
      const n = m as Partial<NowPlaying>;
      const next: NowPlaying = {
        title: n.title ?? '', artist: n.artist ?? '', album: n.album ?? '', art_url: n.art_url ?? null,
        progress_ms: n.progress_ms ?? 0, duration_ms: n.duration_ms ?? 0, is_playing: !!n.is_playing,
        volume_pct: n.volume_pct ?? s.now?.volume_pct ?? null,
        source: n.source ?? 'spotify', source_label: n.source_label ?? 'SPOTIFY', source_app: n.source_app ?? '',
        sources: n.sources ?? [], pick: n.pick ?? 'auto', liked: n.liked ?? null, sleep_min: n.sleep_min ?? null,
      };
      return { ...s, now: next, nowAt: now };
    }
    case 'steam':
      return { ...s, steam: m.game || m.download ? { game: m.game ?? null, app_id: m.app_id ?? null, started_at: m.started_at ?? null, download: m.download ?? null } : null };
    case 'briefing':
      return s.briefing?.ready === !!m.ready && s.briefing?.seen === !!m.seen ? s : { ...s, briefing: { ready: !!m.ready, seen: !!m.seen } };
    case 'readout':
      return s.cpu === m.cpu_pct && s.gpu === m.gpu_c ? s : { ...s, cpu: m.cpu_pct, gpu: m.gpu_c };
    case 'settings':
      return { ...s, settingsValues: m.values, settingsRev: s.settingsRev + 1, pendingRestart: m.pending_restart ?? s.pendingRestart };
    case 'level':
      return s;
    // Kinds meant for the shell (`tile`: show, hide, toggle, layout) and any a newer Jarvis adds. Returning
    // nothing here used to wipe the whole state and break every view after Ctrl+Alt+T.
    default:
      return s;
  }
}

export { oldestTs, rowNote, hhmmss };

export const WORDS: Record<ViewState, string> = {
  listening: 'Listening', followup: 'Follow-up', working: 'Working', speaking: 'Speaking', confirm: 'Confirm',
  muted: 'Muted', asleep: 'Asleep', offline: 'Offline', error: 'Problem',
};
export const DEFAULT_LINES: Record<ViewState, string> = {
  listening: 'Say “hey Jarvis”',
  followup: 'Go ahead, no need to say “Jarvis”',
  working: 'Working on it…',
  speaking: 'Speaking…',
  muted: 'Listening off. Ctrl+Alt+M turns it back on',
  asleep: 'Say “wake up” to start again',
  confirm: 'Say yes or no',
  offline: 'Jarvis isn’t running. Retrying…',
  error: 'Something needs attention',
};
export const STATE_COLORS: Record<ViewState, string> = {
  listening: '#5ef6ff', followup: '#5ef6ff', working: '#ffe3e0', speaking: '#ff8a80', confirm: '#f1b537',
  muted: '#a65a55', asleep: '#9d6cf5', offline: '#a65a55', error: '#ff3b30',
};

export function wordFor(s: AppState): string {
  const v = viewState(s);
  return v === 'error' && s.jarvis.word ? s.jarvis.word : WORDS[v];
}
export function lineFor(s: AppState): string {
  const v = viewState(s);
  if (v === 'confirm' && s.jarvis.prompt) return `“${s.jarvis.prompt}” Say yes or no`;
  if (v === 'offline') return DEFAULT_LINES.offline;
  return s.jarvis.line || DEFAULT_LINES[v];
}
