// Headless-Chrome CDP driver for tests/test_e2e_browser.py.
//
// The Python test owns the real backend (a temp SQLite store behind a
// local HTTP bridge) and sends JSON commands on stdin, one per line.
// This driver owns the browser: it launches Chrome with a throwaway
// profile, connects to the page target over the DevTools WebSocket and
// performs real input (mouse, keys, HTML5 drag) and DOM evaluation.
//
// Only Node built-ins are used (Node 22+ ships a global WebSocket and
// fetch), so the suite adds no npm or PyPI dependency.
//
// Protocol: one JSON object per line on stdout, {"id", "ok", "result"}
// or {"id", "ok": false, "error"}. Chrome's DevTools events are handled
// internally; uncaught exceptions and console errors are buffered and
// drained by the "errors" command.

import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const chromePath = process.argv[2];
const startUrl = process.argv[3] || 'about:blank';

// A 1x1 transparent PNG: tile hosts are fulfilled with this so the suite
// is fast and offline-safe and no network error reaches the console.
const TRANSPARENT_PNG =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=';

const TILE_PATTERNS = [
  { urlPattern: '*://tile.openstreetmap.org/*' },
  { urlPattern: '*://*.tile.openstreetmap.org/*' },
  { urlPattern: '*://server.arcgisonline.com/*' },
  { urlPattern: '*://*.arcgisonline.com/*' },
];

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

class CDP {
  constructor(ws) {
    this.ws = ws;
    this.nextId = 1;
    this.pending = new Map();
    this.eventWaiters = new Map();
    this.errors = [];
    ws.addEventListener('message', (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (err) {
        return;
      }
      if (msg.id !== undefined) {
        const entry = this.pending.get(msg.id);
        if (!entry) return;
        this.pending.delete(msg.id);
        if (msg.error) entry.reject(new Error(JSON.stringify(msg.error)));
        else entry.resolve(msg.result);
        return;
      }
      this.onEvent(msg);
    });
  }

  onEvent(msg) {
    const { method, params } = msg;
    if (method === 'Runtime.exceptionThrown') {
      const details = params.exceptionDetails || {};
      this.errors.push({
        kind: 'exception',
        text: details.text || '',
        description:
          (details.exception && details.exception.description) || '',
        url: details.url || '',
        line: details.lineNumber,
      });
    } else if (method === 'Runtime.consoleAPICalled' && params.type === 'error') {
      this.errors.push({
        kind: 'console',
        text: (params.args || [])
          .map((a) =>
            a.value !== undefined
              ? String(a.value)
              : a.description || a.type || ''
          )
          .join(' '),
      });
    } else if (
      method === 'Log.entryAdded' &&
      params.entry &&
      params.entry.level === 'error' &&
      params.entry.source === 'javascript'
    ) {
      this.errors.push({ kind: 'log', text: params.entry.text || '' });
    } else if (method === 'Fetch.requestPaused') {
      this.onFetch(params);
    }
    const waiters = this.eventWaiters.get(method);
    if (waiters && waiters.length) {
      waiters.shift()(params);
    }
  }

