// Small DOM helpers. No framework: views build their nodes once and update the few that change.
type Child = Node | string | null | undefined | false;
interface Props {
  class?: string;
  text?: string;
  attrs?: Record<string, string | number | boolean | undefined>;
  on?: { [E in keyof HTMLElementEventMap]?: (ev: HTMLElementEventMap[E]) => void };
}

export function h<K extends keyof HTMLElementTagNameMap>(tag: K, props: Props = {}, ...kids: Child[]): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  if (props.class) el.className = props.class;
  if (props.text != null) el.textContent = props.text;
  if (props.attrs) for (const [k, v] of Object.entries(props.attrs)) if (v !== undefined && v !== false) el.setAttribute(k, v === true ? '' : String(v));
  if (props.on) for (const [k, f] of Object.entries(props.on)) el.addEventListener(k, f as EventListener);
  for (const c of kids) if (c) el.append(c);
  return el;
}

/** Set text only when it changed: avoids pointless layout work. */
export function setText(el: Element, text: string): void {
  if (el.textContent !== text) el.textContent = text;
}
export function setAttr(el: Element, name: string, v: string | null): void {
  if (v === null) { if (el.hasAttribute(name)) el.removeAttribute(name); }
  else if (el.getAttribute(name) !== v) el.setAttribute(name, v);
}
export function setHidden(el: HTMLElement, hidden: boolean): void {
  if (el.hidden !== hidden) el.hidden = hidden;
}

const ICONS: Record<string, string> = {
  pin: '<path d="M12 17v5M5 17h14l-2-4V4H7v9z"/>',
  console: '<path d="M4 5h16v14H4zM8 10l3 2-3 2M13 15h3"/>',
  stop: '<path d="M7 7h10v10H7z" fill="currentColor"/>',
  brief: '<path d="M4 5h13v14H6a2 2 0 01-2-2zM17 9h3v8a2 2 0 01-2 2M7 9h7M7 13h7M7 16h4"/>',
  minus: '<path d="M5 12h14"/>',
  expand: '<path d="M4 9V4h5M20 15v5h-5M4 4l6 6M20 20l-6-6"/>',
  up: '<path d="M6 15l6-6 6 6"/>',
  steam: '<path d="M6 12h4M8 10v4M15 11h.01M18 13h.01"/><rect x="2" y="6" width="20" height="12" rx="2"/>',
  volume: '<path d="M4 9h4l5-4v14l-5-4H4zM16 9a4 4 0 010 6"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.3-4.3"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/>',
};
const FILLED: Record<string, string> = {
  prev: '<path d="M6 5h2v14H6zM20 5v14L9 12z"/>',
  next: '<path d="M16 5h2v14h-2zM4 5v14l11-7z"/>',
  pause: '<path d="M6 4h4v16H6zM14 4h4v16h-4z"/>',
  play: '<path d="M7 4v16l13-8z"/>',
};

export function icon(name: string, size = 14): SVGSVGElement {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  if (FILLED[name]) { svg.setAttribute('fill', 'currentColor'); svg.innerHTML = FILLED[name]; }
  else { svg.setAttribute('fill', 'none'); svg.setAttribute('stroke', 'currentColor'); svg.setAttribute('stroke-width', '2'); svg.innerHTML = ICONS[name] ?? ''; }
  return svg;
}

export function swapIcon(btn: Element, name: string, size = 10): void {
  const old = btn.querySelector('svg');
  if (old && old.dataset.n === name) return;
  const n = icon(name, size);
  n.dataset.n = name;
  if (old) old.replaceWith(n); else btn.prepend(n);
}

export function fmtTime(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

export function fmtElapsed(startIso: string | null | undefined, nowMs: number): string {
  if (!startIso) return '';
  const t = Date.parse(startIso);
  if (Number.isNaN(t)) return '';
  const mins = Math.floor((nowMs - t) / 60000);
  if (mins < 1) return 'STARTING';
  const h = Math.floor(mins / 60);
  return h ? `${h} H ${mins % 60} M` : `${mins} M`;
}

/** A readable message from a failed call: Tauri commands reject with a plain string, not an Error. */
export function errorText(e: unknown): string {
  if (e instanceof Error && e.message) return e.message;
  if (typeof e === 'string' && e.trim()) return e;
  return 'That did not work.';
}
