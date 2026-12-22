// The tile page: builds the DOM for the current layout once, then updates only what changed.
import { App, wantsFor } from './app';
import { icon, fmtElapsed, fmtTime, h, setAttr, setHidden, setText, swapIcon } from './dom';
import { Viz } from './viz';
import { LogView } from './logview';
import * as A from './actions';
import { openMenu } from './menu';
import { mountResizeGrips } from './resize';
import { edgeFor } from './drag';
import { openSourceMenu } from './sourcemenu';
import { lineFor, progressNow, viewState, wordFor, type AppState } from './state';
import type { Layout } from './types';

interface View { el: HTMLElement; update(s: AppState, tick: boolean): void; viz?: Viz; log?: LogView; dispose?(): void }
type Mk = (app: App) => View;

const nowMs = () => performance.now();

// ---------- small parts ----------
function iconBtn(name: string, label: string, onClick: () => void, extra = ''): HTMLButtonElement {
  return h('button', { class: `btn ${extra}`.trim(), attrs: { type: 'button', 'aria-label': label, title: label }, on: { click: onClick } }, icon(name));
}

/** Smaller / larger buttons for a form; the tooltips name where they go. */
function sizeBtns(cur: Layout, ...which: Array<'down' | 'up'>): HTMLButtonElement[] {
  return which.flatMap((w) => {
    const to = A.stepTarget(cur, w === 'down' ? -1 : 1);
    if (!to) return [];
    return [iconBtn(w === 'down' ? 'minus' : 'expand', `${w === 'down' ? 'Smaller' : 'Larger'}: ${A.FORM_NAMES[to]}`, () => void A.setLayout(to))];
  });
}
function art(size: '' | 's44' | 's64', mock: boolean) {
  const el = h('div', { class: `art ${size}`.trim(), attrs: { 'aria-hidden': 'true' } }, h('div', { class: 'sun' }), h('div', { class: 'sea' }));
  let img: HTMLImageElement | null = null;
  let last: string | null | undefined = undefined;
  return {
    el,
    update(url: string | null | undefined, has: boolean) {
      el.classList.toggle('none', !has || (!mock && !url));
      if (url === last) return;
      last = url;
      if (url) {
        if (!img) { img = h('img', { attrs: { alt: '', decoding: 'async' } }); img.addEventListener('error', () => img?.remove()); }
        if (img.getAttribute('src') !== url) img.setAttribute('src', url);
        if (!img.isConnected) el.append(img);
      } else img?.remove();
    },
  };
}

function statusText(s: AppState) { return { word: wordFor(s), line: lineFor(s) }; }

function readoutCells(s: AppState) {
  return {
    cpu: s.cpu == null ? ['—', ''] : [String(Math.round(s.cpu)), '%'],
    gpu: s.gpu == null ? ['—', ''] : [String(Math.round(s.gpu)), '°C'],
    link: s.linkMs == null ? ['—', ''] : [String(s.linkMs), 'MS'],
  };
}

function statCell(cls: string, label: string) {
  const v = h('span'); const u = h('small');
  const el = h('div', { class: `stat ${cls}` }, h('div', { class: 'v' }, v, u), h('div', { class: 'l', text: label }));
  return { el, set(val: string, unit: string) { setText(v, val); setText(u, unit); setHidden(u, !unit); el.classList.toggle('stale', !unit); } };
}

/** The follow-up window's drain bar: 3 px, cyan, shrinking over the window. Drawn locally from the state event
 *  (no pulsing); with reduced motion it steps once a second. Hidden outside a follow-up. */
function drainBar(cls = '') {
  const el = h('div', { class: `fu-bar ${cls}`.trim(), attrs: { 'aria-hidden': 'true' } });
  let at = -1;
  el.hidden = true;
  return {
    el,
    update(s: AppState) {
      const f = viewState(s) === 'followup' ? s.followup : null;
      setHidden(el, !f);
      if (!f) { at = -1; return; }
      if (f.at === at) return;
      at = f.at;
      el.style.setProperty('--fu-s', `${f.windowS}s`);
      el.style.setProperty('--fu-n', String(Math.max(1, Math.round(f.windowS))));
      el.replaceChildren(h('i'));  // a new element restarts the animation
    },
  };
}