  onFetch(params) {
    const url = (params.request && params.request.url) || '';
    const isTile = /tile\.openstreetmap\.org|arcgisonline\.com/.test(url);
    const command = isTile ? 'Fetch.fulfillRequest' : 'Fetch.continueRequest';
    const payload = isTile
      ? {
          requestId: params.requestId,
          responseCode: 200,
          responseHeaders: [
            { name: 'Content-Type', value: 'image/png' },
            { name: 'Access-Control-Allow-Origin', value: '*' },
          ],
          body: TRANSPARENT_PNG,
        }
      : { requestId: params.requestId };
    this.send(command, payload).catch(() => {});
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      try {
        this.ws.send(JSON.stringify({ id, method, params }));
      } catch (err) {
        this.pending.delete(id);
        reject(err);
        return;
      }
      setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error('CDP timeout: ' + method));
        }
      }, 30000);
    });
  }

  waitEvent(method, timeout = 15000) {
    return new Promise((resolve, reject) => {
      const waiters = this.eventWaiters.get(method) || [];
      const waiter = (params) => {
        clearTimeout(timer);
        resolve(params);
      };
      waiters.push(waiter);
      this.eventWaiters.set(method, waiters);
      const timer = setTimeout(() => {
        const list = this.eventWaiters.get(method) || [];
        const index = list.indexOf(waiter);
        if (index >= 0) list.splice(index, 1);
        reject(new Error('timeout waiting for ' + method));
      }, timeout);
    });
  }

  async evaluate(expression) {
    const reply = await this.send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
      userGesture: true,
    });
    if (reply.exceptionDetails) {
      const details = reply.exceptionDetails;
      throw new Error(
        'JS exception: ' +
          ((details.exception && details.exception.description) || details.text)
      );
    }
    return reply.result ? reply.result.value : undefined;
  }

  async waitFor(expression, timeout = 5000, interval = 40) {
    const deadline = Date.now() + timeout;
    let last;
    for (;;) {
      try {
        last = await this.evaluate(expression);
      } catch (err) {
        last = false;
      }
      if (last) return last;
      if (Date.now() >= deadline) {
        throw new Error(
          'waitFor timed out: ' + expression + ' (last=' + JSON.stringify(last) + ')'
        );
      }
      await sleep(interval);
    }
  }

  async navigate(url) {
    const loaded = this.waitEvent('Page.loadEventFired', 20000);
    await this.send('Page.navigate', { url });
    await loaded;
    return null;
  }

  async reload() {
    const loaded = this.waitEvent('Page.loadEventFired', 20000);
    await this.send('Page.reload', { ignoreCache: true });
    await loaded;
    return null;
  }

  async elementCenter(selector, index = 0) {
    const expression =
      '(() => {' +
      ' const els = document.querySelectorAll(' + JSON.stringify(selector) + ');' +
      ' const el = els[' + index + '];' +
      ' if (!el) return null;' +
      " if (typeof el.scrollIntoView === 'function') el.scrollIntoView({block:'nearest', inline:'nearest'});" +
      ' const r = el.getBoundingClientRect();' +
      ' if (!r || r.width === 0 || r.height === 0) return {empty: true};' +
      ' return {x: r.left + r.width / 2, y: r.top + r.height / 2, width: r.width, height: r.height};' +
      '})()';
    return this.evaluate(expression);
  }

  async mouseMoved(x, y) {
    await this.send('Input.dispatchMouseEvent', {
      type: 'mouseMoved',
      x,
      y,
      button: 'none',
      buttons: 0,
    });
  }

  async mouseClick(x, y) {
    await this.send('Input.dispatchMouseEvent', {
      type: 'mouseMoved',
      x,
      y,
      button: 'none',
      buttons: 0,
    });
    await this.send('Input.dispatchMouseEvent', {
      type: 'mousePressed',
      x,
      y,
      button: 'left',
      buttons: 1,
      clickCount: 1,
    });
    await this.send('Input.dispatchMouseEvent', {
      type: 'mouseReleased',
      x,
      y,
      button: 'left',
      buttons: 0,
      clickCount: 1,
    });
  }

  async click(selector, index = 0) {
    const point = await this.elementCenter(selector, index);
    if (!point) throw new Error('element not found: ' + selector + '[' + index + ']');
    if (point.empty) throw new Error('element has no box: ' + selector + '[' + index + ']');
    await this.mouseClick(point.x, point.y);
    return point;
  }

  async key({ key, code, vk = 0, modifiers = 0 }) {
    const base = { modifiers, key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk };
    await this.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...base });
    await this.send('Input.dispatchKeyEvent', { type: 'keyUp', ...base });
    return null;
  }
}

async function waitForBrowserWsUrl(getBuffer, timeout = 20000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    const match = /DevTools listening on (ws:\/\/[^\s]+)/.exec(getBuffer());
    if (match) return match[1];
    if (Date.now() >= deadline) {
      throw new Error('Chrome did not report a DevTools endpoint');
    }
    await sleep(50);
  }
}

async function findPageTarget(port, timeout = 20000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    try {
      const response = await fetch('http://127.0.0.1:' + port + '/json/list');
      const targets = await response.json();
      const page = targets.find(
        (t) => t.type === 'page' && t.webSocketDebuggerUrl
      );
      if (page) return page;
    } catch (err) {
      // Chrome may not be listening yet.
    }
    if (Date.now() >= deadline) {
      throw new Error('no page target appeared');
    }
    await sleep(100);
  }
}

