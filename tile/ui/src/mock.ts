// A stand-in for the shell and Jarvis, used when the page runs in a plain browser (no window.__TAURI__).
// Sample content follows the approved mockups. URL parameters (all optional):
//   ?layout=full|compact|banner_top|banner_bottom|side_left|side_right|pill|mini_pill  ?state=listening|...|offline|error
//   ?freeze=1   hold the visualizer on one frame (for screenshots)   ?notices=done,spotify,confirm,...
//   ?paused=1   ?nomusic=1   ?nogame=1   ?quiet=1  (add a quiet reply row)
import type { Bridge } from './bridge';
import type { BusMessage, HistoryItem, JarvisState, Layout, Notice, SettingItem, SettingsPayload, ViewState } from './types';
import { DEFAULT_LINES } from './state';
import { TILE_SCHEMA } from './settings';

type Listener = (payload: any) => void;

export interface MockCtl {
  setView(v: ViewState): void;
  setLayout(l: Layout): void;
  notice(n: Partial<Notice> & { level: Notice['level'] }): void;
  command(text: string, quiet?: boolean): void;
  nowPlaying(on: boolean): void;
  game(on: boolean): void;
  dockPreview: (edge: 'top' | 'bottom' | 'left' | 'right' | null) => void;
  state: () => { view: ViewState; layout: Layout };
}

const SAMPLE = [
  ['skip', 'Next track', 'fast', 0.9, false], ['fire up hell divers', 'Launched HELLDIVERS 2', 'claude', 5.1, false],
  ['who have I played most this month', 'Your top artist this month is M83.', 'claude', 5.6, true], ['headphones', 'Sound to headphones', 'fast', 0.8, false],
  ['close discord', 'Asked first. You said no', 'fast', 1.2, false], ['volume down a bit', 'PC audio −3 dB', 'fast', 0.8, false],
  ['play my liked songs', 'Playing liked songs, shuffled', 'fast', 1.4, false], ['what’s playing', 'Midnight City by M83', 'fast', 1.0, false],
  ['open discord', 'Opened Discord', 'fast', 0.7, false], ['mute my mic', 'Mic muted for Discord', 'fast', 0.6, false],
  ['how long have I played today', 'About 1 hour 40 minutes on Steam today.', 'claude', 4.8, true], ['headphones off', 'Sound to speakers', 'fast', 0.8, false],
] as const;

const local = (h: number, m: number, s = 0) => new Date(2026, 11, 18, h, m, s).toISOString();
const TIMES = [[21, 52], [21, 50], [21, 47], [21, 44], [21, 41], [21, 33], [21, 30], [21, 18], [21, 2], [20, 55], [20, 41], [20, 30]];

function history(n: number): HistoryItem[] {
  const out: HistoryItem[] = [];
  let t = new Date(2026, 11, 18, 20, 20, 0).getTime();
  for (let i = 0; i < n; i++) {
    const [said, did, route, secs, quiet] = SAMPLE[i % SAMPLE.length];
    out.push({ ts: new Date(t).toISOString(), text: said, route, tool: route === 'claude' ? 'ask' : 'media', ok: true, result: did, reply: quiet ? did : undefined, spoken: quiet ? false : undefined, seconds: secs });
    t -= (3 + (i % 5)) * 60_000;
  }
  return out;
}
const OLD = history(130);