function turnText(s: AppState, long = false): string {
  const f = s.followup;
  return f && viewState(s) === 'followup' ? (long ? `${f.turn} of ${f.max}` : `${f.turn} OF ${f.max}`) : '';
}

function steamModel(s: AppState) {
  const g = s.steam?.game;
  const d = s.steam?.download;
  return { game: g ?? '', running: !!g, time: g ? fmtElapsed(s.steam?.started_at, Date.now()) : '', downloading: !g && !!d, dlName: d?.name ?? '', dlPct: d?.pct == null ? 'WAITING' : `${d.pct}%` };
}

/** "SPOTIFY // NOW PLAYING" or "YOUTUBE // CHROME" (the app the browser source plays in). */
function sourceText(s: AppState): string {
  const n = s.now;
  if (!n) return 'MUSIC';
  const label = n.source_label || 'SPOTIFY';
  return `${label} // ${n.source === 'browser' ? (n.source_app || 'BROWSER') : 'NOW PLAYING'}`;
}

/** The label is a button: it opens the source menu. Its colour (and the card's left edge) follow the source. */
function sourceButton(cls: string, text = '') {
  const label = h('span', { class: 'lbl', text });
  const el = h('button', { class: `${cls} srcbtn`, attrs: { type: 'button', 'aria-haspopup': 'menu', 'aria-label': 'Choose the music source' }, on: { click: () => openSourceMenu(el, storeRef?.store.state.now ?? null) } }, label, h('span', { class: 'chev', text: ' ▾' }));
  return { el, set: (s: AppState, withTime = '', short = false) => { setText(label, (short ? (s.now?.source_label || 'MUSIC') : sourceText(s)) + withTime); } };
}

function stampSource(el: HTMLElement, s: AppState) { el.dataset.source = s.now?.source ?? 'spotify'; }

function songModel(s: AppState, t: number) {
  const n = s.now;
  if (!n) return { has: false, title: 'Nothing playing', artist: '', album: '', pct: 0, cur: '', dur: '', playing: false, url: null as string | null | undefined, vol: null as number | null | undefined };
  const p = progressNow(s, t);
  const pct = n.duration_ms ? Math.min(1, p / n.duration_ms) : 0;
  return { has: true, title: n.title, artist: n.artist, album: n.album, pct, cur: fmtTime(p), dur: fmtTime(n.duration_ms), playing: n.is_playing, url: n.art_url, vol: n.volume_pct };
}

function controls(s: AppState) {
  const prev = h('button', { class: 'ctl', attrs: { type: 'button', 'aria-label': 'Previous' }, on: { click: () => void A.media('previous') } }, icon('prev', 10), ' PREV');
  const play = h('button', { class: 'ctl main', attrs: { type: 'button' }, on: { click: () => void togglePlay() } }, icon('pause', 10), h('span'));
  const next = h('button', { class: 'ctl', attrs: { type: 'button', 'aria-label': 'Next' }, on: { click: () => void A.media('next') } }, 'NEXT ', icon('next', 10));
  const el = h('div', { class: 'controls' }, prev, play, next);
  void s;
  return {
    el,
    update(st: AppState, off: boolean) {
      const playing = !!st.now?.is_playing;
      swapIcon(play, playing ? 'pause' : 'play');
      setText(play.querySelector('span')!, playing ? ' PAUSE' : ' PLAY');
      setAttr(play, 'aria-label', playing ? 'Pause' : 'Play');
      for (const b of [prev, play, next]) b.disabled = off || !st.now;
    },
  };
}

let storeRef: App | null = null;
function togglePlay() {
  const app = storeRef!;
  const playing = !!app.store.state.now?.is_playing;
  app.store.dispatch({ t: 'playing', on: !playing, now: nowMs() });
  return A.media(playing ? 'pause' : 'play');
}

