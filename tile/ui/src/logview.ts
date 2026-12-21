// The scrollable log: windowed (only ~16 row nodes exist), loads older pages at the end,
// and offers "Fix what I heard" on each row.
import { errorText, h, setText } from './dom';
import { hhmm, nearEnd, rowNote, windowRange, ROW_H, type Row } from './log';
import type { AppState } from './state';
import type { App } from './app';
import { teachAlias } from './actions';

export class LogView {
  el: HTMLElement;
  private box: HTMLElement;
  private space: HTMLElement;
  private win: HTMLElement;
  private foot: HTMLElement;
  private topRight: HTMLElement;
  private fix: HTMLElement | null = null;
  private rows: Row[] = [];
  private nodes = new Map<string, HTMLElement>();
  private lastSig = '';
  private raf = 0;
  private firstKey = '';
  private hasMore = true;
  private loading = false;
  private fixRow: Row | null = null;

  constructor(private app: App, opts: { height?: number; title?: string } = {}) {
    this.win = h('div', { class: 'win' });
    this.foot = h('div', { class: 'loadmore' });
    this.space = h('div', { class: 'space' }, this.win, this.foot);
    this.box = h('div', { class: 'logbox', attrs: { tabindex: 0, role: 'list', 'aria-label': 'Command log, scrollable' }, on: { scroll: () => this.schedule() } }, this.space);
    if (opts.height) this.box.style.height = `${opts.height}px`;
    this.topRight = h('div', { text: 'SCROLL FOR OLDER' });
    this.el = h('div', { class: 'logwrap' },
      h('div', { class: 'top' }, h('div', { class: 'sp', text: opts.title ?? 'LOG // TODAY' }), this.topRight),
      this.box);
  }

  update(s: AppState): void {
    this.rows = s.rows;
    this.hasMore = s.hasMore;
    this.loading = s.loadingMore;
    // Keep what the reader is looking at in place when new rows arrive on top.
    const first = s.rows[0]?.key ?? '';
    if (first !== this.firstKey) {
      if (this.box.scrollTop > 0 && this.firstKey) {
        const k = s.rows.findIndex((r) => r.key === this.firstKey);
        if (k > 0) this.box.scrollTop += k * ROW_H;
      }
      this.firstKey = first;
    }
    setText(this.topRight, !s.hasMore && s.rows.length ? 'END OF LOG' : 'SCROLL FOR OLDER');
    this.render();
  }