const SCHEMA: SettingItem[] = [
  { key: 'wake.threshold', section: 'Listening', label: 'Wake sensitivity', help: 'Lower wakes more easily, higher needs a clearer “hey Jarvis”. Start at 0.35.', type: 'float', min: 0.1, max: 0.9 },
  { key: 'record.end_silence_s', section: 'Listening', label: 'Wait after you stop talking', help: 'Seconds of quiet before Jarvis decides you are done. Shorter feels faster but can cut you off.', type: 'float', min: 0.2, max: 2 },
  { key: 'stt.model', section: 'Listening', label: 'Speech model', help: 'Bigger understands better but is slower on the CPU.', type: 'choice', choices: ['base.en', 'small.en', 'medium.en'], restart: true },
  { key: 'audio.device', section: 'Listening', label: 'Microphone', help: 'Which microphone Jarvis listens to.', type: 'device', choices: ['System default', 'USB microphone', 'Headset microphone'], restart: true },
  { key: 'replies.mode', section: 'Replies', label: 'How much Jarvis says', help: 'Smart speaks only when there is news. Quiet never speaks. Talkative says everything.', type: 'choice', choices: [{ value: 'smart', label: 'Smart' }, { value: 'quiet', label: 'Quiet' }, { value: 'talkative', label: 'Talkative' }] },
  { key: 'replies.thinking_tick', section: 'Replies', label: 'Soft tick while thinking', help: 'A small sound so you know Claude is working on it.', type: 'bool' },
  { key: 'replies.voice', section: 'Replies', label: 'Voice name', help: 'The voice used for spoken replies.', type: 'text' },
  { key: 'hotkeys.mute_listening', section: 'Keys', label: 'Mute listening', help: 'Works anywhere, even in a game.', type: 'hotkey' },
  { key: 'hotkeys.push_to_talk', section: 'Keys', label: 'Talk without the wake word', help: 'Press, then say a command.', type: 'hotkey' },
  { key: 'ducking.depth_db', section: 'Sound', label: 'How far PC audio dips', help: 'Decibels the game and music drop while Jarvis listens.', type: 'int', min: 0, max: 30 },
  { key: 'discord.mute_mic_while_listening', section: 'Discord', label: 'Mute my mic while Jarvis listens', help: 'Friends will not hear your command after “hey Jarvis”.', type: 'bool' },
  { key: 'wake.extra_words', section: 'Listening', label: 'Other wake words', help: 'Extra words that wake Jarvis, one per line.', type: 'list', restart: true },
  { key: 'apps', section: 'Apps and games', label: 'Apps Jarvis may open', help: 'Name on the left, what to start on the right. Only these can be opened or closed.', type: 'map' },
  { key: 'games.aliases', section: 'Apps and games', label: 'Game nicknames', help: 'When Jarvis mishears a game, add what it heard on the left and the real name on the right.', type: 'map' },
];
const VALUES: Record<string, unknown> = {
  'wake.threshold': 0.35, 'record.end_silence_s': 0.5, 'stt.model': 'small.en', 'audio.device': 'USB microphone', 'replies.mode': 'smart', 'replies.thinking_tick': true,
  'replies.voice': 'Kokoro', 'hotkeys.mute_listening': '<ctrl>+<alt>+m', 'hotkeys.push_to_talk': '<ctrl>+<alt>+j', 'ducking.depth_db': 10, 'discord.mute_mic_while_listening': true,
  'wake.extra_words': ['jarvis'], apps: { discord: 'Discord.exe', 'notepad++': 'notepad++.exe', spotify: 'Spotify.exe' }, 'games.aliases': { 'hell divers': 'HELLDIVERS 2' },
};
const TILE_VALUES: Record<string, unknown> = { layout: 'full', screen: 'Screen 1', alerts_on: 'screen2', pause_when: 'hidden_or_fullscreen', fullscreen_scope: 'same_monitor', always_on_top: true, remember_position: true };