function volumeRow() {
  const range = h('input', { attrs: { type: 'range', min: 0, max: 100, step: 1, 'aria-label': 'Volume' } });
  const pct = h('div', { class: 'pct', text: '50%' });
  const el = h('div', { class: 'vol' }, icon('volume', 14), range, pct);
  let dragging = false;
  const paint = () => { range.style.setProperty('--p', `${range.value}%`); setText(pct, `${range.value}%`); };
  range.addEventListener('input', () => { dragging = true; paint(); A.setVolume(Number(range.value), false); });
  range.addEventListener('change', () => { dragging = false; A.setVolume(Number(range.value), true); });
  range.addEventListener('wheel', (e) => { e.preventDefault(); range.value = String(Math.max(0, Math.min(100, Number(range.value) + (e.deltaY < 0 ? 2 : -2)))); paint(); A.setVolume(Number(range.value), false); }, { passive: false });
  paint();
  return { el, set(v: number | null | undefined) { if (!dragging && v != null && String(v) !== range.value) { range.value = String(v); paint(); } } };
}

/** Opens today's briefing page without reading it out. A cyan dot while today's briefing is ready but not yet seen;
 * a red flash (and the reason as its tooltip) when it can't open. */
function briefingButton() {
  const LABEL = 'Open the briefing (not read out)';
  const dot = h('i', { class: 'bdot', attrs: { 'aria-hidden': 'true' } });
  let timer = 0;
  const el = iconBtn('brief', LABEL, () => {
    void A.openBriefing().then((r) => (r?.ok === false ? fail(r.message) : undefined), (e: unknown) => fail(e instanceof Error ? e.message : undefined));
  }, 'brief');
  el.append(dot);
  const fail = (msg?: string) => {
    el.classList.add('fail'); el.title = msg || 'The briefing could not open';
    clearTimeout(timer); timer = window.setTimeout(() => { el.classList.remove('fail'); el.title = LABEL; }, 4000);
  };
  let fresh: boolean | null = null;
  return {
    el,
    update(s: AppState) {
      const now = !!s.briefing?.ready && !s.briefing.seen;
      if (now === fresh) return;
      fresh = now;
      el.classList.toggle('fresh', now);
      el.setAttribute('aria-label', now ? `${LABEL}: today's is new` : LABEL);
    },
  };
}

/** A STOP chip that shows only while Jarvis speaks; a click cuts the reply off (request `stop_talking`).
 * It hides at once on click, and comes back only with the next spoken reply. */
function stopButton(extra = '') {
  let speaking = false; let clicked = false;
  const el = h('button', { class: `stopb ${extra}`.trim(), attrs: { type: 'button', 'aria-label': 'Stop talking', title: 'Stop talking' },
    on: { click: () => { clicked = true; el.hidden = true; void A.stopTalking().catch(() => undefined); } } }, icon('stop', 10), h('span', { text: 'STOP' }));
  el.hidden = true;
  return {
    el,
    update(s: AppState) {
      const now = viewState(s) === 'speaking';
      if (!now) clicked = false;
      if (now !== speaking || el.hidden !== (!now || clicked)) { speaking = now; el.hidden = !now || clicked; }
    },
  };
}

function viewStateOf(s: AppState) { return viewState(s); }

