// Shapes of the messages in tile/PROTOCOL.md. Keep this file and that one in step.

export type JarvisState = 'listening' | 'working' | 'speaking' | 'confirm' | 'muted' | 'asleep' | 'error' | 'stopped' | 'followup';
/** What the tile shows: a Jarvis state, or "offline" when the link is down or Jarvis stopped. */
export type ViewState = 'listening' | 'followup' | 'working' | 'speaking' | 'confirm' | 'muted' | 'asleep' | 'offline' | 'error';
export const VIEW_STATES: ViewState[] = ['listening', 'followup', 'working', 'speaking', 'confirm', 'muted', 'asleep', 'offline', 'error'];

export type Layout = 'full' | 'compact' | 'banner_top' | 'banner_bottom' | 'side_left' | 'side_right' | 'pill' | 'mini_pill';
export const LAYOUTS: Layout[] = ['full', 'compact', 'banner_top', 'banner_bottom', 'side_left', 'side_right', 'pill', 'mini_pill'];

export type NoticeLevel = 'done' | 'spotify' | 'quiet' | 'confirm' | 'steam' | 'error';

export interface NowPlaying {
  title: string;
  artist: string;
  album: string;
  art_url?: string | null;
  progress_ms: number;
  duration_ms: number;
  is_playing: boolean;
  /** Proposed addition (see report): Spotify volume 0..100, so the slider can start in the right place. */
  volume_pct?: number | null;
  /** Which player this is: Spotify, or what plays in a browser. Absent from an older Jarvis (then Spotify). */
  source?: MusicSource;
  /** "SPOTIFY" or the browser source's name ("YOUTUBE"), and the app it plays in ("CHROME"). */
  source_label?: string;
  source_app?: string;
  /** Every player that is live now, for the source menu, and the pick that holds ('auto' = most recent). */
  sources?: SourceEntry[];
  pick?: MusicSource | 'auto';
  /** In Liked Songs (Spotify songs; null when Spotify won't say), and minutes left on the sleep timer. */
  liked?: boolean | null;
  sleep_min?: number | null;
}

export type MusicSource = 'spotify' | 'browser';
export interface SourceEntry { id: MusicSource; title: string; playing: boolean; label: string }

export interface SteamInfo {
  game: string | null;
  app_id?: number | null;
  started_at?: string | null;
  /** A Steam download or update in progress (pct is null until it starts). */
  download?: { name: string; pct: number | null } | null;
}

export interface Notice {
  id: string;
  level: NoticeLevel;
  title: string;
  text?: string;
  sticky?: boolean;
  /** ISO time the notice was made; the shell adds it if Jarvis did not. */
  ts?: string;
}

// ---- events (Jarvis -> UI) ----
interface Base { type: 'event'; seq?: number; ts?: string }
export type BusEvent =
  | (Base & { kind: 'state'; state: JarvisState; line?: string; prompt?: string; word?: string; window_s?: number; turn?: number; max_turns?: number })
  | (Base & { kind: 'command'; text: string; route?: string; tool?: string; ok?: boolean; result?: string; seconds?: number; followup?: boolean })
  | (Base & { kind: 'reply'; text: string; spoken: boolean })
  | (Base & { kind: 'notice' } & Notice)
  | (Base & { kind: 'now_playing' } & (Partial<NowPlaying> & { none?: boolean }))
  | (Base & { kind: 'steam' } & SteamInfo)
  | (Base & { kind: 'readout'; cpu_pct: number | null; gpu_c: number | null })
  | (Base & { kind: 'level'; bands: number[] })
  | (Base & { kind: 'settings'; values: Record<string, unknown>; pending_restart?: string[] })
  /** Today's briefing: built (`ready`) and opened or heard (`seen`). Drives the dot on the tile's briefing button. */
  | (Base & { kind: 'briefing'; ready: boolean; seen: boolean })
  /** Meant for the shell (show, hide, toggle, layout); `step` (dir -1 or 1) is done by the tile page. */
  | (Base & { kind: 'tile'; action: string; layout?: Layout; dir?: number });

export type BusMessage = BusEvent | { type: 'welcome'; [k: string]: unknown } | { type: 'response'; [k: string]: unknown };

export interface LayoutEvent { layout: Layout; screen?: string; paused: boolean }

// ---- history ----
export interface HistoryItem {
  ts: string;
  text?: string;
  route?: string;
  tool?: string;
  ok?: boolean;
  result?: string;
  reply?: string;
  outcome?: string;
  spoken?: boolean;
  seconds?: number;
  followup?: boolean;
}
export interface HistoryPage { items: HistoryItem[]; more: boolean }

// ---- settings ----
export type SettingType = 'bool' | 'int' | 'float' | 'choice' | 'text' | 'list' | 'map' | 'hotkey' | 'device';
export interface SettingItem {
  key: string;
  /** The page it's on (the list on the left). Older Jarvis versions leave it out: section is used. */
  group?: string;
  section: string;
  label: string;
  help: string;
  type: SettingType;
  choices?: Array<string | { value: string; label: string }>;
  /** list: the only entries allowed (shown as toggles). */
  item_choices?: string[];
  min?: number;
  max?: number;
  restart?: boolean;
  optional?: boolean;
  /** Hidden until "Show advanced" is on; search always finds it. */
  advanced?: boolean;
  /** Extra words that find it in search ("mic", "timeout"...). */
  keywords?: string[];
  /** What Reset puts back. Absent: no Reset (your own lists). */
  default?: unknown;
}
export interface SettingsPayload {
  values: Record<string, unknown>;
  schema: SettingItem[];
  groups?: string[];
  /** Saved settings that wait for a restart (this run of Jarvis). */
  pending_restart?: string[];
  /** True when Jarvis can restart itself (started by `jarvis run`). */
  can_restart?: boolean;
}