  private schedule(): void {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => { this.raf = 0; this.render(); });
  }

  private render(): void {
    const total = this.rows.length;
    const vh = this.box.clientHeight || 340;
    const top = this.box.scrollTop;
    const r = windowRange(top, vh, total);
    const sig = `${this.rows.length}:${this.rows[0]?.key}:${this.rows[0]?.did}:${this.rows[0]?.quiet}:${r.start}:${r.end}:${this.hasMore}:${this.loading}`;
    const footH = 30;
    this.space.style.height = `${total * ROW_H + footH}px`;
    if (sig !== this.lastSig) {
      this.lastSig = sig;
      this.win.style.transform = `translateY(${r.offset}px)`;
      const want: HTMLElement[] = [];
      const keep = new Set<string>();
      for (let i = r.start; i < r.end; i++) {
        const row = this.rows[i];
        keep.add(row.key);
        let n = this.nodes.get(row.key);
        if (!n) { n = this.makeRow(); this.nodes.set(row.key, n); }
        this.fillRow(n, row, i, total);
        want.push(n);
      }
      for (const [k, n] of this.nodes) if (!keep.has(k)) { n.remove(); this.nodes.delete(k); }
      want.forEach((n, i) => { if (this.win.children[i] !== n) this.win.insertBefore(n, this.win.children[i] ?? null); });
      this.foot.style.transform = `translateY(${total * ROW_H}px)`;
      this.foot.style.position = 'absolute';
      this.foot.style.top = '0';
      this.foot.style.left = '6px';
      setText(this.foot, this.loading ? 'LOADING OLDER FROM THE LOG FILE…' : !total ? 'NOTHING YET. SAY “HEY JARVIS”' : !this.hasMore ? 'THAT IS ALL THERE IS' : '');
    }
    if (total && this.hasMore && !this.loading && nearEnd(top, vh, total)) void this.app.loadMore();
  }

  private makeRow(): HTMLElement {
    const row = h('div', { class: 'row', attrs: { role: 'listitem' } },
      h('div', { class: 'tm' }),
      h('div', { class: 'mid' }, h('div', { class: 'did' }), h('div', { class: 'said' })),
      h('div', { class: 'tag', text: 'NOT SPOKEN' }),
      h('button', { class: 'fixbtn', text: 'FIX', attrs: { type: 'button', title: 'Fix what I heard', 'aria-label': 'Fix what I heard' } }));
    row.querySelector('.fixbtn')!.addEventListener('click', () => {
      const key = row.dataset.key;
      const r = this.rows.find((x) => x.key === key);
      if (r) this.openFix(r);
    });
    return row;
  }

  private fillRow(n: HTMLElement, r: Row, i: number, total: number): void {
    n.dataset.key = r.key;
    n.style.transform = '';
    n.setAttribute('aria-posinset', String(i + 1));
    n.setAttribute('aria-setsize', String(total));
    n.className = `row${r.quiet ? ' quiet' : ''}${r.ok ? '' : ' failed'}${r.followup ? ' followup' : ''}`;
    setText(n.children[0], hhmm(r.ts));
    const mid = n.children[1];
    setText(mid.children[0], r.did || r.said);
    const note = rowNote(r);
    setText(mid.children[1], [r.followup ? '↳ FOLLOW-UP' : '', r.said ? `“${r.said}”` : '', note].filter(Boolean).join(' · '));
    (n.children[2] as HTMLElement).hidden = !r.quiet;
    (n.children[3] as HTMLElement).hidden = !r.said;
  }

  // ---- Fix what I heard ----
  openFix(r: Row): void {
    this.closeFix();
    this.fixRow = r;
    const heard = h('input', { class: 'field', attrs: { id: 'fix-heard', value: r.said, 'aria-label': 'What Jarvis heard', spellcheck: 'false' } });
    const meant = h('input', { class: 'field', attrs: { id: 'fix-meant', placeholder: 'the game or app you said', 'aria-label': 'What you meant', spellcheck: 'false' } });
    const msg = h('div', { class: 'msg', attrs: { role: 'status', 'aria-live': 'polite' } });
    const save = h('button', { class: 'pbtn', text: 'Teach', attrs: { type: 'button' } });
    const cancel = h('button', { class: 'pbtn ghost', text: 'Cancel', attrs: { type: 'button' }, on: { click: () => this.closeFix() } });
    const submit = async () => {
      const a = heard.value.trim().toLowerCase();
      const b = meant.value.trim();
      msg.className = 'msg err';
      if (!a) return void (msg.textContent = 'Type what Jarvis heard.');
      if (!b) return void (msg.textContent = 'Type what you meant.');
      save.disabled = true;
      msg.className = 'msg';
      msg.textContent = 'Teaching…';
      try {
        await teachAlias(a, b);
        msg.textContent = `Done. “${a}” now means ${b}.`;
        setTimeout(() => this.closeFix(), 1800);
      } catch (e) {
        msg.className = 'msg err';
        msg.textContent = errorText(e);
        save.disabled = false;
      }
    };
    save.addEventListener('click', submit);
    const form = h('form', { class: 'fix', attrs: { 'aria-label': 'Fix what I heard' }, on: { submit: (e) => { e.preventDefault(); void submit(); }, keydown: (e) => { if (e.key === 'Escape') { e.stopPropagation(); this.closeFix(true); } } } },
      h('div', { class: 'ttl', text: 'FIX WHAT I HEARD' }),
      h('label', { class: 'k', text: 'HEARD', attrs: { for: 'fix-heard' } }), heard,
      h('label', { class: 'k', text: 'MEANT', attrs: { for: 'fix-meant' } }), meant,
      h('div', { class: 'acts' }, msg, cancel, save));
    this.fix = form;
    this.el.append(form);
    meant.focus();
  }

  closeFix(refocus = false): void {
    if (!this.fix) return;
    const row = this.fixRow;
    this.fix.remove();
    this.fix = null;
    this.fixRow = null;
    if (refocus && row) this.nodes.get(row.key)?.querySelector<HTMLElement>('.fixbtn')?.focus();
  }
}
