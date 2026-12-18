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