async function main() {
  const userDataDir = mkdtempSync(join(tmpdir(), 'set-geo-e2e-'));
  const chrome = spawn(
    chromePath,
    [
      '--headless=new',
      '--remote-debugging-port=0',
      '--window-size=1100,820',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--disable-dev-shm-usage',
      '--disable-extensions',
      '--disable-background-networking',
      '--no-sandbox',
      '--user-data-dir=' + userDataDir,
      startUrl,
    ],
    { stdio: ['ignore', 'ignore', 'pipe'] }
  );

  let stderrBuffer = '';
  chrome.stderr.on('data', (chunk) => {
    stderrBuffer += chunk.toString();
  });

  let closed = false;
  const removeProfileDir = () => {
    try {
      rmSync(userDataDir, { recursive: true, force: true });
    } catch (err) {
      // best effort
    }
  };
  const killChrome = () => {
    try {
      chrome.kill('SIGKILL');
    } catch (err) {
      // already gone
    }
  };
  const cleanupSync = () => {
    killChrome();
    removeProfileDir();
  };
  const cleanupAndExit = async () => {
    if (closed) return;
    closed = true;
    killChrome();
    // Give Chrome a moment to release the profile files, then remove the
    // temp profile; a SIGKILLed child can hold them briefly.
    for (let attempt = 0; attempt < 10; attempt += 1) {
      if (chrome.exitCode !== null) break;
      await sleep(100);
    }
    for (let attempt = 0; attempt < 3; attempt += 1) {
      removeProfileDir();
      await sleep(100);
    }
    process.exit(0);
  };

  process.on('exit', cleanupSync);
  process.on('SIGTERM', () => {
    cleanupAndExit();
  });

  let ws;
  let cdp;
  try {
    const browserWsUrl = await waitForBrowserWsUrl(() => stderrBuffer);
    const port = new URL(browserWsUrl).port;
    const page = await findPageTarget(port);
    ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true });
      ws.addEventListener('error', () => reject(new Error('CDP websocket error')), {
        once: true,
      });
    });
    cdp = new CDP(ws);
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('DOM.enable');
    await cdp.send('Log.enable');
    await cdp.send('Fetch.enable', { patterns: TILE_PATTERNS });
  } catch (err) {
    process.stdout.write(
      JSON.stringify({ id: 0, ok: false, error: 'startup failed: ' + err.message }) + '\n'
    );
    cleanupSync();
    process.exit(1);
  }

  process.stdout.write(
    JSON.stringify({ id: 0, ok: true, userDataDir: userDataDir }) + '\n'
  );

  const handle = async (command) => {
    switch (command.cmd) {
      case 'eval':
        return cdp.evaluate(command.expression);
      case 'waitFor':
        return cdp.waitFor(command.expression, command.timeout, command.interval);
      case 'navigate':
        return cdp.navigate(command.url);
      case 'reload':
        return cdp.reload();
      case 'click':
        return cdp.click(command.selector, command.index || 0);
      case 'mouseMoved':
        return cdp.mouseMoved(command.x, command.y);
      case 'mouseClick':
        return cdp.mouseClick(command.x, command.y);
      case 'key':
        return cdp.key(command);
      case 'errors': {
        const drained = cdp.errors.slice();
        return drained;
      }
      case 'clearErrors':
        cdp.errors.length = 0;
        return null;
      case 'sleep':
        await sleep(command.ms);
        return null;
      case 'close':
        try {
          await cdp.send('Browser.close');
        } catch (err) {
          // Browser may already be closing.
        }
        return null;
      default:
        throw new Error('unknown command: ' + command.cmd);
    }
  };

  const rl = createInterface({ input: process.stdin });
  let chain = Promise.resolve();
  rl.on('line', (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    chain = chain.then(async () => {
      let command;
      try {
        command = JSON.parse(trimmed);
      } catch (err) {
        process.stdout.write(
          JSON.stringify({ id: null, ok: false, error: 'bad JSON command' }) + '\n'
        );
        return;
      }
      try {
        const result = await handle(command);
        process.stdout.write(
          JSON.stringify({ id: command.id, ok: true, result: result === undefined ? null : result }) + '\n'
        );
      } catch (err) {
        process.stdout.write(
          JSON.stringify({ id: command.id, ok: false, error: String(err && err.message || err) }) + '\n'
        );
      }
      if (command.cmd === 'close') {
        cleanupAndExit();
      }
    });
  });
  rl.on('close', () => {
    cleanupAndExit();
  });
}

main().catch((err) => {
  process.stdout.write(
    JSON.stringify({ id: 0, ok: false, error: 'fatal: ' + err.message }) + '\n'
  );
  process.exit(1);
});
