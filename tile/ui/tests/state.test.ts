import { describe, expect, it } from 'vitest';
import { initialState, reduce, viewState, lineFor, wordFor, progressNow, type AppState } from '../src/state';
import type { BusMessage } from '../src/types';

const bus = (msg: BusMessage, now = 1000) => ({ t: 'bus' as const, msg, now });
const ev = (e: Record<string, unknown>): BusMessage => ({ type: 'event', ts: '2026-12-18T21:52:00.000Z', ...e }) as BusMessage;
const up = (s = initialState()): AppState => reduce(s, { t: 'link', up: true });

describe('view state', () => {
  it('is offline until the link is up and Jarvis has said something', () => {
    expect(viewState(initialState())).toBe('offline');
    expect(viewState(up())).toBe('offline');
    const s = reduce(up(), bus(ev({ kind: 'state', state: 'listening' })));
    expect(viewState(s)).toBe('listening');
  });
  it('goes offline when the link drops but keeps what was shown', () => {
    let s = reduce(up(), bus(ev({ kind: 'state', state: 'speaking' })));
    s = reduce(s, bus(ev({ kind: 'now_playing', title: 'Midnight City', artist: 'M83', album: 'x', progress_ms: 0, duration_ms: 1000, is_playing: true })));
    s = reduce(s, { t: 'link', up: false });
    expect(viewState(s)).toBe('offline');
    expect(s.now?.title).toBe('Midnight City');
  });
  it('treats stopped as offline', () => {
    const s = reduce(up(), bus(ev({ kind: 'state', state: 'stopped' })));
    expect(viewState(s)).toBe('offline');
  });
  it('shows the prompt on confirm and the word for errors', () => {
    let s = reduce(up(), bus(ev({ kind: 'state', state: 'confirm', prompt: 'Close Discord?' }), 500));
    expect(lineFor(s)).toContain('Close Discord?');
    expect(s.confirmAt).toBe(500);
    s = reduce(s, bus(ev({ kind: 'state', state: 'confirm', prompt: 'Close Discord?' }), 900));
    expect(s.confirmAt).toBe(500); // same confirm: the wait counter keeps its start
    s = reduce(s, bus(ev({ kind: 'state', state: 'error', line: 'Microphone not found', word: 'Mic lost' })));
    expect(wordFor(s)).toBe('Mic lost');
    expect(s.confirmAt).toBeNull();
  });
});

describe('events', () => {
  it('keeps the reducer identity when nothing changed', () => {
    const s = reduce(up(), bus(ev({ kind: 'readout', cpu_pct: 18, gpu_c: 64 })));
    expect(reduce(s, bus(ev({ kind: 'readout', cpu_pct: 18, gpu_c: 64 })))).toBe(s);
    expect(reduce(s, bus(ev({ kind: 'level', bands: [] })))).toBe(s);
  });
  it('clears now playing on {none:true}', () => {
    let s = reduce(up(), bus(ev({ kind: 'now_playing', title: 'a', artist: 'b', album: 'c', progress_ms: 0, duration_ms: 10, is_playing: true })));
    s = reduce(s, bus(ev({ kind: 'now_playing', none: true })));
    expect(s.now).toBeNull();
  });
  it('steam with no game clears', () => {
    let s = reduce(up(), bus(ev({ kind: 'steam', game: 'HELLDIVERS 2', app_id: 553850, started_at: '2026-12-18T20:00:00Z' })));
    expect(s.steam?.game).toBe('HELLDIVERS 2');
    s = reduce(s, bus(ev({ kind: 'steam', game: null })));
    expect(s.steam).toBeNull();
  });
  it('ticks progress locally only while playing, never past the end', () => {
    const s = reduce(up(), bus(ev({ kind: 'now_playing', title: 'a', artist: 'b', album: 'c', progress_ms: 1000, duration_ms: 5000, is_playing: true }), 100));
    expect(progressNow(s, 600)).toBe(1500);
    expect(progressNow(s, 100000)).toBe(5000);
    const p = reduce(s, { t: 'playing', on: false, now: 600 });
    expect(progressNow(p, 9000)).toBe(1500);
  });
  it('command then reply makes one row; quiet replies are marked', () => {
    let s = reduce(up(), bus(ev({ kind: 'command', text: 'how long have I played today', route: 'claude', tool: 'steam_stats', ok: true, result: 'ok', seconds: 5.1 })));
    s = reduce(s, bus(ev({ kind: 'reply', text: 'About 1 hour 40 minutes on Steam today.', spoken: false, ts: '2026-12-18T21:52:01.000Z' })));
    expect(s.rows).toHaveLength(1);
    expect(s.rows[0].quiet).toBe(true);
    expect(s.rows[0].did).toContain('1 hour 40');
    expect(s.lines.some((l) => l.kind === 'quiet')).toBe(true);
  });
  it('failed commands show in the console as failed', () => {
    const s = reduce(up(), bus(ev({ kind: 'command', text: 'open foo', ok: false, result: 'No app called foo' })));
    expect(s.lines[0].kind).toBe('failed');
    expect(s.rows[0].ok).toBe(false);
  });
  it('console lines are capped', () => {
    let s = up();
    for (let i = 0; i < 700; i++) s = reduce(s, bus(ev({ kind: 'reply', text: 'x' + i, spoken: true, ts: new Date(2026, 11, 18, 12, 0, i % 60, i).toISOString() })));
    expect(s.lines.length).toBeLessThanOrEqual(500);
  });
  it('layout events set layout and pause', () => {
    const s = reduce(up(), { t: 'layout', ev: { layout: 'pill', paused: true, screen: 'Screen 2' } });
    expect([s.layout, s.paused, s.screen]).toEqual(['pill', true, 'Screen 2']);
  });
  it('history pages merge at the end and update hasMore', () => {
    let s = reduce(up(), bus(ev({ kind: 'command', text: 'skip', ts: '2026-12-18T21:52:00.000Z' })));
    s = reduce(s, { t: 'historyStart' });
    expect(s.loadingMore).toBe(true);
    s = reduce(s, { t: 'history', page: { items: [{ ts: '2026-12-18T21:00:00.000Z', text: 'open discord' }], more: false } });
    expect(s.rows.map((r) => r.said)).toEqual(['skip', 'open discord']);
    expect(s.hasMore).toBe(false);
    expect(s.loadingMore).toBe(false);
    expect(reduce(s, { t: 'historyStart' })).toBe(s); // nothing more: no request
  });
});

describe('events the page does not show', () => {
  it('leave the state alone', () => {
    const s = initialState();
    for (const kind of ['tile', 'something_new']) {
      const next = reduce(s, { t: 'bus', msg: { type: 'event', kind, action: 'toggle', seq: 1 } as never, now: 0 });
      expect(next).toBe(s);
    }
  });
});

describe('briefing', () => {
  it('is unknown until Jarvis says, then follows the event', () => {
    expect(initialState().briefing).toBeNull();
    const s = reduce(up(), bus(ev({ kind: 'briefing', ready: true, seen: false })));
    expect(s.briefing).toEqual({ ready: true, seen: false });
    const same = reduce(s, bus(ev({ kind: 'briefing', ready: true, seen: false })));
    expect(same).toBe(s);
    expect(reduce(s, bus(ev({ kind: 'briefing', ready: true, seen: true }))).briefing).toEqual({ ready: true, seen: true });
  });
});
