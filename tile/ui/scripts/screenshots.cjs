// Screenshots of the built mock UI: every layout x state, plus console, settings, notices and extras.
// Usage: npm run build && npm run screenshots   (Chromium must already be installed; nothing is downloaded.)
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const dist = path.join(__dirname, '..', 'dist');
const out = path.join(__dirname, '..', 'screenshots');
const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.txt': 'text/plain' };
const LAYOUTS = { full: [420, 1000], compact: [320, 300], banner_top: [1192, 140], banner_bottom: [1192, 140], side_left: [132, 760], side_right: [132, 760], pill: [320, 80], mini_pill: [160, 80] };
const STATES = ['listening', 'working', 'speaking', 'confirm', 'muted', 'asleep', 'offline', 'error'];

const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://x');
  const file = path.join(dist, u.pathname === '/' ? 'index.html' : u.pathname);
  if (!file.startsWith(dist) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { 'content-type': types[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
});

(async () => {
  fs.mkdirSync(out, { recursive: true });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}/`;
  const browser = await chromium.launch();
  const problems = [];
  const open = async (url, w, h, opts = {}) => {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, ...opts });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => problems.push(`${url}: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error') problems.push(`${url}: ${m.text()}`); });
    await page.goto(base + url);
    await page.waitForTimeout(450);
    return { page, ctx };
  };
  const shot = async (page, name, sel) => { await (sel ? page.locator(sel).first() : page).screenshot({ path: path.join(out, name + '.png') }); };

  for (const [layout, [w, h]] of Object.entries(LAYOUTS)) {
    for (const state of STATES) {
      const { page, ctx } = await open(`index.html?layout=${layout}&state=${state}&freeze=1`, w, h);
      await shot(page, `tile-${layout}-${state}`, '.tile');
      await ctx.close();
    }
  }
  // extras
  let t = await open('index.html?layout=full&state=listening&freeze=1&quiet=1', 420, 1000);
  await t.page.hover('.card'); await t.page.waitForTimeout(250);
  await shot(t.page, 'x-full-volume-hover', '.tile');
  await t.page.locator('.row .fixbtn').nth(2).click({ force: true });
  await t.page.waitForTimeout(150);
  await shot(t.page, 'x-full-fix-form', '.tile');
  await t.page.keyboard.press('Escape');
  await t.page.mouse.click(300, 250, { button: 'right' }); await t.page.waitForTimeout(150);
  await t.page.hover('.menu .host'); await t.page.waitForTimeout(100);
  await shot(t.page, 'x-full-menu', null);
  await t.page.keyboard.press('Escape');
  await t.page.locator('.logbox').evaluate((e) => { e.scrollTop = e.scrollHeight; }); await t.page.waitForTimeout(400);
  await t.page.locator('.logbox').evaluate((e) => { e.scrollTop = e.scrollHeight; }); await t.page.waitForTimeout(400);
  const nodeCount = await t.page.locator('.logbox .row').count();
  const total = await t.page.evaluate(() => document.querySelector('.logbox .space').style.height);
  console.log(`log after paging: ${nodeCount} row nodes in the DOM, list height ${total}`);
  await shot(t.page, 'x-full-log-scrolled', '.tile');
  await t.ctx.close();

  t = await open('index.html?layout=full&state=listening&freeze=1&nomusic=1&nogame=1', 420, 1000); await shot(t.page, 'x-full-nothing-playing', '.tile'); await t.ctx.close();
  t = await open('index.html?layout=compact&state=listening&freeze=1&notices=done', 320, 300); await shot(t.page, 'x-compact-menu', null); await t.ctx.close();
  for (const tab of ['all', 'commands', 'timings', 'settings']) {
    t = await open(`console.html#${tab}`, 480, 720); if (tab === 'settings') await t.page.waitForTimeout(300); await shot(t.page, `console-${tab}`, null); await t.ctx.close();
  }
  // Settings: pages, search, the changed list, errors, the restart bar, and the narrow window.
  t = await open('console.html#settings', 760, 560);
  await shot(t.page, 'console-settings-wide', null);
  await t.page.click('.snav[data-group="Wake word"]');
  await t.page.fill('#f-jarvis-wake-threshold', '0.95'); await t.page.keyboard.press('Enter'); await t.page.waitForTimeout(200);
  await shot(t.page, 'console-settings-errors', null);
  await t.page.fill('.ssearch', 'volume'); await t.page.waitForTimeout(100);
  await shot(t.page, 'console-settings-search', null);
  await t.page.fill('.ssearch', ''); await t.page.click('.chip >> text=Changed'); await t.page.waitForTimeout(100);
  await shot(t.page, 'console-settings-changed', null);
  await t.page.click('.chip >> text=Changed');
  await t.page.click('.snav[data-group="Speech recognition"]'); await t.page.click('.frow[data-key="stt.engine"] .segb[data-v="whisper"]'); await t.page.waitForTimeout(150);
  await shot(t.page, 'console-settings-restart', null);
  await t.ctx.close();
  t = await open('console.html#settings', 480, 720);
  await t.page.fill('.ssearch', 'mic'); await t.page.waitForTimeout(100);
  await shot(t.page, 'console-settings-narrow', null);
  await t.ctx.close();
  t = await open('notice.html?notices=done,spotify,confirm,error,quiet,steam', 360, 400); await t.page.waitForTimeout(200); await shot(t.page, 'notices-stack', null);
  const n = await t.page.locator('.notice:not(.out)').count();
  console.log(`notice stack size after 6 sent: ${n}`);
  await t.page.waitForTimeout(6600);
  console.log(`after 6.6 s: ${await t.page.locator('.notice:not(.out)').count()} (confirm/error stay)`);
  await t.ctx.close();
  t = await open('index.html?layout=full&state=listening&freeze=1', 420, 1000, { reducedMotion: 'reduce' }); await shot(t.page, 'x-full-reduced-motion', '.tile'); await t.ctx.close();

  await browser.close(); server.close();
  if (problems.length) { console.log('PROBLEMS:\n' + [...new Set(problems)].join('\n')); process.exitCode = 1; }
  else console.log('no page errors or console errors');
})();
