// The visualizer: 12 bands in, N bars out. The animation loop runs only while levels are arriving
// or the bars are still settling; when everything is at rest no frame is requested.
const IDLE = 0.06;
const HOLD_MS = 400;

export class Viz {
  private bars: HTMLElement[];
  private cur: Float32Array;
  private target: Float32Array;
  private raf = 0;
  private lastLevelAt = 0;
  private reduced: boolean;
  private freeze: boolean;

  constructor(readonly el: HTMLElement, n: number) {
    this.bars = Array.from({ length: n }, () => document.createElement('i'));
    el.replaceChildren(...this.bars);
    this.cur = new Float32Array(n).fill(IDLE);
    this.target = new Float32Array(n).fill(IDLE);
    this.reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    this.freeze = document.documentElement.dataset.freeze === '1';
  }

  /** Bands (0..1) from a `level` event. */
  setBands(b: number[]): void {
    const n = this.bars.length;
    const m = b.length;
    if (!m) return;
    for (let i = 0; i < n; i++) {
      const p = n === 1 ? 0 : (i * (m - 1)) / (n - 1);
      const a = Math.floor(p);
      const c = Math.min(m - 1, a + 1);
      const v = b[a] + (b[c] - b[a]) * (p - a);
      this.target[i] = Math.max(IDLE, Math.min(1, v));
    }
    this.lastLevelAt = performance.now();
    this.start();
  }

  start(): void {
    if (!this.raf) this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  /** Stop drawing (hidden or paused) and rest the bars. */
  stop(): void {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    this.target.fill(IDLE);
    this.cur.fill(IDLE);
    this.paint(true);
  }

  private frame(now: number): void {
    this.raf = 0;
    if (!this.freeze && now - this.lastLevelAt > HOLD_MS) this.target.fill(IDLE);
    const k = this.reduced ? 1 : 0.4;
    let moving = false;
    for (let i = 0; i < this.cur.length; i++) {
      const d = this.target[i] - this.cur[i];
      if (Math.abs(d) > 0.004) { this.cur[i] += d * k; moving = true; } else this.cur[i] = this.target[i];
    }
    this.paint(false);
    const live = !this.freeze && now - this.lastLevelAt <= HOLD_MS;
    if (moving || live) this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  private painted: number[] = [];
  private paint(force: boolean): void {
    for (let i = 0; i < this.bars.length; i++) {
      const v = Math.round(this.cur[i] * 200) / 200;
      if (force || this.painted[i] !== v) { this.bars[i].style.transform = `scaleY(${v})`; this.painted[i] = v; }
    }
  }

  dispose(): void { if (this.raf) cancelAnimationFrame(this.raf); this.raf = 0; }
}
