/* Isolated multi-port UI regression. Physical serial ports are never opened. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

async function main() {
  const root = path.resolve(__dirname, '..');
  const output = process.env.SERIAL_TEST_ARTIFACTS;
  if (output) fs.mkdirSync(output, { recursive: true });
  const fixture = spawn(path.join(root, '.venv-build/Scripts/python.exe'), ['-m', 'tests.serial_browser_fixture'],
    { cwd: root, windowsHide: true });
  let browser, context, base;
  try {
    base = await new Promise((resolve, reject) => {
      let buffer = '';
      const timer = setTimeout(() => reject(new Error('Fixture timeout')), 10000);
      fixture.once('exit', code => reject(new Error('Fixture exit ' + code)));
      fixture.stdout.on('data', data => {
        buffer += data.toString();
        if (buffer.includes('\n')) { clearTimeout(timer); resolve(JSON.parse(buffer.split('\n')[0]).url); }
      });
    });
    browser = await chromium.launch({ headless: true, executablePath: process.env.SERIAL_BROWSER ||
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe' });
    context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    context.setDefaultTimeout(10000);
    await context.addInitScript(() => {
      window.__clipboard = { text: '' };
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
        readText: async () => window.__clipboard.text,
        writeText: async text => { window.__clipboard.text = text; }
      } });
      let constructor;
      Object.defineProperty(window, 'Terminal', { configurable: true,
        get: () => constructor,
        set: value => { constructor = new Proxy(value, { construct(target, args) {
          const terminal = Reflect.construct(target, args); window.__terminal = terminal; return terminal;
        } }); }
      });
    });
    const page = await context.newPage(), errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('dialog', dialog => dialog.accept());
    const device = async (action = 'state', body = {}) =>
      (await context.request.post(base + '__test__/' + action, { data: body })).json();
    const frames = () => page.frames().filter(frame => frame.url().includes('/serial-session?'));
    const ready = async frame => frame.waitForFunction(() => !document.querySelector('#btn-connect').disabled);
    const waitFrames = async count => page.waitForFunction(count => {
      const frames = Array.from(document.querySelectorAll('iframe'));
      return frames.length === count && frames.every(frame => frame.contentDocument && frame.contentDocument.querySelector('#terminal-host'));
    }, count);
    const writable = async (frame, expected) => frame.waitForFunction(expected =>
      !document.querySelector('#send-text').disabled === expected, expected);
    const waitText = async (frame, expected) => frame.waitForFunction(expected => {
      const terminal = window.__terminal;
      if (!terminal) return false;
      let text = '';
      for (let i = 0; i < terminal.buffer.active.length; i++) text += terminal.buffer.active.getLine(i).translateToString(true) + '\n';
      return text.includes(expected);
    }, expected);
    const text = async frame => frame.evaluate(() => {
      const buffer = window.__terminal.buffer.active; let text = '';
      for (let i = 0; i < buffer.length; i++) text += buffer.getLine(i).translateToString(true) + '\n';
      return text;
    });
    await context.request.post(base + 'api/connection', { data: { mode: 'serial' } });
    await page.goto(base + 'serial-monitor');
    await waitFrames(1);
    const a = frames()[0]; await ready(a);
    await a.locator('#cfg-port').fill('COM8'); await a.locator('#btn-connect').click(); await writable(a, true);
    await page.locator('#btn-new-serial').click();
    await waitFrames(2);
    const b = frames().find(frame => frame !== a); await ready(b);
    const aId = new URL(a.url()).searchParams.get('channelId'), bId = new URL(b.url()).searchParams.get('channelId');
    await b.locator('#cfg-port').fill('COM9'); await b.locator('#cfg-baud').fill('921600');
    await b.locator('#btn-connect').click(); await writable(b, true);
    assert.equal((await device()).opens, 2);
    for (const frame of [a, b]) assert.equal(await frame.locator('#tab-scripts, #serial-script-view').count(), 0);
    await device('feed', { channelId: aId, data: Buffer.from('\r\nBOARD_A_BACKGROUND\r\n').toString('base64') });
    await device('feed', { channelId: bId, data: Buffer.from('\r\nBOARD_B_ACTIVE\r\n').toString('base64') });
    await waitText(a, 'BOARD_A_BACKGROUND'); await waitText(b, 'BOARD_B_ACTIVE');
    assert.equal((await text(a)).includes('BOARD_B_ACTIVE'), false);
    assert.equal((await text(b)).includes('BOARD_A_BACKGROUND'), false);
    await b.locator('#send-text').fill('status'); await b.locator('#btn-send').click();
    await waitText(b, 'status');
    let state = await device();
    assert.deepEqual(state.writes[0], []);
    assert.equal(Buffer.from(state.writes[1][0], 'base64').toString(), 'status\r');
    await b.locator('#btn-macro-add').click();
    await b.locator('#serial-macro-name').fill('root'); await b.locator('#serial-macro-content').fill('root');
    await b.locator('#btn-macro-save').click();
    await b.locator('.serial-macro-trigger').filter({ hasText: 'root' }).click();
    await page.waitForTimeout(150);
    state = await device(); assert.equal(Buffer.from(state.writes[1].at(-1), 'base64').toString(), 'root');
    assert.deepEqual(state.writes[0], []);
    await b.evaluate(() => {
      const terminal = window.__terminal, buffer = terminal.buffer.active;
      let row = -1;
      for (let i = 0; i < buffer.length; i++) if (buffer.getLine(i).translateToString(true) === 'BOARD_B_ACTIVE') row = i;
      if (row < 0) throw new Error('missing copy target');
      terminal.select(0, row, 'BOARD_B_ACTIVE'.length);
    });
    await page.waitForTimeout(150);
    assert.equal(await b.evaluate(() => window.__clipboard.text), '', 'embedded selection alone must not copy');
    await b.locator('#terminal').click({ button: 'right', position: { x: 20, y: 20 } });
    await b.waitForFunction(() => window.__clipboard.text === 'BOARD_B_ACTIVE');
    assert.equal(Buffer.from((await device()).writes[1].at(-1), 'base64').toString(), 'root', 'copy does not write to the board');
    await page.evaluate(() => {
      window.__parentClipboard = '';
      window.pywebview = { api: { write_clipboard: async text => { window.__parentClipboard = text; return { ok: true }; } } };
      document.documentElement.setAttribute('data-theme', 'dark');
    });
    await b.waitForFunction(() => document.documentElement.getAttribute('data-theme') === 'dark');
    await b.locator('#terminal').click({ button: 'right', position: { x: 20, y: 20 } });
    await page.waitForFunction(() => window.__parentClipboard === 'BOARD_B_ACTIVE');
    if (output) await page.screenshot({ path: path.join(output, 'multi-serial-right-click-selection.png'), fullPage: true });
    await page.evaluate(() => { delete window.pywebview; document.documentElement.setAttribute('data-theme', 'light'); });
    await b.locator('#terminal').click({ position: { x: 20, y: 20 } });
    assert.equal(await b.evaluate(() => window.__terminal.hasSelection()), false);
    await b.evaluate(() => { window.__clipboard.text = 'PASTE_B'; });
    await b.locator('#terminal').click({ button: 'right', position: { x: 20, y: 20 } });
    await page.waitForTimeout(150);
    assert.equal(Buffer.from((await device()).writes[1].at(-1), 'base64').toString(), 'PASTE_B');
    const observer = await context.newPage(); observer.on('dialog', dialog => dialog.accept());
    await observer.goto(base + 'serial-session?channelId=' + bId);
    await observer.waitForFunction(() => !document.querySelector('#btn-control').disabled);
    await observer.locator('#btn-control').click(); await writable(observer, true); await writable(b, false); await writable(a, true);
    await b.locator('#btn-control').click(); await writable(b, true); await observer.close();
    await b.locator('#btn-toggle-serial-params').click();
    assert.equal(await b.locator('#serial-params').isHidden(), true);
    if (output) await page.screenshot({ path: path.join(output, 'multi-serial-connected.png'), fullPage: true });
    await page.locator('#btn-new-serial').click();
    await waitFrames(3);
    const c = frames().find(frame => frame !== a && frame !== b); await ready(c);
    await c.locator('#cfg-port').fill('COM8'); await c.locator('#btn-connect').click();
    await c.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('另一个标签'));
    assert.equal((await device()).opens, 2);
    const cId = new URL(c.url()).searchParams.get('channelId');
    await page.locator('[data-channel-id="' + cId + '"] .channel-close').click();
    await waitFrames(2);
    await page.locator('[data-channel-id="' + aId + '"] .channel-close').click();
    await waitFrames(1);
    state = await device(); assert.equal(state.closed[0], true); assert.equal(state.closed[1], false);
    await device('feed', { channelId: bId, data: Buffer.from('\r\nB_SURVIVED_A_CLOSE\r\n').toString('base64') });
    await waitText(b, 'B_SURVIVED_A_CLOSE');
    await page.reload();
    await waitFrames(1);
    const restored = frames()[0]; await waitText(restored, 'B_SURVIVED_A_CLOSE');
    assert.equal((await device()).opens, 2, 'refresh never reopens a physical port');
    assert.equal(await restored.locator('#serial-params').isHidden(), true);
    await page.setViewportSize({ width: 1000, height: 700 }); await page.waitForTimeout(150);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    if (output) await page.screenshot({ path: path.join(output, 'multi-serial-restored.png'), fullPage: true });
    await page.locator('#stop-all').click();
    await restored.waitForFunction(() => !document.querySelector('#btn-connect').disabled);
    assert.equal((await device()).closed[1], true);
    await page.locator('[data-channel-id="' + bId + '"] .channel-close').click();
    await page.waitForFunction(id => !document.getElementById('serial-channel-view-' + id), bId);
    await waitFrames(1);
    const fresh = frames()[0]; await ready(fresh);
    const freshId = new URL(fresh.url()).searchParams.get('channelId');
    assert.notEqual(freshId, bId);
    await fresh.locator('#cfg-port').fill('COM10'); await fresh.locator('#btn-connect').click(); await writable(fresh, true);
    await device('feed', { channelId: freshId, data: Buffer.from('\r\nFRESH_TAB_STREAM\r\n').toString('base64') });
    await waitText(fresh, 'FRESH_TAB_STREAM');
    assert.equal((await device()).opens, 3);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ ok: true, physicalOpens: 3, checks: ['two simultaneous ports', 'background output',
      'no cross-port input/output', 'macros', 'context-sensitive clipboard', 'parent native clipboard bridge',
      'independent writer handoff', 'duplicate COM blocked',
      'single-tab close', 'refresh preserves session', 'parameter toggle', 'all stop', 'close last tab and reconnect'], artifacts: output }));
  } finally {
    if (context && base) await context.request.post(base + '__test__/shutdown', { data: {} }).catch(() => {});
    if (browser) await browser.close();
    if (fixture.exitCode === null) await Promise.race([new Promise(resolve => fixture.once('exit', resolve)),
      new Promise(resolve => setTimeout(resolve, 3000))]);
    if (fixture.exitCode === null) fixture.kill();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
