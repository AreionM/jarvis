// A very small store: dispatch runs the reducer, subscribers are told once per animation frame.
import { reduce, initialState, type Action, type AppState } from './state';

export class Store {
  state: AppState = initialState();
  private subs = new Set<(s: AppState, prev: AppState) => void>();
  private pendingFrom: AppState | null = null;
  private scheduled = false;

  dispatch(a: Action): void {
    const next = reduce(this.state, a);
    if (next === this.state) return;
    if (!this.pendingFrom) this.pendingFrom = this.state;
    this.state = next;
    if (!this.scheduled) {
      this.scheduled = true;
      // rAF stops in hidden windows; a short timeout keeps state flowing there (views check visibility themselves).
      const run = () => this.flush();
      if (typeof document !== 'undefined' && !document.hidden) requestAnimationFrame(run);
      else setTimeout(run, 50);
    }
  }

  flush(): void {
    this.scheduled = false;
    const prev = this.pendingFrom ?? this.state;
    this.pendingFrom = null;
    for (const f of this.subs) f(this.state, prev);
  }

  subscribe(f: (s: AppState, prev: AppState) => void): () => void {
    this.subs.add(f);
    return () => this.subs.delete(f);
  }
}