export function createMock(): Bridge & { ctl: MockCtl } {
  const q = new URLSearchParams(location.search);
  if (q.get('freeze') === '1') document.documentElement.dataset.freeze = '1';
  document.body.classList.add('mock');
  const listeners = new Map<string, Listener[]>();
  const emit = (ev: string, payload: unknown) => (listeners.get(ev) ?? []).forEach((f) => f(payload));
  const bus = (m: Record<string, unknown>) => emit('bus', { type: 'event', ts: new Date().toISOString(), ...m } as BusMessage);

  let layout = (q.get('layout') as Layout) || 'full';
  let view = (q.get('state') as ViewState) || 'listening';
  let linkUp = view !== 'offline';
  const paused = q.get('paused') === '1';
  const wants = { levels: false, now: false, readout: false };
  let playing = true;
  let hasMusic = q.get('nomusic') !== '1';
  let hasGame = q.get('nogame') !== '1';
  let progress = 161_000;
  let volume = 62;
  const tileVals = { ...TILE_VALUES, layout } as Record<string, unknown>;
  const settings = { ...VALUES };
  let timers: number[] = [];
  let t = 7;

  const stateEvent = (v: ViewState): Record<string, unknown> => {
    const base = v === 'offline' ? 'stopped' : (v as JarvisState);
    const line: Record<string, string> = {
      listening: 'Say “hey Jarvis”', working: 'Launching HELLDIVERS 2…', speaking: '“Playing Midnight City by M83.”', muted: 'Listening off. Ctrl+Alt+M turns it back on',
      followup: 'Go ahead, no need to say “Jarvis”', asleep: 'Say “wake up” to start again', confirm: '', error: 'Microphone not found. Retrying every 30 s', offline: DEFAULT_LINES.offline,
    };
    return { kind: 'state', state: base, line: line[v], prompt: v === 'confirm' ? 'Close Discord?' : undefined, word: v === 'error' ? 'Mic lost' : undefined, ...(v === 'followup' ? { window_s: 6, turn: 1, max_turns: 3 } : {}) };
  };

  // ?source=browser shows a YouTube tab as the music source; both are live, so the source menu has two entries.
  let musicSource: 'spotify' | 'browser' = q.get('source') === 'browser' ? 'browser' : 'spotify';
  let musicPick: 'auto' | 'spotify' | 'browser' = 'auto';
  const sourcesList = () => [
    { id: 'spotify', title: 'Midnight City', playing: musicSource === 'spotify' && playing, label: 'SPOTIFY' },
    { id: 'browser', title: 'lofi hip hop radio', playing: musicSource === 'browser' && playing, label: 'YOUTUBE' },
  ];
  const nowEvent = () => (hasMusic
    ? (musicSource === 'browser'
      ? { kind: 'now_playing', title: 'lofi hip hop radio - beats to relax/study to', artist: 'Lofi Girl', album: '', progress_ms: progress, duration_ms: 0, is_playing: playing, volume_pct: volume, source: 'browser', source_label: 'YOUTUBE', source_app: 'CHROME', sources: sourcesList(), pick: musicPick }
      : { kind: 'now_playing', title: 'Midnight City', artist: 'M83', album: 'Hurry Up, We’re Dreaming', progress_ms: progress, duration_ms: 243_000, is_playing: playing, volume_pct: volume, source: 'spotify', source_label: 'SPOTIFY', source_app: 'SPOTIFY', sources: sourcesList(), pick: musicPick, liked: q.get('liked') === '1', sleep_min: q.get('sleep') ? Number(q.get('sleep')) : null })
    : { kind: 'now_playing', none: true });
  const steamEvent = () => ({ kind: 'steam', game: hasGame ? 'HELLDIVERS 2' : null, app_id: 553850, started_at: new Date(Date.now() - 72 * 60_000).toISOString(), download: q.get('download') ? { name: 'Deep Rock Galactic', pct: Number(q.get('download')) } : null });

  const levelFrame = (): number[] => {
    const amp = view === 'speaking' ? 0.9 : view === 'listening' ? 0.45 : view === 'working' ? 0.14 : view === 'confirm' ? 0.3 : 0;
    return Array.from({ length: 12 }, (_, i) => Math.max(0.06, Math.min(1, 0.1 + amp * 0.9 * (0.5 + 0.5 * Math.sin(t * 0.9 + i * 0.7) * Math.cos(t * 0.37 + i * 1.3)))));
  };
  const clearTimers = () => { timers.forEach((x) => clearInterval(x)); timers = []; };
  const startTimers = () => {
    clearTimers();
    if (paused) return;
    if (wants.levels) {
      if (document.documentElement.dataset.freeze === '1') { t = 7 + Number(q.get('seed') ?? 0); setTimeout(() => bus({ kind: 'level', bands: levelFrame() }), 50); }
      else timers.push(window.setInterval(() => { t += 1; bus({ kind: 'level', bands: levelFrame() }); }, 80));
    }
    if (wants.now) timers.push(window.setInterval(() => { if (playing) progress += 5000; bus(nowEvent()); }, 5000));
    if (wants.readout) {
      const send = () => bus({ kind: 'readout', cpu_pct: 14 + Math.round(Math.random() * 8), gpu_c: 62 + Math.round(Math.random() * 4) });
      if (document.documentElement.dataset.freeze === '1') bus({ kind: 'readout', cpu_pct: 18, gpu_c: 64 }); else { send(); timers.push(window.setInterval(send, 2000)); }
    }
  };

  const addCommand = (said: string, did: string, route = 'fast', secs = 0.9, quiet = false, ts?: string) => {
    bus({ kind: 'command', ts, text: said, route, tool: route === 'claude' ? 'ask' : 'media', ok: true, result: did, seconds: secs });
    if (quiet) bus({ kind: 'reply', ts, text: did, spoken: false });
  };

  const setView = (v: ViewState) => {
    view = v;
    const wasUp = linkUp;
    linkUp = v !== 'offline';
    if (linkUp !== wasUp) emit('link', { up: linkUp });
    bus(stateEvent(v));
    if (view === 'confirm') notice({ level: 'confirm', title: 'Close Discord?', text: 'Say yes or no', sticky: true, id: 'confirm-1' });
    startTimers();
  };
  const notice = (n: Partial<Notice> & { level: Notice['level'] }) => {
    const full: Notice = { id: n.id ?? `n${Math.random().toString(36).slice(2, 7)}`, title: n.title ?? '', ...n };
    emit('notice', { ...full, ts: local(21, 52, 10) });
    bus({ kind: 'notice', ...full });
  };
  const doLayout = (l: Layout) => { layout = l; tileVals.layout = l; emit('layout', { layout: l, screen: 'Screen 1', paused }); };

  let prevEl: HTMLElement | null = null;
  const dockPreview = (edge: 'top' | 'bottom' | 'left' | 'right' | null) => {
    prevEl?.remove(); prevEl = null;
    if (!edge) return;
    prevEl = document.createElement('div');
    prevEl.className = `dockprev ${edge}`;
    prevEl.textContent = 'RELEASE TO DOCK';
    document.body.append(prevEl);
  };

  const noticeKinds = (q.get('notices') ?? '').split(',').filter(Boolean);
  const sampleNotices: Record<string, Partial<Notice>> = {
    done: { level: 'done', title: 'Next track' }, spotify: { level: 'spotify', title: 'Now playing', text: 'Midnight City by M83' },
    quiet: { level: 'quiet', title: 'Your top artist this month is M83.' }, steam: { level: 'steam', title: 'HELLDIVERS 2 started' },
    confirm: { level: 'confirm', title: 'Close Discord?', text: 'Say yes or no', sticky: true }, error: { level: 'error', title: 'Microphone not found', text: 'Retrying every 30 s', sticky: true },
  };

  const request = async (name: string, a: Record<string, any>): Promise<unknown> => {
    await new Promise((r) => setTimeout(r, 15));
    switch (name) {
      case 'ping': return { ok: true };
      case 'want_levels': wants.levels = !!a.on; startTimers(); return {};
      case 'want_now_playing': wants.now = !!a.on; if (a.on) setTimeout(() => bus(nowEvent()), 5); startTimers(); return {};
      case 'want_readout': wants.readout = !!a.on; startTimers(); return {};
      case 'media':
        if (a.action === 'pause') playing = false; else if (a.action === 'play') playing = true; else progress = 0;
        bus(nowEvent()); return {};
      case 'music_source': { const v = String(a.source); musicPick = v === 'youtube' ? 'browser' : (v as typeof musicPick); if (musicPick !== 'auto') musicSource = musicPick; bus(nowEvent()); return { source: musicPick }; }
      case 'volume': volume = a.percent; console.info('[mock] volume', a.target, a.percent); return { percent: volume };
      case 'mute_listening': setView(a.on ? 'muted' : 'listening'); return {};
      case 'talk_now': setView('listening'); return {};
      case 'confirm_answer': notice({ level: 'confirm', id: 'confirm-1', title: '', sticky: false }); setView('listening'); addCommand('close discord', a.yes ? 'Closed Discord' : 'Asked first. You said no', 'fast', 1.2); return {};
      case 'typed_command': addCommand(String(a.text), `Did “${a.text}”`, 'claude', 3.2); return {};
      case 'teach_alias':
        if (String(a.meant).length < 3) throw new Error('That name is too short to be a game or app.');
        console.info('[mock] teach_alias', a); return { ok: true };
      case 'history': {
        const before = a.before as string | undefined;
        const items = OLD.filter((x) => !before || x.ts < before).slice(0, a.limit ?? 50);
        const more = OLD.filter((x) => !before || x.ts < before).length > items.length;
        return { items, more };
      }
      case 'get_settings': return { values: settings, schema: SCHEMA } satisfies SettingsPayload;
      case 'set_setting': {
        if (a.key === 'wake.threshold' && a.value > 0.8) throw new Error('A threshold that high would never wake. Use 0.8 or less.');
        if (a.key === 'replies.voice' && !String(a.value)) throw new Error('Pick a voice name.');
        settings[a.key] = a.value; setTimeout(() => bus({ kind: 'settings', values: settings }), 5);
        return { ok: true, restart: !!SCHEMA.find((s) => s.key === a.key)?.restart };
      }
    }
    throw new Error(`Jarvis does not know “${name}”.`);
  };

  const bridge: Bridge & { ctl: MockCtl } = {
    mock: true,
    async invoke(cmd, a = {}) {
      switch (cmd) {
        case 'bus_request': return request((a as any).name, (a as any).args ?? {}) as never;
        case 'set_layout': doLayout((a as any).layout); return undefined as never;
        case 'current_layout': return { layout, screen: 'Screen 1', paused } as never;
        case 'tile_settings': return { ...tileVals, screens: ['Screen 1', 'Screen 2 (right)'] } as never;
        case 'set_tile_setting': tileVals[(a as any).key] = (a as any).value; if ((a as any).key === 'layout') doLayout((a as any).value); return undefined as never;
        case 'open_console': window.open(`console.html${(a as any).tab ? `#${(a as any).tab}` : ''}`, '_blank', 'width=480,height=720'); return undefined as never;
        case 'dock_preview': dockPreview((a as any).edge); return undefined as never;
        case 'notice_empty':
        case 'notice_size':
        case 'start_drag':
        case 'hide_tile':
        case 'quit_tile': console.info('[mock]', cmd, a); return undefined as never;
      }
      throw new Error(`unknown command ${cmd}`);
    },
    listen(event, cb) {
      listeners.set(event, [...(listeners.get(event) ?? []), cb]);
      if (event !== 'bus') return;
      // Like the shell: a welcome and the backlog as soon as a page is listening.
      setTimeout(() => {
        if (!linkUp) emit('link', { up: false }); else emit('link', { up: true });
        emit('layout', { layout, screen: 'Screen 1', paused });
        emit('bus', { type: 'welcome' });
        if (linkUp || true) {
          [...SAMPLE].reverse().forEach(([said, did, route, secs, quiet], i, arr) => {
            const [hh, mm] = TIMES[arr.length - 1 - i];
            addCommand(said, did, route, secs, quiet, local(hh, mm, 7));
          });
          if (q.get('quiet') === '1') addCommand('what time is it', 'It is 21:53.', 'fast', 1, true, local(21, 53, 1));
          bus(stateEvent(view));
          if (hasMusic) bus(nowEvent()); else bus({ kind: 'now_playing', none: true });
          bus(steamEvent());
          bus({ kind: 'settings', values: settings });
          if (view === 'error') notice({ level: 'error', id: 'mic', title: 'Microphone not found', text: 'Retrying every 30 s', sticky: true });
          noticeKinds.forEach((k, i) => sampleNotices[k] && setTimeout(() => notice({ ...(sampleNotices[k] as any), id: `s${i}` }), 30 * i));
        }
        startTimers();
      }, 0);
    },
    ctl: {
      setView, setLayout: doLayout, notice, command: (text, quiet) => addCommand(text, quiet ? 'Here is something I only showed you.' : `Did “${text}”`, 'claude', 2.4, !!quiet),
      nowPlaying: (on) => { hasMusic = on; bus(nowEvent()); }, game: (on) => { hasGame = on; bus(steamEvent()); }, dockPreview,
      state: () => ({ view, layout }),
    },
  };
  (window as unknown as { __mock: unknown }).__mock = bridge.ctl;
  void TILE_SCHEMA;
  return bridge;
}