// ---------- layouts ----------
const mkFull: Mk = (app) => {
  const mock = app.bridge.mock;
  const link = statCell('link', 'VOICE LINK'); const cpu = statCell('cpu', 'CPU'); const gpu = statCell('gpu', 'GPU');
  const pinBtn = iconBtn('pin', 'Keep on top', () => void toggleTop(), '');
  const brief = briefingButton();
  const hdr = h('div', { class: 'hdr dragzone', attrs: { 'data-drag': '' } }, link.el, cpu.el, gpu.el, h('div', { class: 'sp' }), pinBtn,
    brief.el, iconBtn('console', 'Open console', () => void A.openConsole()), ...sizeBtns('full', 'down'));
  const word = h('div', { class: 'word' }); const line = h('div', { class: 'sline' });
  const turnTag = h('div', { text: 'SYS.01' }); const fu = drainBar();
  const vizEl = h('div', { class: 'viz', attrs: { 'aria-hidden': 'true' } });
  const stop = stopButton();
  const status = h('div', { class: 'status dragzone', attrs: { 'data-drag': '' } }, h('div', { class: 'top' }, h('div', { class: 'sp', text: 'JARVIS // STATUS' }), turnTag), stop.el, word, line, vizEl, fu.el);
  const viz = new Viz(vizEl, 40);

  const wait = h('div', { class: 'k' });
  const q = h('div', { class: 'q' });
  const yes = h('button', { class: 'ask', text: 'YES', attrs: { type: 'button' }, on: { click: () => void answer(true) } });
  const no = h('button', { class: 'ask no', text: 'NO', attrs: { type: 'button' }, on: { click: () => void answer(false) } });
  const confirm = h('div', { class: 'strip confirm', attrs: { role: 'alert' } }, h('div', { class: 'grow' }, wait, q), yes, no);
  const errText = h('span');
  const error = h('div', { class: 'strip error', attrs: { role: 'alert' } }, h('b', { text: 'PROBLEM // ' }), errText);
  const offline = h('div', { class: 'strip offline' }, h('b', { text: 'NO LINK // ' }), 'Showing the last known state. Start Jarvis from the tray or Start menu');

  const a = art('', mock);
  const srcBtn = sourceButton('src'); const src = srcBtn.el; const tm = h('div', { class: 'tm' });
  const sleepTag = h('div', { class: 'sleep-tag', attrs: { title: 'Sleep timer: the music stops then' } }); const heart = h('span', { class: 'heart', text: '♥ ', attrs: { 'aria-label': 'In your Liked Songs' } });
  const title = h('div', { class: 'song' }); const sub = h('div', { class: 'sub' });
  const barFill = h('i'); const pct = h('div', { class: 'pct' });
  const vol = volumeRow();
  const info = h('div', { class: 'info' }, h('div', { class: 'head' }, src, sleepTag, tm), h('div', { class: 'titlerow' }, heart, title), sub,
    h('div', { class: 'pgrid' }, h('div', { class: 'prog' }, h('div', { class: 'bar' }, barFill), pct), vol.el));
  const card = h('div', { class: 'card' }, a.el, info);
  const ctl = controls(app.store.state);
  const sName = h('div', { class: 'g' }); const sKick = h('div', { class: 'k' }); const sTime = h('div', { class: 't' });
  const steam = h('div', { class: 'steam' }, icon('steam', 18), h('div', { class: 'sp' }, sName, sKick), sTime);
  const media = h('div', { class: 'media' }, card, ctl.el, steam);

  const log = new LogView(app);
  const mkKey = (cap: string, label: string, f: () => void) => h('button', { attrs: { type: 'button', 'aria-label': label }, on: { click: f } }, h('span', { class: 'cap', text: cap }), ` ${label.toUpperCase()}`);
  const muteKey = mkKey('M', 'Mute', () => void A.muteListening(app.store.state.jarvis.state !== 'muted'));
  const keys = h('div', { class: 'keys dragzone', attrs: { 'data-drag': '' } }, mkKey('J', 'Talk', () => void A.talkNow()), muteKey, h('div', { class: 'hint', text: 'CTRL+ALT+KEY' }));
  const el = h('div', { class: 'tile cut layout-full' }, hdr, status, confirm, error, offline, media, log.el, keys);

  return {
    el, viz, log,
    update(s, tick) {
      const v = viewStateOf(s);
      const t = statusText(s);
      setText(word, t.word); setText(line, t.line);
      stop.update(s);
      setText(turnTag, turnText(s) || 'SYS.01'); turnTag.classList.toggle('fu-tag', !!turnText(s)); fu.update(s);
      const c = readoutCells(s);
      link.set(c.link[0], c.link[1]); cpu.set(c.cpu[0], c.cpu[1]); gpu.set(c.gpu[0], c.gpu[1]);
      pinBtn.classList.toggle('on', topOn);
      brief.update(s);
      setAttr(pinBtn, 'aria-pressed', String(topOn));
      setHidden(confirm, v !== 'confirm'); setHidden(error, v !== 'error'); setHidden(offline, v !== 'offline');
      if (v === 'confirm') {
        setText(q, s.jarvis.prompt || 'Are you sure?');
        const secs = s.confirmAt == null ? 0 : Math.max(0, Math.round((nowMs() - s.confirmAt) / 1000));
        setText(wait, `WAITING ${secs} S FOR YOUR ANSWER`);
      }
      if (v === 'error') { const w = s.jarvis.word ? s.jarvis.word.toUpperCase() : 'PROBLEM'; (error.firstChild as HTMLElement).textContent = `${w} // `; setText(errText, s.jarvis.line); }
      const off = v === 'offline';
      media.classList.toggle('dim', off);
      const m = songModel(s, nowMs());
      a.update(m.url, m.has);
      stampSource(el, s); srcBtn.set(s);
      setText(title, m.title); setText(sub, m.has ? [m.artist, m.album].filter(Boolean).join(' · ') : 'Play something in Spotify or a browser');
      const n = s.now; setHidden(heart, !(n?.liked)); setHidden(sleepTag, !n?.sleep_min); setText(sleepTag, n?.sleep_min ? `SLEEP ${n.sleep_min} MIN` : '');
      setText(tm, m.has ? (m.dur === '0:00' ? m.cur : `${m.cur} / ${m.dur}`) : '');
      barFill.style.transform = `scaleX(${m.pct.toFixed(3)})`;
      setText(pct, m.has ? `${Math.round(m.pct * 100)}%` : '');
      vol.set(m.vol);
      ctl.update(s, off);
      const sm = steamModel(s);
      steam.classList.toggle('idle', !sm.running && !sm.downloading);
      setText(sName, sm.running ? sm.game.toUpperCase() : sm.downloading ? sm.dlName.toUpperCase() : 'NO GAME RUNNING');
      setText(sKick, sm.running ? 'STEAM // RUNNING' : sm.downloading ? 'STEAM // DOWNLOADING' : 'STEAM');
      setText(sTime, sm.running ? sm.time : sm.downloading ? sm.dlPct : '');
      muteKey.classList.toggle('on', s.jarvis.state === 'muted');
      if (!tick) log.update(s);
    },
  };
};

