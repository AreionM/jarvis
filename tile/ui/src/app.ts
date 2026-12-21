// Wires the bridge (shell or mock) to the store, and owns the timers and the "wants".
// Nothing runs while the window is hidden or the shell says paused.
import { getBridge, request, type Bridge } from './bridge';
import { stepLayout } from './actions';
import { Store } from './store';
import { oldestTs, PAGE_SIZE } from './log';
import type { BusMessage, HistoryPage, Layout, LayoutEvent } from './types';

export interface Wants { levels: boolean; now: boolean; readout: boolean; ping: boolean }

export function wantsFor(layout: Layout): Wants {
  switch (layout) {
    case 'full': return { levels: true, now: true, readout: true, ping: true };
    case 'compact': return { levels: true, now: true, readout: false, ping: false };
    case 'banner_top':
    case 'banner_bottom': return { levels: true, now: true, readout: true, ping: true };
    case 'side_left':
    case 'side_right': return { levels: true, now: true, readout: true, ping: true };
    case 'pill': return { levels: false, now: true, readout: false, ping: false };
    case 'mini_pill': return { levels: false, now: false, readout: false, ping: false };
    default: return { levels: true, now: true, readout: true, ping: true }; // an unknown layout: show everything
  }
}

export class App {
  store = new Store();
  bridge!: Bridge;
  private levelSubs = new Set<(bands: number[]) => void>();
  private sent: Partial<Wants> = {};
  private tickTimer = 0;
  private pingTimer = 0;
  private tickSubs = new Set<() => void>();
  /** When false (console), no wants are sent and no timers run. */
  tileMode: boolean;

  constructor(tileMode: boolean) { this.tileMode = tileMode; }

  async start(): Promise<void> {
    this.bridge = await getBridge();
    const b = this.bridge;
    b.listen('bus', (msg: BusMessage) => {
      if (msg.type === 'event' && msg.kind === 'level') {
        for (const f of this.levelSubs) f(msg.bands);
        return;
      }
      // "Make the tile bigger": one step along the size ladder from the form shown now. Only live
      // events, only in the tile window (a backlog replay or the console must not resize it again).
      if (this.tileMode && msg.type === 'event' && msg.kind === 'tile' && msg.action === 'step') {
        if (msg.dir === 1 || msg.dir === -1) void stepLayout(this.store.state.layout, msg.dir).catch(() => undefined);
        return;
      }
      this.store.dispatch({ t: 'bus', msg, now: performance.now() });
    });
    b.listen('link', (p: { up: boolean }) => this.setLink(!!p.up));
    b.listen('layout', (p: LayoutEvent) => { this.store.dispatch({ t: 'layout', ev: p }); this.sync(); });
    document.addEventListener('visibilitychange', () => this.sync());
    this.store.subscribe((s, prev) => { if (s.linkUp !== prev.linkUp || s.paused !== prev.paused || s.layout !== prev.layout || !!s.now?.is_playing !== !!prev.now?.is_playing || !!s.steam !== !!prev.steam || s.jarvis.state !== prev.jarvis.state) this.sync(); });
    // The shell sends `layout` and `link` as they change. A window opened later (the console)
    // missed them, so ask for the current state and replay what Jarvis has sent so far.
    try {
      const l = await b.invoke<(LayoutEvent & { link_up?: boolean }) | null>('current_layout');
      if (l && typeof l === 'object') {
        this.store.dispatch({ t: 'layout', ev: l });
        if (typeof l.link_up === 'boolean') this.setLink(l.link_up);
      }
    } catch { /* older shell: the event will come */ }
    if (this.store.state.linkUp) {
      try {
        const backlog = await b.invoke<BusMessage[]>('bus_backlog');
        for (const msg of Array.isArray(backlog) ? backlog : []) {
          if (msg && !(msg.type === 'event' && msg.kind === 'level')) this.store.dispatch({ t: 'bus', msg, now: performance.now() });
        }
      } catch { /* nothing to replay */ }
    }
    this.sync();
  }

  private setLink(up: boolean): void {
    if (up === this.store.state.linkUp) return;
    if (!up) this.sent = {};
    this.store.dispatch({ t: 'link', up });
  }

  /** Visible, not paused. */
  get active(): boolean { return !document.hidden && !this.store.state.paused; }

  onLevels(f: (bands: number[]) => void): () => void { this.levelSubs.add(f); return () => this.levelSubs.delete(f); }
  onTick(f: () => void): void { this.tickSubs.add(f); }

  /** Called whenever something that decides what to ask for or what timers to run has changed. */
  sync(): void {
    const s = this.store.state;
    const on = this.active && s.linkUp;
    if (this.tileMode) {
      const w = wantsFor(s.layout);
      // Always a real true/false: Jarvis refuses {on: undefined}.
      this.setWant('levels', 'want_levels', on && !!w.levels);
      this.setWant('now', 'want_now_playing', on && !!w.now);
      this.setWant('readout', 'want_readout', on && !!w.readout);
      const needPing = on && w.ping;
      if (needPing && !this.pingTimer) { void this.ping(); this.pingTimer = window.setInterval(() => void this.ping(), 5000); }
      if (!needPing && this.pingTimer) { clearInterval(this.pingTimer); this.pingTimer = 0; }
    }
    const needTick = this.active && (!!s.now?.is_playing || !!s.steam || s.jarvis.state === 'confirm');
    if (needTick && !this.tickTimer) this.tickTimer = window.setInterval(() => { for (const f of this.tickSubs) f(); }, 1000);
    if (!needTick && this.tickTimer) { clearInterval(this.tickTimer); this.tickTimer = 0; }
  }

  private setWant(k: keyof Wants, name: string, on: boolean): void {
    if (this.sent[k] === on) return;
    this.sent[k] = on;
    void request(name, { on }).catch(() => { this.sent[k] = undefined; });
  }

  private async ping(): Promise<void> {
    const t0 = performance.now();
    try { await request('ping'); this.store.dispatch({ t: 'ping', ms: Math.max(1, Math.round(performance.now() - t0)) }); }
    catch { this.store.dispatch({ t: 'ping', ms: null }); }
  }

  async loadMore(): Promise<void> {
    const s = this.store.state;
    if (s.loadingMore || !s.hasMore || !s.linkUp) return;
    this.store.dispatch({ t: 'historyStart' });
    try {
      const page = await request<HistoryPage>('history', { before: oldestTs(s.rows) ?? undefined, limit: PAGE_SIZE });
      this.store.dispatch({ t: 'history', page });
    } catch {
      this.store.dispatch({ t: 'historyFail' });
    }
  }
}
