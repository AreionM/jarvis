// The notice window: newest on top, three at most, ordinary ones fade after about 6 s,
// confirm and error ones stay until answered or fixed. The window never takes focus (the shell sees to that).
import { getBridge } from './bridge';
import { command } from './bridge';
import { confirmAnswer } from './actions';
import { h, setText } from './dom';
import { hhmm } from './log';
import { addNotice, dismiss, expire, FADE_MS, LOOKS, nextExpiry, type Shown } from './notices';
import type { BusMessage, Notice } from './types';

export async function startNotices(root: HTMLElement): Promise<void> {
  const b = await getBridge();
  let stack: Shown[] = [];
  let timer = 0;
  const nodes = new Map<string, HTMLElement>();

  const card = (n: Shown): HTMLElement => {
    const k = LOOKS[n.level] ?? LOOKS.done;
    const yes = h('button', { class: 'ask', text: 'YES', attrs: { type: 'button' }, on: { click: () => void answer(n.id, true) } });
    const no = h('button', { class: 'ask no', text: 'NO', attrs: { type: 'button' }, on: { click: () => void answer(n.id, false) } });
    const bar = h('i');
    if (n.until !== null) bar.style.animationDuration = `${FADE_MS}ms`; else bar.style.animation = 'none';
    const el = h('div', { class: 'notice', attrs: { role: n.level === 'confirm' || n.level === 'error' ? 'alert' : 'status', 'data-id': n.id } },
      h('div', { class: 'nhead' }, h('div', { class: 'sp', text: k.label }), h('div', { class: 'ntime', text: hhmm(n.ts ?? new Date().toISOString()) })),
      h('div', { class: 'ntitle', text: n.title }),
      n.text ? h('div', { class: 'ntext', text: n.text }) : null,
      k.ask ? h('div', { class: 'nask' }, yes, no, h('div', { class: 'orsay', text: 'or say it' })) : null,
      h('div', { class: 'nbar' }, bar));
    el.style.setProperty('--nc', k.c); el.style.setProperty('--ni', k.ink); el.style.setProperty('--nbg', k.bg); el.style.setProperty('--nl', k.line); el.style.setProperty('--nt', k.track);
    return el;
  };

  async function answer(id: string, yes: boolean): Promise<void> {
    stack = dismiss(stack, id);
    render();
    await confirmAnswer(yes);
  }

  function render(): void {
    // add/replace
    const ids = new Set(stack.map((s) => s.id));
    for (const [id, el] of nodes) {
      if (!ids.has(id)) {
        nodes.delete(id);
        el.classList.add('out');
        setTimeout(() => el.remove(), 260);
      }
    }
    stack.forEach((n, i) => {
      let el = nodes.get(n.id);
      if (!el || el.dataset.at !== String(n.at)) {
        const fresh = card(n);
        fresh.dataset.at = String(n.at);
        if (el) el.replaceWith(fresh); else root.prepend(fresh);
        el = fresh;
        nodes.set(n.id, el);
      }
      const want = [...root.children].filter((c) => !c.classList.contains('out'));
      if (want[i] !== el) root.insertBefore(el, want[i] ?? null);
    });
    schedule();
    const n = nodes.size;
    void command(n ? 'notice_size' : 'notice_empty', n ? { width: 340, height: Math.ceil(root.getBoundingClientRect().height) } : {});
  }

  function schedule(): void {
    clearTimeout(timer);
    const at = nextExpiry(stack);
    if (at !== null) timer = window.setTimeout(() => { stack = expire(stack, Date.now()); render(); }, Math.max(0, at - Date.now()));
  }

  const add = (n: Notice) => { stack = addNotice(stack, n, Date.now()); render(); };
  b.listen('notice', (n: Notice) => add(n));
  // If this window also hears the bus: a confirm answered by voice should clear its notice.
  b.listen('bus', (m: BusMessage) => {
    if (m.type === 'event' && m.kind === 'state' && m.state !== 'confirm') {
      const had = stack.some((s) => s.level === 'confirm');
      if (had) { stack = stack.filter((s) => s.level !== 'confirm'); render(); }
    }
  });
  void setText;
}