const mkCompact: Mk = (app) => {
  const word = h('div', { class: 'word' }); const line = h('div', { class: 'sline' });
  const stop = stopButton();
  const top = h('div', { class: 'c-top dragzone', attrs: { 'data-drag': '' } }, h('div', { class: 'grow' }, word, line), stop.el, ...sizeBtns('compact', 'down', 'up'));
  const vizEl = h('div', { class: 'viz', attrs: { 'aria-hidden': 'true' } });
  const viz = new Viz(vizEl, 28);
  const a = art('s44', app.bridge.mock);
  const srcWord = h('div', { class: 'srcword' }); const t = h('div', { class: 'song' }); const sub = h('div', { class: 'sub' });
  const play = h('button', { class: 'btn s34 solid', attrs: { type: 'button' }, on: { click: () => void togglePlay() } }, icon('pause', 11));
  const fu = drainBar(); const el = h('div', { class: 'tile cut layout-compact' }, top, vizEl, fu.el, h('div', { class: 'c-song' }, a.el, h('div', { class: 't' }, srcWord, t, sub), play));
  return {
    el, viz,
    update(s) {
      stop.update(s); const x = statusText(s); setText(word, x.word); setText(line, x.line);
      const m = songModel(s, nowMs());
      a.update(m.url, m.has);
      fu.update(s); stampSource(el, s); setText(srcWord, s.now ? (s.now.source_label || 'SPOTIFY') : '');
      setText(t, m.title);
      const g = s.steam?.game;
      setText(sub, [m.artist, g ? `${g} running` : ''].filter(Boolean).join(' · '));
      swapIcon(play, m.playing ? 'pause' : 'play', 11);
      setAttr(play, 'aria-label', m.playing ? 'Pause' : 'Play');
      play.disabled = !m.has || viewStateOf(s) === 'offline';
    },
  };
};

