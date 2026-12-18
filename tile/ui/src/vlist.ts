// A fixed-row-height windowed list, for the console. Builds only the rows in view.
import { h } from './dom';
import { windowRange, nearEnd } from './log';

export class VList<T> {
  el: HTMLElement;
  private space: HTMLElement;
  private win: HTMLElement;
  private items: T[] = [];
  private raf = 0;
  private sig = '';
  onNearEnd: (() => void) | null = null;

  constructor(private rowH: number, private fill: (node: HTMLElement, item: T, i: number) => void, label: string) {
    this.win = h('div', { class: 'win' });
    this.space = h('div', { class: 'space' }, this.win);
    this.el = h('div', { class: 'logbox vl', attrs: { tabindex: 0, role: 'list', 'aria-label': label }, on: { scroll: () => this.schedule() } }, this.space);
  }

  set(items: T[], sig: string): void {
    this.items = items;
    this.render(sig);
  }

  private schedule(): void {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => { this.raf = 0; this.render(this.sig + 's', true); });
  }

  private render(sig: string, scrolled = false): void {
    const vh = this.el.clientHeight || 360;
    const r = windowRange(this.el.scrollTop, vh, this.items.length, this.rowH, 4);
    const key = `${sig}:${r.start}:${r.end}`;
    this.space.style.height = `${this.items.length * this.rowH}px`;
    if (key !== this.sig || scrolled) {
      this.sig = sig.replace(/s$/, '');
      this.win.style.transform = `translateY(${r.offset}px)`;
      const need = r.end - r.start;
      while (this.win.children.length < need) this.win.append(h('div', { class: 'vrow', attrs: { role: 'listitem' } }));
      while (this.win.children.length > need) this.win.lastElementChild!.remove();
      for (let i = 0; i < need; i++) this.fill(this.win.children[i] as HTMLElement, this.items[r.start + i], r.start + i);
    }
    if (this.onNearEnd && nearEnd(this.el.scrollTop, vh, this.items.length, this.rowH)) this.onNearEnd();
  }
}
