// Everything a click can ask for, in one place.
import { command, getBridge, request, VOLUME_TARGET } from './bridge';
import type { Layout } from './types';

export const media = (action: 'play' | 'pause' | 'next' | 'previous') => request('media', { action }).catch(() => undefined);
export const confirmAnswer = (yes: boolean) => request('confirm_answer', { yes }).catch(() => undefined);
export const muteListening = (on: boolean) => request('mute_listening', { on }).catch(() => undefined);
export const talkNow = () => request('talk_now').catch(() => undefined);
export const typed = (text: string) => request('typed_command', { text });
export const teachAlias = (heard: string, meant: string) => request('teach_alias', { heard, meant });
export const setLayout = (layout: Layout) => command('set_layout', { layout });
export const openConsole = (tab?: string) => command('open_console', tab ? { tab } : {});
export const hideTile = () => command('hide_tile');
export const startDrag = () => command('start_drag');
export const dockPreview = (edge: 'top' | 'bottom' | null) => command('dock_preview', { edge });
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