const mkBanner: Mk = (app) => {
  const word = h('div', { class: 'word' }); const line = h('div', { class: 'sline' });
  const stop = stopButton('icon');
  const status = h('div', { class: 'b-cell b-status dragzone', attrs: { 'data-drag': '' } }, h('div', { class: 'kicker', text: 'JARVIS // STATUS' }), stop.el, word, line);
  const vizEl = h('div', { class: 'viz', attrs: { 'aria-hidden': 'true' } });
  const viz = new Viz(vizEl, 28);
  const a = art('s64', app.bridge.mock);
  const srcBtn = sourceButton('src'); const src = srcBtn.el; const title = h('div', { class: 'song' }); const artist = h('div', { class: 'sub' });
  const fill = h('i');
  const play = h('button', { class: 'btn s40 solid', attrs: { type: 'button' }, on: { click: () => void togglePlay() } }, icon('pause', 12));
  const song = h('div', { class: 'b-cell b-song' }, a.el, h('div', { class: 't' }, src, title, artist, h('div', { class: 'bar' }, fill)), play);
  const sName = h('div', { class: 'g' }); const sTime = h('div', { class: 't' }); const sKick = h('div', { class: 'kicker' });
  const steam = h('div', { class: 'b-cell b-steam' }, sKick, sName, sTime);
  const cpu = statCell('cpu', 'CPU'); const gpu = statCell('gpu', 'GPU'); const link = statCell('link', 'LINK');
  const read = h('div', { class: 'b-cell b-read dragzone', attrs: { 'data-drag': '' } }, cpu.el, gpu.el, link.el);
  const fu = drainBar('edge'); const el = h('div', { class: 'tile cut' }, status, h('div', { class: 'b-cell b-viz', attrs: { 'aria-hidden': 'true' } }, vizEl), song, steam, read, fu.el);
  return {
    el, viz,
    update(s) {
      stop.update(s); const x = statusText(s); setText(word, x.word); setText(line, x.line);
      const m = songModel(s, nowMs());
      a.update(m.url, m.has);
      fu.update(s); stampSource(el, s); srcBtn.set(s, m.has ? ` ${m.cur}` : '');
      setText(title, m.title); setText(artist, m.artist);
      fill.style.transform = `scaleX(${m.pct.toFixed(3)})`;
      swapIcon(play, m.playing ? 'pause' : 'play', 12);
      setAttr(play, 'aria-label', m.playing ? 'Pause' : 'Play');
      play.disabled = !m.has || viewStateOf(s) === 'offline';
      const sm = steamModel(s);
      setText(sKick, sm.running ? 'STEAM // RUNNING' : sm.downloading ? 'STEAM // DOWNLOADING' : 'STEAM');
      setText(sName, sm.running ? sm.game.toUpperCase() : sm.downloading ? sm.dlName.toUpperCase() : 'NO GAME'); setText(sTime, sm.running ? sm.time : sm.downloading ? sm.dlPct : '');
      const c = readoutCells(s);
      cpu.set(c.cpu[0], c.cpu[1]); gpu.set(c.gpu[0], c.gpu[1]); link.set(c.link[0], c.link[1]);
    },
  };
};

