/* Optional browser smoke test: set PLAYWRIGHT_PATH and SERIAL_BROWSER if needed.
 * node tests/serial_browser_smoke.cjs
 * Starts an isolated simulated server; never opens a physical serial port.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

async function main() {
  const root = path.resolve(__dirname, '..');
  const output = process.env.SERIAL_TEST_ARTIFACTS || fs.mkdtempSync(path.join(os.tmpdir(), 'ats-serial-ui-'));
  fs.mkdirSync(output, { recursive: true });
  const python = process.env.SERIAL_TEST_PYTHON || path.join(root, '.venv-build', 'Scripts', 'python.exe');
  const child = spawn(python, ['-m', 'tests.serial_browser_fixture'], { cwd: root, windowsHide: true });
  let browser, context, base;
  const errors = [];
  child.stderr.on('data', data => process.stderr.write(data));
  try {
    base = await new Promise((resolve, reject) => {
      let buffer = '';
      const timeout = setTimeout(() => reject(new Error('Simulated server did not start')), 10000);
      child.once('exit', code => reject(new Error('Simulated server exited: ' + code)));
      child.stdout.on('data', data => {
        buffer += data.toString();
        if (buffer.includes('\n')) {
          clearTimeout(timeout);
          try { resolve(JSON.parse(buffer.split('\n')[0]).url); } catch (e) { reject(e); }
        }
      });
    });
    browser = await chromium.launch({ headless: true, executablePath: process.env.SERIAL_BROWSER ||
      'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe' });
    context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
    context.setDefaultTimeout(8000);
    await context.addInitScript(() => {
      // Isolate clipboard checks from the user's system clipboard.
      window.__serialClipboard = { text: '', reads: 0, writes: [], deny: false, defer: false };
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
        readText: async () => {
          const clipboard = window.__serialClipboard; clipboard.reads++;
          if (clipboard.deny) throw new Error('Permission denied');
          if (clipboard.defer) return new Promise(resolve => { clipboard.resolve = resolve; });
          return clipboard.text;
        },
        writeText: async text => {
          const clipboard = window.__serialClipboard;
          if (clipboard.deny) throw new Error('Permission denied');
          clipboard.text = text; clipboard.writes.push(text);
        }
      } });
      window.__serialTestErrors = [];
      window.addEventListener('error', event => window.__serialTestErrors.push(event.message));
      // Observe the real terminal parser without changing production code.
      let constructor;
      Object.defineProperty(window, 'Terminal', { configurable: true,
        get: () => constructor,
        set: value => { constructor = new Proxy(value, { construct(target, args) {
          const terminal = Reflect.construct(target, args);
          window.__serialTestTerminal = terminal;
          return terminal;
        } }); }
      });
    });
    context.on('page', page => page.on('pageerror', error => errors.push(error.message)));
    const fixture = async (action, body = {}) => {
      const response = await context.request.post(base + '__test__/' + action, { data: body });
      assert.equal(response.status(), 200);
      return response.json();
    };
    const feed = text => fixture('feed', { data: Buffer.from(text).toString('base64') });
    const waitText = (page, text) => page.waitForFunction(expected => {
      const terminal = window.__serialTestTerminal;
      if (!terminal) return false;
      const buffer = terminal.buffer.active;
      let content = '';
      for (let i = 0; i < buffer.length; i++) content += buffer.getLine(i).translateToString(true) + '\n';
      return content.includes(expected);
    }, text);
    const enabled = async (page, id, expected) => {
      await page.waitForFunction(({ id, expected }) => !document.querySelector(id).disabled === expected,
                                 { id, expected });
    };
    const noOverflow = async page => assert.equal(await page.evaluate(() =>
      document.documentElement.scrollWidth <= innerWidth), true, 'page must fit viewport');
    const terminalFits = async page => {
      const dimensions = await page.evaluate(() => {
        const container = document.querySelector('.serial-terminal');
        const box = container.getBoundingClientRect();
        const css = getComputedStyle(container);
        const screen = document.querySelector('.xterm-screen').getBoundingClientRect();
        return { bottom: screen.bottom, right: screen.right,
          background: css.backgroundColor,
          viewportBackground: getComputedStyle(document.querySelector('.xterm-viewport')).backgroundColor,
          availableBottom: box.bottom - parseFloat(css.borderBottomWidth) - parseFloat(css.paddingBottom),
          availableRight: box.right - parseFloat(css.borderRightWidth) - parseFloat(css.paddingRight) };
      });
      assert.ok(dimensions.bottom <= dimensions.availableBottom + 0.5,
        'last terminal row must remain visible: ' + JSON.stringify(dimensions));
      assert.ok(dimensions.right <= dimensions.availableRight + 0.5,
        'last terminal column must remain visible: ' + JSON.stringify(dimensions));
      assert.equal(dimensions.viewportBackground, dimensions.background,
        'unused pixels below the last row must match the terminal background');
    };

    const operator = await context.newPage();
    await operator.goto(base + 'serial-session?channelId=default');
    await enabled(operator, '#btn-connect', true);
    assert.equal(await operator.locator('#connection-status').isHidden(), false, 'the global selector includes serial mode');
    assert.equal(await operator.locator('#dev-status').isHidden(), true, 'UART does not show unrelated device state');
    assert.equal(await operator.locator('#serial-ports option').count(), 1);
    await operator.locator('#cfg-baud-preset').selectOption('115200');
    assert.equal(await operator.locator('#cfg-baud').inputValue(), '115200');
    await operator.locator('#cfg-baud').fill('123456');
    assert.equal(await operator.locator('#cfg-baud').evaluate(element => element.checkValidity()), true);
    await operator.locator('#cfg-baud').fill('49');
    assert.equal(await operator.locator('#cfg-baud').evaluate(element => element.checkValidity()), false);
    await operator.locator('#cfg-baud').fill('4000001');
    assert.equal(await operator.locator('#cfg-baud').evaluate(element => element.checkValidity()), false);
    await operator.locator('#cfg-baud-preset').selectOption('921600');
    assert.equal(await operator.locator('#cfg-baud').inputValue(), '921600');
    assert.equal((await fixture('state')).opens, 0, 'choosing a baud rate never opens the port');
    assert.equal(await operator.locator('#cfg-dtr, #cfg-rts').count(), 0);
    await operator.locator('#cfg-bits').selectOption('7');
    await operator.locator('#cfg-parity').selectOption('E');
    await operator.locator('#cfg-stops').selectOption('2');
    assert.ok((await operator.locator('#serial-format').textContent()).includes('7E2'));
    await operator.locator('#cfg-port').fill('SIMULATED_PORT');
    await operator.locator('#btn-connect').click();
    await enabled(operator, '#send-text', true);
    await waitText(operator, '中文终端');
    await terminalFits(operator);
    const connectionConfig = (await context.request.get(base + 'api/serial_monitor/state'));
    assert.deepEqual(Object.fromEntries(Object.entries((await connectionConfig.json()).extra.connection)
      .filter(([key]) => ['bytesize', 'parity', 'stopbits'].includes(key))), { bytesize: 7, parity: 'E', stopbits: 2 });
    for (const viewport of [{ width: 1366, height: 768 }, { width: 1120, height: 840 }, { width: 900, height: 620 },
                            { width: 1120, height: 620 }, { width: 1440, height: 1000 }]) {
      await operator.setViewportSize(viewport);
      await operator.waitForTimeout(100);
      await terminalFits(operator);
      const controlLayout = await operator.evaluate(() => {
        const terminal = document.querySelector('.serial-terminal').getBoundingClientRect();
        const command = document.querySelector('.serial-command-bar').getBoundingClientRect();
        const telemetry = document.querySelector('.serial-telemetry').getBoundingClientRect();
        return terminal.bottom <= command.top && command.bottom <= telemetry.top;
      });
      assert.ok(controlLayout, 'terminal and send controls must not overlap at ' + JSON.stringify(viewport));
      const parameters = await operator.locator('.pane-params').evaluate(element => ({
        height: element.clientHeight, scrollHeight: element.scrollHeight,
        width: element.clientWidth, scrollWidth: element.scrollWidth
      }));
      if (parameters.scrollHeight > parameters.height + 1 || parameters.scrollWidth > parameters.width + 1) {
        await operator.screenshot({ path: path.join(output, 'serial-parameters-overflow.png'), fullPage: true });
      }
      assert.ok(parameters.scrollHeight <= parameters.height + 1 && parameters.scrollWidth <= parameters.width + 1,
        'common serial parameters must fit without scrolling at ' + JSON.stringify({ viewport, parameters }));
    }
    const beforeLayout = await fixture('state');
    const widthOf = selector => operator.locator(selector).evaluate(element => element.getBoundingClientRect().width);
    const splitter = operator.locator('#serial-splitter');
    const originalWidth = await widthOf('.pane-params');
    const grip = await splitter.boundingBox();
    await operator.mouse.move(grip.x + grip.width / 2, grip.y + grip.height / 2);
    await operator.mouse.down();
    await operator.mouse.move(grip.x + grip.width / 2 + 70, grip.y + grip.height / 2, { steps: 8 });
    await operator.mouse.up();
    assert.ok(await widthOf('.pane-params') > originalWidth + 60, 'dragging changes the panel width');
    await terminalFits(operator);
    await splitter.focus();
    await operator.keyboard.press('ArrowLeft');
    const draggedWidth = await widthOf('.pane-params');
    assert.ok(draggedWidth < originalWidth + 70 && draggedWidth > originalWidth + 50, 'keyboard resizing works');
    await splitter.dblclick();
    assert.equal(await widthOf('.pane-params'), 240, 'double-click restores default width');
    await splitter.focus();
    await operator.keyboard.press('ArrowRight');
    const savedWidth = await widthOf('.pane-params');
    const macroGrip = operator.locator('#serial-macro-splitter');
    const initialTerminalWidth = await widthOf('#terminal');
    const macroBox = await macroGrip.boundingBox();
    await operator.mouse.move(macroBox.x + macroBox.width / 2, macroBox.y + macroBox.height / 2);
    await operator.mouse.down();
    await operator.mouse.move(macroBox.x + macroBox.width / 2 - 80, macroBox.y + macroBox.height / 2, { steps: 8 });
    await operator.mouse.up();
    await operator.waitForTimeout(100);
    const savedMacroWidth = await widthOf('#serial-macros');
    assert.ok(savedMacroWidth > 240 && await widthOf('#terminal') < initialTerminalWidth - 70,
      'the right splitter directly changes terminal and macro widths');
    await terminalFits(operator);
    const macroProbe = await context.newPage();
    await macroProbe.goto(base + 'serial-session?channelId=default');
    await enabled(macroProbe, '#btn-control', true);
    assert.equal(await macroProbe.locator('#serial-macros').evaluate(element => element.getBoundingClientRect().width), savedMacroWidth,
      'new pages restore the macro-panel width');
    await macroProbe.close();
    const collapseBox = await macroGrip.boundingBox();
    await operator.mouse.move(collapseBox.x + collapseBox.width / 2, collapseBox.y + collapseBox.height / 2);
    await operator.mouse.down();
    await operator.mouse.move(collapseBox.x + collapseBox.width / 2 + savedMacroWidth, collapseBox.y + collapseBox.height / 2, { steps: 10 });
    await operator.mouse.up();
    await operator.waitForTimeout(100);
    assert.equal(await operator.locator('#serial-macros').isHidden(), true, 'dragging to the right collapses the macro panel');
    assert.ok(await widthOf('#terminal') > initialTerminalWidth + 150, 'the terminal uses the freed width');
    await terminalFits(operator);
    await operator.setViewportSize({ width: 390, height: 844 });
    await operator.waitForTimeout(100);
    assert.equal(await operator.locator('#serial-macros').isHidden(), false, 'stacked mobile macros remain accessible');
    await operator.setViewportSize({ width: 1440, height: 1000 });
    await operator.waitForTimeout(100);
    assert.equal(await operator.locator('#serial-macros').isHidden(), true, 'desktop collapse preference survives a resize');
    await operator.screenshot({ path: path.join(output, 'serial-terminal-wide.png'), fullPage: true });
    await macroGrip.focus();
    await operator.keyboard.press('ArrowLeft');
    assert.equal(await operator.locator('#serial-macros').isHidden(), false, 'keyboard input can expand collapsed macros');
    await operator.keyboard.press('ArrowLeft');
    await macroGrip.dblclick();
    assert.equal(await widthOf('#serial-macros'), 164, 'double-click restores the default macro width');
    const normalTerminal = await operator.locator('#terminal').boundingBox();
    await operator.locator('#btn-maximize-terminal').click();
    await operator.waitForTimeout(100);
    const expandedTerminal = await operator.locator('#terminal').boundingBox();
    assert.ok(expandedTerminal.width > normalTerminal.width + 100 && expandedTerminal.height > normalTerminal.height,
      'maximizing gives the terminal more width and height');
    assert.equal(await operator.locator('#btn-maximize-terminal').getAttribute('aria-pressed'), 'true');
    assert.equal(await operator.locator('.pane-params').evaluate(element => element.inert), true);
    await terminalFits(operator);
    await operator.screenshot({ path: path.join(output, 'serial-terminal-maximized.png'), fullPage: true });
    await operator.locator('#btn-maximize-terminal').click();
    assert.equal(await operator.locator('.pane-params').evaluate(element => element.inert), false);
    await operator.waitForTimeout(100);
    await terminalFits(operator);
    assert.deepEqual((await fixture('state')).writes, beforeLayout.writes, 'layout controls never send serial data');
    assert.equal((await fixture('state')).opens, beforeLayout.opens, 'resizing keeps the same physical connection');
    await operator.setViewportSize({ width: 1366, height: 768 });
    await operator.waitForTimeout(100);
    await operator.screenshot({ path: path.join(output, 'serial-compact-1366.png'), fullPage: true });
    await operator.setViewportSize({ width: 1440, height: 1000 });
    await operator.locator('.serial-events > summary').click();
    await operator.waitForTimeout(100);
    const automaticHeight = await operator.locator('#serial-stage').evaluate(element => element.getBoundingClientRect().height);
    const heightGrip = operator.locator('#serial-height-splitter');
    const heightBox = await heightGrip.boundingBox();
    const beforeHeight = await fixture('state');
    await operator.mouse.move(heightBox.x + heightBox.width / 2, heightBox.y + heightBox.height / 2);
    await operator.mouse.down();
    await operator.mouse.move(heightBox.x + heightBox.width / 2, heightBox.y + heightBox.height / 2 + 100, { steps: 8 });
    await operator.mouse.up();
    await operator.waitForTimeout(100);
    assert.ok(await operator.locator('#serial-stage').evaluate(element => element.getBoundingClientRect().height) > automaticHeight + 90,
      'terminal can grow vertically while session events remain open');
    await heightGrip.focus();
    await operator.keyboard.press('ArrowUp');
    await operator.waitForTimeout(100);
    const savedTerminalHeight = await operator.locator('#serial-stage').evaluate(element => element.getBoundingClientRect().height);
    assert.ok(savedTerminalHeight > automaticHeight + 70 && savedTerminalHeight < automaticHeight + 90);
    await terminalFits(operator);
    await operator.screenshot({ path: path.join(output, 'serial-terminal-resized.png'), fullPage: true });
    const layoutProbe = await context.newPage();
    await layoutProbe.goto(base + 'serial-session?channelId=default');
    await enabled(layoutProbe, '#btn-control', true);
    assert.equal(await layoutProbe.locator('#serial-stage').evaluate(element => element.getBoundingClientRect().height), savedTerminalHeight,
      'a new page restores the chosen terminal height');
    await layoutProbe.close();
    assert.deepEqual((await fixture('state')).writes, beforeHeight.writes, 'height changes never send bytes');
    assert.equal((await fixture('state')).opens, beforeHeight.opens, 'height changes keep the same COM connection');
    await heightGrip.dblclick();
    await operator.waitForTimeout(100);
    assert.equal(await operator.locator('#serial-console').getAttribute('data-terminal-height'), null);
    assert.equal(await operator.evaluate(() => localStorage.getItem('serial-terminal-height')), null);
    assert.ok(Math.abs(await operator.locator('#serial-stage').evaluate(element => element.getBoundingClientRect().height) - automaticHeight) < 2,
      'double-click restores automatic height');
    for (let theme = 0; theme < 2; theme++) {
      await operator.locator('#theme').click();
      await operator.waitForTimeout(100);
      await terminalFits(operator);
    }
    await terminalFits(operator);
    await operator.locator('.serial-events > summary').click();
    await operator.waitForTimeout(100);
    assert.equal(await operator.locator('#cfg-port').isDisabled(), true);
    assert.equal(await operator.locator('#cfg-baud-preset').isDisabled(), true);
    const originalSession = await operator.locator('#session-id').textContent();

    const observer = await context.newPage();
    await observer.goto(base + 'serial-session?channelId=default');
    await enabled(observer, '#btn-control', true);
    assert.equal(await observer.locator('.pane-params').evaluate(element => element.getBoundingClientRect().width), savedWidth,
      'a new page restores the saved panel width');
    await waitText(observer, '中文终端');
    assert.equal(await observer.locator('#send-text').isDisabled(), true);
    assert.equal(await observer.locator('#session-id').textContent(), originalSession);
    await operator.locator('#send-text').fill('status');
    await operator.locator('#btn-send').click();
    await waitText(observer, 'status');
    await waitText(operator, 'status');
    assert.deepEqual((await fixture('state')).writes[0].map(value => Buffer.from(value, 'base64').toString()), ['status\r']);

    observer.once('dialog', dialog => dialog.accept());
    await observer.locator('#btn-control').click();
    await enabled(observer, '#send-text', true);
    await enabled(operator, '#send-text', false);
    await observer.locator('#send-text').fill('after-takeover');
    await observer.locator('#btn-send').click();
    await waitText(operator, 'after-takeover');
    assert.equal((await fixture('state')).opens, 1);
    await observer.locator('#btn-control').click();
    await enabled(observer, '#send-text', false);
    await operator.locator('#btn-control').click();
    await enabled(operator, '#send-text', true);

    // Real keyboard input follows the same writer gate.
    await operator.locator('.xterm-helper-textarea').focus();
    await operator.keyboard.type('pwd');
    await operator.keyboard.press('Enter');
    await context.request.get(base + 'api/serial_monitor/state');
    await operator.waitForFunction(() => document.querySelector('#meta-tx').textContent !== '0 B');
    let allWrites = (await fixture('state')).writes[0].map(value => Buffer.from(value, 'base64').toString()).join('');
    if (!allWrites.endsWith('pwd\r')) {
      await new Promise(resolve => setTimeout(resolve, 300));
      allWrites = (await fixture('state')).writes[0].map(value => Buffer.from(value, 'base64').toString()).join('');
    }
    assert.ok(allWrites.endsWith('pwd\r'), 'terminal keyboard sends ordered bytes');

    // A saved macro is a persistent button that types literal input into this UART.
    let beforeMacro = (await fixture('state')).writes[0].length;
    await operator.locator('#btn-macro-add').click();
    await operator.locator('#serial-macro-content').fill('root');
    assert.equal(await operator.locator('#serial-macro-ending').inputValue(), 'none');
    await operator.locator('#btn-macro-save').click();
    await operator.waitForFunction(() => !document.querySelector('#serial-macro-dialog').open);
    const rootMacro = operator.locator('.serial-macro-trigger').filter({ hasText: /^root$/ });
    await rootMacro.waitFor();
    assert.equal((await fixture('state')).writes[0].length, beforeMacro, 'saving a macro must not send it');
    await observer.locator('.serial-macro-trigger').filter({ hasText: /^root$/ }).waitFor();
    assert.equal(await observer.locator('.serial-macro-trigger').first().isDisabled(), true);
    await rootMacro.click();
    await operator.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('已发送宏'));
    assert.equal((await fixture('state')).writes[0].slice(beforeMacro).map(value => Buffer.from(value, 'base64').toString()).join(''), 'root');
    assert.ok(await operator.evaluate(() => document.activeElement.classList.contains('xterm-helper-textarea')));
    await operator.keyboard.press('Enter');
    await operator.waitForTimeout(100);
    assert.equal((await fixture('state')).writes[0].slice(beforeMacro).map(value => Buffer.from(value, 'base64').toString()).join(''), 'root\r');
    await operator.locator('#btn-macro-add').click();
    await operator.locator('#serial-macro-name').fill('查看版本');
    await operator.locator('#serial-macro-content').fill("printf 'MACRO_READY\\n'");
    await operator.locator('#serial-macro-ending').selectOption('cr');
    await operator.locator('#btn-macro-save').click();
    await operator.waitForFunction(() => !document.querySelector('#serial-macro-dialog').open);
    beforeMacro = (await fixture('state')).writes[0].length;
    await operator.locator('.serial-macro-trigger').filter({ hasText: '查看版本' }).click();
    await waitText(observer, 'MACRO_READY');
    assert.equal((await fixture('state')).writes[0].slice(beforeMacro).map(value => Buffer.from(value, 'base64').toString()).join(''), "printf 'MACRO_READY\\n'\r");
    await operator.screenshot({ path: path.join(output, 'serial-macro-buttons.png'), fullPage: true });
    await operator.getByRole('button', { name: '编辑宏 root', exact: true }).click();
    await operator.locator('#serial-macro-name').fill('登录用户');
    await operator.locator('#serial-macro-content').fill('root-user');
    beforeMacro = (await fixture('state')).writes[0].length;
    await operator.locator('#btn-macro-save').click();
    await operator.waitForFunction(() => !document.querySelector('#serial-macro-dialog').open);
    await observer.locator('.serial-macro-trigger').filter({ hasText: '登录用户' }).waitFor();
    assert.equal((await fixture('state')).writes[0].length, beforeMacro, 'editing a macro must not send it');
    await operator.getByRole('button', { name: '编辑宏 查看版本', exact: true }).click();
    operator.once('dialog', dialog => dialog.accept());
    await operator.locator('#btn-macro-delete').click();
    await operator.waitForFunction(() => !document.querySelector('#serial-macro-dialog').open);
    await observer.waitForFunction(() => document.querySelectorAll('.serial-macro-trigger').length === 1);
    await operator.reload();
    await operator.locator('.serial-macro-trigger').filter({ hasText: '登录用户' }).waitFor();
    assert.equal(await operator.locator('.serial-macro-trigger').first().isDisabled(), true, 'refresh must not bypass controller ownership');
    operator.once('dialog', dialog => dialog.accept());
    await operator.locator('#btn-control').click();
    await enabled(operator, '#send-text', true);
    assert.equal((await fixture('state')).opens, 1);

    // Right-click copies a real mouse selection; empty selection pastes exactly once.
    const copied = 'RIGHT_CLICK_COPY_TARGET';
    await feed('\r\n' + copied + '\r\n');
    await waitText(operator, copied);
    async function selectWithMouse(page, expected = copied) {
      const location = await page.evaluate(expected => {
        const terminal = window.__serialTestTerminal, buffer = terminal.buffer.active;
        let row = -1;
        for (let i = 0; i < buffer.length; i++) if (buffer.getLine(i).translateToString(true) === expected) row = i;
        const box = document.querySelector('.xterm-screen').getBoundingClientRect();
        return { x: box.left, y: box.top + (row - buffer.viewportY + 0.5) * box.height / terminal.rows,
                 cell: box.width / terminal.cols };
      }, expected);
      await page.mouse.move(location.x + 0.2 * location.cell, location.y);
      await page.mouse.down();
      await page.mouse.move(location.x + (expected.length + 0.2) * location.cell, location.y, { steps: 8 });
      await page.mouse.up();
      assert.equal(await page.evaluate(() => window.__serialTestTerminal.getSelection()), expected);
    }
    async function clearWithMouse(page) {
      await page.locator('#terminal').click({ position: { x: 18, y: 18 } });
      assert.equal(await page.evaluate(() => window.__serialTestTerminal.hasSelection()), false);
    }
    async function selectionContrast(page) {
      const colors = await page.evaluate(() => {
        const selection = Array.from(document.querySelectorAll('.xterm-selection div')).find(element => {
          const box = element.getBoundingClientRect(); return box.width > 0 && box.height > 0;
        });
        return { selected: selection && getComputedStyle(selection).backgroundColor,
          background: getComputedStyle(document.querySelector('#terminal')).backgroundColor,
          text: window.__serialTestTerminal.options.theme.selectionForeground };
      });
      function rgba(value) {
        if (value.startsWith('#')) return [1, 3, 5].map(index => parseInt(value.slice(index, index + 2), 16)).concat(1);
        const result = value.match(/[\d.]+/g).map(Number);
        if (result.length === 3) result.push(1); return result;
      }
      function luminance(rgb) {
        return rgb.slice(0, 3).map(value => { value /= 255; return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4; })
          .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
      }
      function contrast(a, b) { const x = luminance(a), y = luminance(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); }
      assert.ok(colors.selected, 'mouse selection must render a visible background');
      const selected = rgba(colors.selected);
      assert.equal(selected[3], 1, 'selection must stay opaque, including when inactive');
      assert.ok(contrast(selected, rgba(colors.background)) >= 3, 'selection must stand out from the terminal: ' + JSON.stringify(colors));
      assert.ok(contrast(selected, rgba(colors.text)) >= 4.5, 'selected text must remain readable: ' + JSON.stringify(colors));
      return colors;
    }
    let beforeClipboard = (await fixture('state')).writes[0].length;
    await operator.evaluate(() => { window.__serialClipboard.text = 'KEEP_EXISTING_CLIPBOARD'; window.__serialClipboard.writes = []; });
    await selectWithMouse(operator);
    await operator.waitForTimeout(160);
    assert.equal(await operator.evaluate(() => window.__serialClipboard.text), 'KEEP_EXISTING_CLIPBOARD', 'selection alone must not copy');
    assert.deepEqual(await operator.evaluate(() => window.__serialClipboard.writes), []);
    const originalTheme = await operator.evaluate(() => document.documentElement.getAttribute('data-theme'));
    for (const theme of ['light', 'dark']) {
      await operator.evaluate(theme => { document.documentElement.setAttribute('data-theme', theme); window.__serialTestTerminal.focus(); }, theme);
      await operator.waitForTimeout(80);
      await selectionContrast(operator);
      await operator.screenshot({ path: path.join(output, 'serial-selection-' + theme + '.png'), fullPage: true });
      await operator.locator('#btn-control').focus();
      await operator.waitForTimeout(80);
      await selectionContrast(operator);
      await operator.screenshot({ path: path.join(output, 'serial-selection-' + theme + '-inactive.png'), fullPage: true });
      assert.deepEqual(await operator.evaluate(() => window.__serialClipboard.writes), [], 'theme and focus changes must not copy');
    }
    await operator.evaluate(theme => {
      if (theme === null) document.documentElement.removeAttribute('data-theme'); else document.documentElement.setAttribute('data-theme', theme);
    }, originalTheme);
    const copyReads = await operator.evaluate(() => window.__serialClipboard.reads);
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(text => window.__serialClipboard.text === text, copied);
    assert.equal(await operator.evaluate(() => window.__serialClipboard.reads), copyReads, 'right-click with selection must only copy');
    assert.equal(await operator.evaluate(() => window.__serialTestTerminal.getSelection()), copied, 'copy keeps the selection visible');
    await operator.evaluate(() => { window.__serialClipboard.text = 'CHANGED_ELSEWHERE'; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(text => window.__serialClipboard.text === text, copied);
    assert.equal(await operator.evaluate(() => window.__serialClipboard.writes.length), 2, 'each explicit copy refreshes the clipboard');
    await operator.evaluate(() => { window.__serialClipboard.deny = true; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('Ctrl+C'));
    await operator.evaluate(() => { window.__serialClipboard.deny = false; });
    assert.equal((await fixture('state')).writes[0].length, beforeClipboard, 'copy must not send serial bytes');
    await clearWithMouse(operator);
    const pasteText = "printf 'RIGHT_PASTE中文\\n'";
    await operator.evaluate(text => { window.__serialClipboard.text = text; }, pasteText);
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForTimeout(150);
    assert.equal((await fixture('state')).writes[0].slice(beforeClipboard).map(value => Buffer.from(value, 'base64').toString()).join(''), pasteText,
                 'right-click paste must not append Enter or duplicate the text');
    await operator.locator('#btn-enter').click();
    await waitText(observer, 'RIGHT_PASTE中文');
    const multiLinePaste = "printf 'MULTI_PASTE_ONE\\n'\r\nprintf 'MULTI_PASTE_TWO\\n'\n";
    beforeClipboard = (await fixture('state')).writes[0].length;
    await operator.evaluate(text => { window.__serialClipboard.text = text; }, multiLinePaste);
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await waitText(observer, 'MULTI_PASTE_TWO');
    assert.equal((await fixture('state')).writes[0].slice(beforeClipboard).map(value => Buffer.from(value, 'base64').toString()).join(''),
                 multiLinePaste.replace(/\r?\n/g, '\r'), 'pasted newlines must be normalized once');
    await waitText(observer, copied);
    beforeClipboard = (await fixture('state')).writes[0].length;
    await selectWithMouse(observer);
    await observer.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await observer.waitForFunction(text => window.__serialClipboard.text === text, copied);
    await clearWithMouse(observer);
    const observerReads = await observer.evaluate(() => window.__serialClipboard.reads);
    await observer.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await observer.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('观察模式'));
    assert.equal(await observer.evaluate(() => window.__serialClipboard.reads), observerReads, 'observer must not read clipboard to paste');
    assert.equal((await fixture('state')).writes[0].length, beforeClipboard);
    await operator.evaluate(() => { window.__serialClipboard.text = ''; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('没有文本'));
    assert.equal((await fixture('state')).writes[0].length, beforeClipboard);
    await operator.evaluate(() => { window.__serialClipboard.deny = true; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('Ctrl+V'));
    assert.equal((await fixture('state')).writes[0].length, beforeClipboard);
    // A pending paste must be cancelled if the user explicitly copies a selection instead.
    await operator.evaluate(() => { window.__serialClipboard.deny = false; window.__serialClipboard.defer = true; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(() => typeof window.__serialClipboard.resolve === 'function');
    await selectWithMouse(operator);
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(text => window.__serialClipboard.text === text, copied);
    await clearWithMouse(operator);
    await operator.evaluate(() => {
      window.__serialClipboard.defer = false;
      const finish = window.__serialClipboard.resolve; delete window.__serialClipboard.resolve;
      finish('STALE_PASTE_AFTER_COPY_MUST_NOT_SEND');
    });
    await operator.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('未粘贴'));
    assert.equal((await fixture('state')).writes[0].length, beforeClipboard);
    await operator.evaluate(() => { window.__serialClipboard.deny = false; window.__serialClipboard.defer = true; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(() => typeof window.__serialClipboard.resolve === 'function');
    observer.once('dialog', dialog => dialog.accept());
    await observer.locator('#btn-control').click();
    await enabled(operator, '#send-text', false);
    await operator.evaluate(() => { window.__serialClipboard.defer = false; window.__serialClipboard.resolve('STALE_PASTE_MUST_NOT_SEND'); });
    await operator.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('未粘贴'));
    assert.equal((await fixture('state')).writes[0].length, beforeClipboard);
    await observer.locator('#btn-control').click();
    await operator.locator('#btn-control').click();
    await enabled(operator, '#send-text', true);

    // Exercise the desktop bridge route without reading the Windows clipboard.
    await operator.evaluate(() => {
      window.__nativeClipboard = { text: "printf 'NATIVE_PASTE_RESULT\\n'", reads: 0, writes: [] };
      window.pywebview = { api: {
        read_clipboard: async () => { window.__nativeClipboard.reads++; return { ok: true, text: window.__nativeClipboard.text }; },
        write_clipboard: async text => { window.__nativeClipboard.text = text; window.__nativeClipboard.writes.push(text); return { ok: true }; }
      } };
    });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForTimeout(100);
    assert.equal((await fixture('state')).writes[0].slice(beforeClipboard).map(value => Buffer.from(value, 'base64').toString()).join(''), "printf 'NATIVE_PASTE_RESULT\\n'");
    await operator.locator('#btn-enter').click();
    await waitText(observer, 'NATIVE_PASTE_RESULT');
    const nativeCopied = 'NATIVE_COPY_TARGET';
    await feed('\r\n' + nativeCopied + '\r\n');
    await waitText(operator, nativeCopied);
    await selectWithMouse(operator, nativeCopied);
    assert.equal(await operator.evaluate(() => window.__nativeClipboard.writes.length), 0, 'native clipboard also waits for right-click');
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForFunction(text => window.__nativeClipboard.text === text, nativeCopied);
    await clearWithMouse(operator);
    await operator.evaluate(() => { delete window.pywebview; });

    // Preserve bracketed paste when the board's terminal enables it.
    await feed('\x1b[?2004h');
    await operator.waitForFunction(() => window.__serialTestTerminal.modes.bracketedPasteMode);
    beforeClipboard = (await fixture('state')).writes[0].length;
    await operator.evaluate(() => { window.__serialClipboard.text = '# bracket A\r\n# bracket B\n'; });
    await operator.locator('#terminal').click({ button: 'right', position: { x: 18, y: 18 } });
    await operator.waitForTimeout(100);
    assert.equal((await fixture('state')).writes[0].slice(beforeClipboard).map(value => Buffer.from(value, 'base64').toString()).join(''),
                 '\x1b[200~# bracket A\r# bracket B\r\x1b[201~');
    await feed('\x1b[?2004l');
    await operator.waitForFunction(() => !window.__serialTestTerminal.modes.bracketedPasteMode);
    await operator.locator('#btn-enter').click();

    // A replayed terminal query must never become a fresh serial write.
    await operator.close();
    const beforeReplay = (await fixture('state')).writes[0].length;
    await feed('\r\nreplay-marker\x1b[6n\r\n');
    await observer.reload();
    await waitText(observer, 'replay-marker');
    assert.equal((await fixture('state')).writes[0].length, beforeReplay);
    assert.equal((await fixture('state')).opens, 1);
    observer.once('dialog', dialog => dialog.accept());
    await observer.locator('#btn-control').click();
    await enabled(observer, '#send-text', true);

    // Preserve split multibyte output through the actual terminal parser.
    const chinese = Buffer.from('跨块中文验证');
    await fixture('feed', { data: chinese.subarray(0, 1).toString('base64') });
    await fixture('feed', { data: chinese.subarray(1).toString('base64') });
    await waitText(observer, '跨块中文验证');
    const downloadEvent = observer.waitForEvent('download');
    await observer.locator('#btn-export').click();
    const download = await downloadEvent;
    const exported = path.join(output, download.suggestedFilename());
    await download.saveAs(exported);
    assert.ok(fs.readFileSync(exported).includes(chinese));

    // Drop the SSE network connection and force enough output to trim history.
    await context.setOffline(true);
    await fixture('feed', { data: Buffer.from('\r\n' + 'history line\r\n'.repeat(23000) + 'gap-marker\r\n').toString('base64') });
    await new Promise(resolve => setTimeout(resolve, 300));
    await context.setOffline(false);
    await waitText(observer, 'gap-marker');
    await observer.waitForFunction(() => document.querySelector('#buffer-status').textContent.includes('显示最近缓冲'));
    assert.equal((await fixture('state')).opens, 1);
    await noOverflow(observer);
    await observer.locator('.pane-params').evaluate(element => { element.scrollTop = 0; });
    await observer.screenshot({ path: path.join(output, 'serial-desktop.png'), fullPage: true });
    await observer.setViewportSize({ width: 390, height: 844 });
    await noOverflow(observer);
    assert.equal(await observer.evaluate(() => {
      const parameters = document.querySelector('.pane-params').getBoundingClientRect();
      const console = document.querySelector('.serial-console-pane').getBoundingClientRect();
      return console.top >= parameters.bottom;
    }), true, 'mobile panels must stack without overlap');
    await observer.locator('#terminal').scrollIntoViewIfNeeded();
    await observer.waitForTimeout(250);
    fs.writeFileSync(path.join(output, 'mobile-metrics.json'), JSON.stringify(await observer.evaluate(() => ({
      scrollHeight: document.documentElement.scrollHeight,
      elements: ['.app', '.main', '.serial-workspace', '.pane-params', '.serial-console-pane', '#terminal', '.xterm-screen'].map(selector => {
        const rectangle = document.querySelector(selector).getBoundingClientRect();
        return { selector, top: rectangle.top, height: rectangle.height, scrollHeight: document.querySelector(selector).scrollHeight };
      })
    })), null, 2));
    assert.equal(await observer.evaluate(() => document.documentElement.scrollHeight <= innerHeight), true,
                 'mobile scrolling stays inside the workspace');
    await observer.screenshot({ path: path.join(output, 'serial-mobile-terminal.png'), fullPage: true });
    await observer.locator('#btn-maximize-terminal').click();
    await observer.waitForTimeout(100);
    await noOverflow(observer);
    await terminalFits(observer);
    await observer.locator('#btn-maximize-terminal').click();
    await observer.locator('#cfg-port').scrollIntoViewIfNeeded();
    await observer.screenshot({ path: path.join(output, 'serial-mobile.png'), fullPage: true });
    await observer.setViewportSize({ width: 1440, height: 1000 });
    assert.deepEqual(await observer.evaluate(() => window.__serialTestErrors), [], 'no resize errors');

    // Closing a controlling page leaves the hardware alive for another viewer.
    const next = await context.newPage();
    await next.goto(base + 'serial-session?channelId=default');
    await waitText(next, 'gap-marker');
    await observer.close();
    assert.equal((await fixture('state')).closed[0], false);
    next.once('dialog', dialog => dialog.accept());
    await next.locator('#btn-control').click();
    await enabled(next, '#send-text', true);
    await next.locator('#btn-disconnect').click();
    await enabled(next, '#btn-connect', true);
    assert.equal((await fixture('state')).closed[0], true);

    await next.locator('#cfg-port').fill('BUSY_PORT');
    await next.locator('#btn-connect').click();
    await next.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('被占用'));
    await enabled(next, '#btn-connect', true);
    await next.screenshot({ path: path.join(output, 'serial-port-busy.png'), fullPage: true });
    await next.locator('#cfg-port').fill('SIMULATED_PORT');
    await next.locator('#btn-connect').click();
    await enabled(next, '#send-text', true);
    assert.notEqual(await next.locator('#session-id').textContent(), originalSession);
    await fixture('unplug');
    await next.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('USB unplug'));
    await enabled(next, '#send-text', false);
    assert.equal((await fixture('state')).opens, 2);
    await next.locator('#btn-connect').click();
    await enabled(next, '#send-text', true);
    await next.waitForFunction(() => document.querySelector('.chan-meta').textContent.includes('运行'));
    await next.locator('#stop-all').click();
    await enabled(next, '#btn-connect', true);
    assert.equal((await fixture('state')).closed[2], true, 'sidebar stop closes the shared connection');
    await next.locator('#cfg-baud').fill('123456');
    await next.locator('#btn-connect').click();
    await enabled(next, '#send-text', true);
    const customBaud = await (await context.request.get(base + 'api/serial_monitor/state')).json();
    assert.equal(customBaud.extra.connection.baudrate, 123456, 'a non-preset baud rate is applied unchanged');
    await next.locator('#btn-disconnect').click();
    await enabled(next, '#btn-connect', true);
    assert.deepEqual(errors, [], 'no unhandled frontend errors');
    assert.deepEqual(await next.evaluate(() => window.__serialTestErrors), [], 'no window errors');
    console.log(JSON.stringify({ ok: true, checks: ['shared output', 'single connection', 'writer handoff',
      'keyboard input', 'history replay', 'UTF-8 chunks', 'raw export', 'SSE recovery and clipping',
      'compact serial parameters', 'draggable panel width', 'terminal maximize and restore',
      'draggable terminal height and persistence', 'preset and custom baud rates',
      'terminal/macro width splitter and collapse',
      'desktop/mobile layout', 'persistent literal macro buttons', 'macro ending and shared updates',
      'selection waits for right-click', 'context-sensitive right-click copy/paste', 'light/dark active/inactive selection contrast',
      'copy cancels a pending paste', 'clipboard ownership race', 'native clipboard bridge',
      'page close preserves connection', 'busy port', 'manual reconnect', 'USB unplug', 'stop all'],
      serialScripts: false, artifacts: output }));
  } finally {
    if (context) {
      await context.setOffline(false).catch(() => {});
      if (base) await context.request.post(base + '__test__/shutdown', { data: {} }).catch(() => {});
    }
    if (browser) await browser.close();
    if (child.exitCode === null) {
      await Promise.race([new Promise(resolve => child.once('exit', resolve)),
                         new Promise(resolve => setTimeout(resolve, 3000))]);
      if (child.exitCode === null) child.kill();
    }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
