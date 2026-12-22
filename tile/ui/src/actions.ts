// Everything a click can ask for, in one place.
import { command, getBridge, request, VOLUME_TARGET } from './bridge';
import type { Layout } from './types';

export const media = (action: 'play' | 'pause' | 'next' | 'previous') => request('media', { action }).catch(() => undefined);
export const confirmAnswer = (yes: boolean) => request('confirm_answer', { yes }).catch(() => undefined);
export const muteListening = (on: boolean) => request('mute_listening', { on }).catch(() => undefined);
export const talkNow = () => request('talk_now').catch(() => undefined);
export const typed = (text: string) => request('typed_command', { text });
export const teachAlias = (heard: string, meant: string) => request('teach_alias', { heard, meant });
export const pickSource = (source: 'auto' | 'spotify' | 'youtube') => request('music_source', { source }).catch(() => undefined);
export const setLayout = (layout: Layout) => command('set_layout', { layout });
/** Open today's briefing page without reading it out. Answers what went wrong when it can't. */
export const openBriefing = () => request<{ ok?: boolean; message?: string }>('open_briefing');
/** Cut Jarvis off while it speaks. */
export const stopTalking = () => request<{ stopped?: boolean }>('stop_talking');
export const openConsole = (tab?: string) => command('open_console', tab ? { tab } : {});
// ---- sizes: the forms in order, and the one-step moves between them ----
export const FORM_LADDER: Layout[] = ['mini_pill', 'pill', 'compact', 'full'];
export const FORM_NAMES: Record<Layout, string> = {
  full: 'full tile', compact: 'compact', banner_top: 'banner at top', banner_bottom: 'banner at bottom', side_left: 'dock on the left', side_right: 'dock on the right', pill: 'pill', mini_pill: 'mini pill',
};
/** The form one step smaller (dir -1) or larger (+1), or null at the end of the ladder. A docked form steps to pill / compact. */
export function stepTarget(cur: Layout, dir: -1 | 1): Layout | null {
  if (cur === 'banner_top' || cur === 'banner_bottom' || cur === 'side_left' || cur === 'side_right') return dir < 0 ? 'pill' : 'compact';
  const i = FORM_LADDER.indexOf(cur) + dir;
  return i < 0 || i >= FORM_LADDER.length ? null : FORM_LADDER[i];
}
export const stepLayout = (cur: Layout, dir: -1 | 1) => { const t = stepTarget(cur, dir); return t ? setLayout(t) : Promise.resolve(); };
let beforeFull: Layout = 'compact';
/** Double-click on a header: the full tile, and back to the form you came from. */
export function toggleFull(cur: Layout): Promise<void> {
  if (cur === 'full') return setLayout(beforeFull);
  beforeFull = cur;
  return setLayout('full');
}

export const hideTile = () => command('hide_tile');
export const startDrag = () => command('start_drag');
export const startResize = (edge: string) => command('start_resize', { edge });
export const dockPreview = (edge: 'top' | 'bottom' | 'left' | 'right' | null) => command('dock_preview', { edge });
export const setTileSetting = (key: string, value: unknown) => getBridge().then((b) => b.invoke('set_tile_setting', { key, value }));
export const tileSettings = () => getBridge().then((b) => b.invoke<Record<string, unknown>>('tile_settings'));

let volTimer = 0;
let volLatest = 0;
/** Sliding sends at most ~10 requests a second; the last value always goes out. */
export function setVolume(percent: number, final: boolean): void {
  volLatest = Math.round(Math.max(0, Math.min(100, percent)));
  if (final) { clearTimeout(volTimer); volTimer = 0; void request('volume', { target: VOLUME_TARGET, percent: volLatest }).catch(() => undefined); return; }
  if (volTimer) return;
  volTimer = window.setTimeout(() => { volTimer = 0; void request('volume', { target: VOLUME_TARGET, percent: volLatest }).catch(() => undefined); }, 100);
}