// A narrow strip (132 px) against the left or right edge: status, a small visualizer, the song with
// its controls, the game, and the CPU / GPU readout, stacked.
const mkSide: Mk = (app) => {
  const word = h('div', { class: 'word' });
  const stop = stopButton('wide');
  const status = h('div', { class: 's-cell s-status dragzone', attrs: { 'data-drag': '' } }, word, stop.el);
  const vizEl = h('div', { class: 'viz', attrs: { 'aria-hidden': 'true' } });
  const viz = new Viz(vizEl, 12);
  const a = art('s64', app.bridge.mock);
  const srcBtn = sourceButton('src'); const title = h('div', { class: 'song' }); const artist = h('div', { class: 'sub' });
  const fill = h('i');
  const mkCtl = (name: string, label: string, run: () => void) => h('button', { class: 'btn s30', attrs: { type: 'button', 'aria-label': label }, on: { click: run } }, icon(name, 11));
  const prev = mkCtl('prev', 'Previous', () => void A.media('previous'));
  const play = h('button', { class: 'btn s30 solid', attrs: { type: 'button' }, on: { click: () => void togglePlay() } }, icon('pause', 11));
  const next = mkCtl('next', 'Next', () => void A.media('next'));
  const song = h('div', { class: 's-cell s-song' }, srcBtn.el, h('div', { class: 's-art' }, a.el), title, artist, h('div', { class: 'bar' }, fill), h('div', { class: 's-ctl' }, prev, play, next));
  const sName = h('div', { class: 'g' }); const sKick = h('div', { class: 'kicker' });
  const steam = h('div', { class: 's-cell s-steam' }, sKick, sName);
  const cpu = statCell('cpu', 'CPU'); const gpu = statCell('gpu', 'GPU');
  const read = h('div', { class: 's-cell s-read dragzone', attrs: { 'data-drag': '' } }, cpu.el, gpu.el);
  const fu = drainBar();
  const el = h('div', { class: 'tile layout-side' }, status, h('div', { class: 's-viz', attrs: { 'aria-hidden': 'true' } }, vizEl), fu.el, song, steam, read);
  return {
    el, viz,
    update(s) {
      stop.update(s);
      const x = statusText(s); setText(word, viewState(s) === 'followup' ? 'Follow-up' : x.word);
      const m = songModel(s, nowMs());
      a.update(m.url, m.has);
      fu.update(s); stampSource(el, s); srcBtn.set(s, '', true);
      setText(title, m.title); setText(artist, m.artist);
      fill.style.transform = `scaleX(${m.pct.toFixed(3)})`;
      swapIcon(play, m.playing ? 'pause' : 'play', 11);
      setAttr(play, 'aria-label', m.playing ? 'Pause' : 'Play');
      for (const b of [prev, play, next]) b.disabled = !m.has || viewStateOf(s) === 'offline';
      const sm = steamModel(s);
      setText(sKick, sm.running ? `STEAM ${sm.time}` : sm.downloading ? `DOWNLOAD ${sm.dlPct}` : 'STEAM');
      setText(sName, sm.running ? sm.game.toUpperCase() : sm.downloading ? sm.dlName.toUpperCase() : 'NO GAME');
      const c = readoutCells(s);
      cpu.set(c.cpu[0], c.cpu[1]); gpu.set(c.gpu[0], c.gpu[1]);
    },
  };
};

const mkPill: Mk = () => {
  const word = h('div', { class: 'pword' }); const song = h('div', { class: 'pill-song' }); const fu = drainBar('edge');
  const stop = stopButton('icon');
  const el = h('div', { class: 'tile layout-pill dragzone', attrs: { 'data-drag': '' } }, word, song, stop.el, ...sizeBtns('pill', 'down', 'up'), fu.el);
  return {
    el,
    update(s) {
      stop.update(s);
      setText(word, wordFor(s));
      const n = s.now;
      stampSource(el, s); fu.update(s);
      setText(song, turnText(s, true) ? `Go ahead · ${turnText(s, true)}` : n ? `${n.source === 'browser' ? 'YT' : 'SPT'} · ${n.title} · ${n.artist}` : '');
    },
  };
};

const mkMini: Mk = () => {
  const word = h('div', { class: 'pword' }); const fu = drainBar('edge');
  const el = h('div', { class: 'tile layout-mini_pill dragzone', attrs: { 'data-drag': '' } }, h('div', { class: 'dot' }), word, fu.el);
  return { el, update(s) { setText(word, viewState(s) === 'followup' ? 'Ask more' : wordFor(s)); fu.update(s); } };
};

const MAKERS: Record<Layout, Mk> = { full: mkFull, compact: mkCompact, banner_top: mkBanner, banner_bottom: mkBanner, side_left: mkSide, side_right: mkSide, pill: mkPill, mini_pill: mkMini };

// ---------- always on top (kept locally; the shell owns the truth) ----------
let topOn = false;
async function toggleTop() {
  topOn = !topOn;
  try { await A.setTileSetting('always_on_top', topOn); } catch { topOn = !topOn; }
  appRef?.store.flush();
}
let appRef: App | null = null;
async function answer(yes: boolean) { await A.confirmAnswer(yes); }

