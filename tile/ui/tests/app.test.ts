// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';

// A window opened after the link came up (the console) must still show the live state.
describe('App start in a late window', () => {
  it('reads link state and replays the backlog', async () => {
    const calls: string[] = [];
    const tauri = {
      core: {
        invoke: vi.fn(async (cmd: string, args?: { name?: string }) => {
          calls.push(args?.name ? `${cmd}:${args.name}` : cmd);
          if (cmd === 'current_layout') return { layout: 'full', screen: '', link_up: true };
          if (cmd === 'bus_backlog') return [
            { type: 'event', kind: 'state', state: 'listening', ts: 1 },
            { type: 'event', kind: 'level', bands: [1] },
          ];
          return { ok: true };
        }),
      },
      event: { listen: vi.fn(async () => () => {}) },
    };
    (window as unknown as { __TAURI__: unknown }).__TAURI__ = tauri;
    const { App } = await import('../src/app');
    const app = new App(false);
    await app.start();
    expect(app.store.state.linkUp).toBe(true);
    expect(app.store.state.jarvis.state).toBe('listening');
    expect(calls).toContain('bus_backlog');
  });
});

describe('wantsFor', () => {
  it('gives real booleans even for a layout it does not know', async () => {
    const { wantsFor } = await import('../src/app');
    const w = wantsFor('weird' as never);
    expect(typeof w.levels).toBe('boolean');
  });
});

describe('tile step events', () => {
  it('step one form along the ladder, in the tile window only', async () => {
    vi.resetModules();
    const sent: unknown[] = [];
    let busCb: (m: unknown) => void = () => {};
    (window as unknown as { __TAURI__: unknown }).__TAURI__ = {
      core: {
        invoke: vi.fn(async (cmd: string, args?: { name?: string; args?: unknown }) => {
          if (cmd === 'current_layout') return { layout: 'compact', screen: '', link_up: false };
          if (args?.name === 'set_layout' || cmd === 'set_layout') sent.push(args);
          return { ok: true };
        }),
      },
      event: { listen: vi.fn(async (ev: string, cb: (e: { payload: unknown }) => void) => { if (ev === 'bus') busCb = (m) => cb({ payload: m }); return () => {}; }) },
    };
    const { App } = await import('../src/app');
    const app = new App(true);
    await app.start();
    busCb({ type: 'event', kind: 'tile', action: 'step', dir: -1 });
    await new Promise((r) => setTimeout(r, 0));
    expect(JSON.stringify(sent)).toContain('pill');
    expect(JSON.stringify(sent)).not.toContain('mini_pill');
    sent.length = 0;
    const consoleApp = new App(false);
    await consoleApp.start();
    busCb({ type: 'event', kind: 'tile', action: 'step', dir: 1 });
    await new Promise((r) => setTimeout(r, 0));
    expect(sent).toEqual([]);
  });
});
