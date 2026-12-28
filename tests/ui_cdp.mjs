// Drives headless Chrome over --remote-debugging-pipe. Node 18, no packages.
import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const BROWSERS = [process.env.CHROME_PATH, 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', '/usr/bin/google-chrome', '/usr/bin/chromium'];

// Ends a process started here, with its own children only.
export function killTree(proc) {
  if (!proc || proc.exitCode !== null) return;
  if (process.platform === 'win32') { try { execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' }); } catch { /* already gone */ } } else proc.kill('SIGKILL');
}

export async function launch(profile) {
  const exe = BROWSERS.find((p) => p && existsSync(p));
  if (!exe) throw new Error('Chrome or Edge not found; set CHROME_PATH');
  const proc = spawn(exe, ['--headless=new', '--remote-debugging-pipe', `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-extensions', '--disable-background-networking', '--disable-component-update', '--disable-sync', '--lang=th-TH', '--window-size=1280,900', 'about:blank'],
  { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
  let id = 0, buf = Buffer.alloc(0);
  const wait = new Map(), handlers = [];
  proc.stdio[3].on('error', () => {});
  proc.stdio[4].on('data', (d) => {
    buf = Buffer.concat([buf, d]);
    for (let i = buf.indexOf(0); i >= 0; i = buf.indexOf(0)) {
      const m = JSON.parse(buf.subarray(0, i).toString('utf8'));
      buf = buf.subarray(i + 1);
      if (m.id) { const w = wait.get(m.id); wait.delete(m.id); if (m.error) w?.no(new Error(`${w.method}: ${m.error.message}`)); else w?.ok(m.result); } else handlers.forEach((fn) => fn(m));
    }
  });
  proc.on('exit', () => { for (const w of wait.values()) w.no(new Error('browser exited')); });
  const send = (method, params = {}, sessionId) => new Promise((ok, no) => {
    wait.set(++id, { ok, no, method });
    proc.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0');
  });
  return { proc, send, on: (fn) => handlers.push(fn) };
}

const KEYS = { Enter: [13, '\r'], Escape: [27], Tab: [9], Backspace: [8], Delete: [46], ArrowUp: [38], ArrowDown: [40], End: [35], Home: [36], a: [65] };

export class Page {
  constructor(browser, base) { Object.assign(this, { b: browser, base, inflight: new Set(), problems: [], failed: [], cov: new Map(), sources: new Map(), drags: [], intercept: null, dialogs: 0 }); }

  static async open(browser, base) {
    const p = new Page(browser, base);
    const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
    p.session = (await browser.send('Target.attachToTarget', { targetId, flatten: true })).sessionId;
    browser.on((m) => { if (m.sessionId === p.session) p.event(m.method, m.params); });
    for (const d of ['Page', 'Runtime', 'Network', 'Log', 'Profiler', 'DOM']) await p.send(d + '.enable');
    await p.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.__printed=0;window.print=()=>{window.__printed++};' });
    await p.send('Profiler.startPreciseCoverage', { callCount: true, detailed: true });
    await p.send('Emulation.setFocusEmulationEnabled', { enabled: true });
    await p.size(1280, 900);
    return p;
  }

  send(method, params) { return this.b.send(method, params, this.session); }

  event(name, e) {
    if (name === 'Network.requestWillBeSent') this.inflight.add(e.requestId);
    else if (name === 'Network.loadingFinished' || name === 'Network.loadingFailed') this.inflight.delete(e.requestId);
    else if (name === 'Network.responseReceived' && e.response.status >= 400) this.failed.push(`${e.response.status} ${e.response.url}`);
    else if (name === 'Runtime.exceptionThrown') this.problems.push('exception: ' + (e.exceptionDetails.exception?.description || e.exceptionDetails.text));
    else if (name === 'Runtime.consoleAPICalled' && e.type === 'error') this.problems.push('console.error: ' + e.args.map((a) => a.description || a.value).join(' '));
    else if (name === 'Log.entryAdded' && e.entry.level === 'error' && e.entry.source !== 'network') this.problems.push('log: ' + e.entry.text);
    else if (name === 'Input.dragIntercepted') this.drags.push(e.data);
    else if (name === 'Page.javascriptDialogOpening') { this.dialogs++; this.send('Page.handleJavaScriptDialog', { accept: true }).catch(() => {}); } else if (name === 'Fetch.requestPaused') {
      const act = this.intercept?.(e.request);
      const go = act ? (act.delay ? sleep(act.delay).then(() => this.send('Fetch.continueRequest', { requestId: e.requestId }))
        : this.send('Fetch.fulfillRequest', { requestId: e.requestId, responseCode: act.status || 200, responseHeaders: [{ name: 'Content-Type', value: 'application/json' }], body: Buffer.from(act.body).toString('base64') }))
        : this.send('Fetch.continueRequest', { requestId: e.requestId });
      go.catch(() => {});
    }
  }

  // Answers chosen API calls from the test, or delays them: fn(request) returns {status, body}, {delay} or nothing.
  async hook(fn) { this.intercept = fn; await (fn ? this.send('Fetch.enable', { patterns: [{ urlPattern: '*/api/*' }] }) : this.send('Fetch.disable')); }

  async eval(fn, ...args) {
    const r = await this.send('Runtime.evaluate', { expression: `(${fn})(...${JSON.stringify(args)})`, awaitPromise: true, returnByValue: true, userGesture: true });
    if (r.exceptionDetails) throw new Error('page: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    return r.result.value;
  }

  async idle(quiet = 60, timeout = 15000) {
    const end = Date.now() + timeout;
    let since = Date.now();
    await sleep(20);
    while (Date.now() < end) {
      if (this.inflight.size) since = Date.now();
      else if (Date.now() - since >= quiet) return;
      await sleep(10);
    }
    throw new Error('requests did not finish');
  }

  async until(what, fn, ...args) {
    const end = Date.now() + 5000;
    for (;;) {
      const v = await this.eval(fn, ...args).catch((e) => { if (Date.now() > end) throw e; return null; });
      if (v) return v;
      if (Date.now() > end) throw new Error('timed out waiting for ' + what);
      await sleep(40);
    }
  }

  // ---- coverage: a character is covered when any snapshot ran it
  async snapshot() {
    const { result } = await this.send('Profiler.takePreciseCoverage');
    for (const s of result) {
      const m = /^http:\/\/[^/]+\/(\w+\.js)$/.exec(s.url);
      if (!m) continue;
      if (!this.sources.has(m[1])) this.sources.set(m[1], await (await fetch(s.url)).text());
      const now = new Uint8Array(this.sources.get(m[1]).length);
      for (const f of s.functions) for (const r of f.ranges) now.fill(r.count > 0 ? 1 : 0, r.startOffset, r.endOffset);
      const all = this.cov.get(m[1]) || new Uint8Array(now.length);
      now.forEach((v, i) => { if (v) all[i] = 1; });
      this.cov.set(m[1], all);
    }
  }

  async load(path) {
    await this.snapshot();
    await this.send('Page.navigate', { url: 'about:blank' });
    await sleep(50);
    this.inflight.clear();
    await this.send('Page.navigate', { url: this.base + path });
    await this.idle(150);
  }

  async reload() { await this.snapshot(); this.inflight.clear(); await this.send('Page.reload'); await sleep(80); await this.idle(150); }
  async hash(h) { await this.eval((x) => { location.hash = x; }, h); await this.idle(); }
  async back() {
    const { currentIndex, entries } = await this.send('Page.getNavigationHistory');
    await this.send('Page.navigateToHistoryEntry', { entryId: entries[currentIndex - 1].id });
    await this.idle();
  }

  async size(width, height) { await this.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width < 700 }); }

  async shot(name) {
    if (!process.env.UI_SHOTS) return;
    mkdirSync(process.env.UI_SHOTS, { recursive: true });
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(process.env.UI_SHOTS, name + '.png'), Buffer.from(data, 'base64'));
  }

  // ---- real input. target: css selector, or [css, visible text], or [css, text, index]
  async point(target, scroll = true) {
    const [css, txt = null, nth = 0] = Array.isArray(target) ? target : [target];
    return this.until(`clickable ${css} ${txt ?? ''}`, (c, t, n, sc) => {
      const name = (e) => (e.innerText || e.getAttribute('aria-label') || '').trim();
      const seen = [...document.querySelectorAll(c)].filter((e) => e.getClientRects().length && !e.disabled);
      const same = t === null ? seen : seen.filter((e) => name(e) === t);
      const el = (same.length || t === null ? same : seen.filter((e) => name(e).includes(t)))[n];
      if (!el) return null;
      if (sc) el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      const r = el.getBoundingClientRect();
      const mid = (a, b, max) => (Math.max(a, 0) + Math.min(b, max)) / 2;      // middle of the visible part
      const x = mid(r.left, r.right, innerWidth), y = mid(r.top, r.bottom, innerHeight);
      const top = document.elementFromPoint(x, y);
      return top && (el === top || el.contains(top) || top.contains(el)) ? { x, y } : null;
    }, css, txt, nth, scroll);
  }

  mouse(type, p, extra = {}) { return this.send('Input.dispatchMouseEvent', { type, x: p.x, y: p.y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1, ...extra }); }
  async click(target) {
    const p = await this.point(target);
    await this.mouse('mouseMoved', p, { button: 'none', buttons: 0, clickCount: 0 });
    await this.mouse('mousePressed', p);
    await this.mouse('mouseReleased', p);
    await this.idle();
  }

  async press(key, modifiers = 0) {
    const [code, txt] = KEYS[key];
    const e = { key, code: key, windowsVirtualKeyCode: code, modifiers };
    if (key === 'a' && modifiers === 2) e.commands = ['selectAll'];
    await this.send('Input.dispatchKeyEvent', { type: txt ? 'keyDown' : 'rawKeyDown', text: txt, ...e });
    await this.send('Input.dispatchKeyEvent', { type: 'keyUp', ...e });
  }

  async keys(s) {
    for (const ch of String(s)) {
      await this.send('Input.dispatchKeyEvent', { type: 'keyDown', text: ch, key: ch });
      await this.send('Input.dispatchKeyEvent', { type: 'keyUp', key: ch });
    }
  }

  // Clicks into a field, replaces its content by typing, and optionally leaves it with Tab.
  async fill(target, value, leave = true) {
    await this.click(target);
    await this.press('a', 2);
    if (value === '') await this.press('Delete'); else await this.keys(value);
    if (leave) { await this.press('Tab'); await this.idle(); }
  }

  // Selects and date fields: Chrome draws their pop-ups outside the page, so the value is set and "change" fired.
  async choose(target, value) {
    const [css, , nth = 0] = Array.isArray(target) ? target : [target];
    await this.eval((c, v, n) => { const e = document.querySelectorAll(c)[n]; e.focus(); e.value = v; e.dispatchEvent(new Event('change', { bubbles: true })); }, css, value, nth);
    await this.idle();
  }

  async drag(from, to) {
    await this.send('Input.setInterceptDrags', { enabled: true });
    this.drags = [];
    const a = await this.point(from), b = await this.point(to, false);
    await this.mouse('mousePressed', a);
    for (let i = 1; i <= 4; i++) await this.mouse('mouseMoved', { x: a.x + i * 6, y: a.y + i * 3 });
    for (let i = 0; i < 40 && !this.drags.length; i++) await sleep(25);
    if (!this.drags.length) throw new Error('drag did not start');
    const data = this.drags[0];
    for (const [type, p] of [['dragEnter', a], ['dragOver', a], ['dragOver', b], ['dragOver', b], ['drop', b]]) await this.send('Input.dispatchDragEvent', { type, x: p.x, y: p.y, data });
    await this.mouse('mouseReleased', b);
    await this.send('Input.setInterceptDrags', { enabled: false });
    await this.idle();
  }

  text(css) { return this.eval((c) => [...document.querySelectorAll(c)].map((e) => e.innerText.trim()), css); }
  async one(css) { return (await this.text(css))[0]; }
  count(css) { return this.eval((c) => document.querySelectorAll(c).length, css); }
  value(css) { return this.eval((c) => document.querySelector(c)?.value, css); }
}

// Per file: lines with code, how many ran, and what did not.
export function coverageReport(page) {
  const out = [];
  for (const [file, src] of [...page.sources].sort()) {
    const cov = page.cov.get(file);
    let at = 0, lines = 0, hit = 0, chars = 0, ran = 0;
    const missed = [], partial = [];
    src.split('\n').forEach((l, i) => {
      const code = [];
      for (let k = 0; k < l.length; k++) if (/[^\s{}();,]/.test(l[k])) code.push(at + k);
      const comment = l.trim().startsWith('//');
      if (code.length && !comment) {
        const on = code.filter((k) => cov[k]).length;
        lines++; chars += code.length; ran += on;
        if (on) hit++; else missed.push(i + 1);
        if (on && on < code.length) {
          const parts = [];
          for (let k = at; k < at + l.length; k++) if (!cov[k]) { let e = k; while (e < at + l.length && !cov[e]) e++; const t = src.slice(k, e).trim(); if (/\w/.test(t)) parts.push(t.length > 90 ? t.slice(0, 87) + '...' : t); k = e; }
          if (parts.length) partial.push([i + 1, parts]);
        }
      }
      at += l.length + 1;
    });
    out.push({ file, lines, hit, missed, partial, chars: ran / chars });
  }
  return out;
}