// ---------- page ----------
export async function startTile(root: HTMLElement): Promise<App> {
  const app = new App(true);
  await app.start();
  appRef = storeRef = app;
  try { const ts = await A.tileSettings(); topOn = !!ts.always_on_top; } catch { /* default off */ }

  let view: View | null = null;
  let layout: Layout | null = null;

  const mount = (s: AppState) => {
    view?.viz?.dispose();
    view?.dispose?.();
    layout = s.layout;
    view = MAKERS[s.layout](app);
    view.el.dataset.state = viewState(s);
    view.el.classList.add(`layout-${s.layout}`);
    root.replaceChildren(view.el);
    wireWindow(view.el);
    view.update(s, false);
    syncViz(s);
  };

  const syncViz = (s: AppState) => {
    const on = app.active && wantsFor(s.layout).levels;
    if (!on) view?.viz?.stop();
  };

  const render = (s: AppState) => {
    if (s.layout !== layout) return mount(s);
    const st = viewState(s);
    if (view!.el.dataset.state !== st) view!.el.dataset.state = st;
    view!.update(s, false);
    if (!app.active) view!.viz?.stop();
    else if (st === 'muted' || st === 'asleep' || st === 'offline' || st === 'error') view!.viz?.setBands([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
  };

  app.store.subscribe((s) => render(s));
  app.onLevels((b) => { if (app.active && view?.viz) view.viz.setBands(b); });
  app.onTick(() => { if (app.active && view) view.update(app.store.state, true); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) view?.viz?.stop(); });
  mount(app.store.state);
  mountResizeGrips(app);
  app.sync();
  return app;
}

/** Drag from any zone marked data-drag; right-click anywhere opens the menu. */
function wireWindow(el: HTMLElement) {
  let edge: 'top' | 'bottom' | 'left' | 'right' | null = null;
  const stopPrev = () => { if (edge) { edge = null; void A.dockPreview(null); } };
  let lastDown = 0; let lastX = 0; let lastY = 0;
  el.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    const t = e.target as HTMLElement;
    if (t.closest('button, input, select, textarea, a, .logbox, .fix') || !t.closest('[data-drag]')) return;
    // Double press on the dragging area: the full tile, and back. The window drag only starts once the mouse
    // has moved a few pixels (below), so a plain click or double-click never enters Windows' drag loop,
    // which would swallow the second press.
    const now = performance.now();
    if (now - lastDown < 400 && Math.abs(e.clientX - lastX) < 8 && Math.abs(e.clientY - lastY) < 8 && appRef) {
      lastDown = 0;
      void A.toggleFull(appRef.store.state.layout);
      return;
    }
    lastDown = now; lastX = e.clientX; lastY = e.clientY;
    const sx = e.screenX; const sy = e.screenY;
    let started = false;
    const move = (m: MouseEvent) => {
      if (!started) {
        if (Math.hypot(m.screenX - sx, m.screenY - sy) < 4) return;
        started = true;
        void A.startDrag();
      }
      // The real shell samples the cursor itself and knows every screen. This page only knows the screen the
      // window is mostly on, so with the cursor over a neighbouring screen it asked for a dock the shell would
      // never offer (and the release then docked on the wrong screen). Only the mock needs this preview.
      if (!appRef?.bridge.mock) return;
      const e2 = edgeFor(window.screenY + m.clientY, (screen as unknown as { availTop?: number }).availTop ?? 0, screen.availHeight, undefined,
        { x: window.screenX + m.clientX, left: (screen as unknown as { availLeft?: number }).availLeft ?? 0, width: screen.availWidth });
      if (e2 !== edge) { edge = e2; void A.dockPreview(e2); }
    };
    const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); stopPrev(); };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  });
  el.addEventListener('contextmenu', (e) => { e.preventDefault(); void openMenu(e.clientX, e.clientY, appRef!, topOn, async () => { await toggleTop(); }); });
}
