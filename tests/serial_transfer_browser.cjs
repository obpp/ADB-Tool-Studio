/* Test copy/run through real browser File/drag APIs and local shell UARTs. No physical device. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

async function main() {
  if (!process.env.SERIAL_TEST_SHELL) throw new Error('Set SERIAL_TEST_SHELL to a local sh executable');
  const root = path.resolve(__dirname, '..'), output = process.env.SERIAL_TEST_ARTIFACTS;
  if (output) fs.mkdirSync(output, { recursive: true });
  const fixture = spawn(path.join(root, '.venv-build/Scripts/python.exe'), ['-m', 'tests.serial_browser_fixture'],
    { cwd: root, windowsHide: true });
  let browser, context, base;
  try {
    base = await new Promise((resolve, reject) => {
      let text = '';
      const timeout = setTimeout(() => reject(new Error('Fixture timeout')), 10000);
      fixture.once('exit', code => reject(new Error('Fixture exit ' + code)));
      fixture.stdout.on('data', data => {
        text += data.toString();
        if (text.includes('\n')) { clearTimeout(timeout); resolve(JSON.parse(text.split('\n')[0]).url); }
      });
    });
    browser = await chromium.launch({ headless: true, executablePath: process.env.SERIAL_BROWSER ||
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe' });
    context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    context.setDefaultTimeout(12000);
    await context.addInitScript(() => {
      let constructor;
      Object.defineProperty(window, 'Terminal', { configurable: true, get: () => constructor,
        set: value => { constructor = new Proxy(value, { construct(target, args) {
          const terminal = Reflect.construct(target, args); window.__terminal = terminal; return terminal;
        } }); } });
    });
    const page = await context.newPage(), errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('dialog', dialog => dialog.accept());
    const device = async () => (await context.request.post(base + '__test__/state', { data: {} })).json();
    const getState = async id => (await context.request.get(base + 'api/serial_monitor/state?channelId=' + id)).json();
    const channelId = frame => new URL(frame.url()).searchParams.get('channelId');
    const frames = () => page.frames().filter(frame => frame.url().includes('/serial-session?'));
    const ready = frame => frame.waitForFunction(() => !document.querySelector('#btn-connect').disabled);
    const writable = frame => frame.waitForFunction(() => !document.querySelector('#send-text').disabled);
    async function select(frame) { await page.locator('#serial-channel-tab-' + channelId(frame)).click(); }
    async function waitJob(frame, name, phase = 'completed') {
      await frame.waitForFunction(({ name, phase }) => {
        const job = document.querySelector('#transfer-job');
        return !job.hidden && job.textContent.includes(name) && job.textContent.includes(
          phase === 'completed' ? '执行完成' : phase === 'running' ? '执行中' : phase === 'cancelled' ? '已停止' : '失败');
      }, { name, phase });
      const state = await getState(channelId(frame));
      assert.equal(state.extra.transferJob.phase, phase, JSON.stringify(state.extra.transferJob));
      return state.extra.transferJob;
    }
    async function waitText(frame, value) {
      await frame.waitForFunction(value => {
        const terminal = window.__terminal; if (!terminal) return false;
        let text = ''; for (let i = 0; i < terminal.buffer.active.length; i++) text += terminal.buffer.active.getLine(i).translateToString(true) + '\n';
        return text.includes(value);
      }, value);
    }
    async function drop(frame, files) {
      const transfer = await frame.evaluateHandle(files => {
        const data = new DataTransfer();
        files.forEach(file => data.items.add(new File([new Uint8Array(file.bytes)], file.name, { type: 'text/plain' })));
        return data;
      }, files.map(file => ({ name: file.name, bytes: Array.from(file.bytes) })));
      await frame.locator('#terminal').dispatchEvent('dragover', { dataTransfer: transfer });
      await frame.locator('#terminal').dispatchEvent('drop', { dataTransfer: transfer });
      await transfer.dispose();
    }
    const info = await device(), boardRoot = info.scriptDirectory;
    const hostRoot = process.platform === 'win32' ? boardRoot.replace(/^\/([a-z])\//i, '$1:/') : boardRoot;
    const targetA = boardRoot + '/target A', targetB = boardRoot + '/target B';
    const source = path.join(hostRoot, 'windows-script.sh');
    fs.writeFileSync(source, '\ufeffprintf \'WINDOWS_ARG=<%s>\\n\' "$1"\r\n');
    fs.writeFileSync(path.join(hostRoot, 'board-source.sh'), 'printf "BOARD_PATH_OK\\n"\n');

    await context.request.post(base + 'api/connection', { data: { mode: 'serial' } });
    await page.goto(base + 'serial-monitor');
    await page.waitForFunction(() => document.querySelector('iframe')?.contentDocument?.querySelector('#terminal-host'));
    const a = frames()[0]; await ready(a);
    await a.locator('#cfg-port').fill('COM8'); await a.locator('#btn-connect').click(); await writable(a);
    await a.locator('#btn-transfer').click();
    await a.locator('#transfer-path').fill(source); await a.locator('#transfer-dir').fill(targetA);
    await a.locator('#transfer-args').fill("'hello world'");
    await a.locator('#btn-transfer-run').click();
    let job = await waitJob(a, 'windows-script.sh');
    assert.equal(job.exitCode, 0); assert.equal(job.copied, true);
    assert.equal(fs.readFileSync(path.join(hostRoot, 'target A/windows-script.sh'), 'utf8'), 'printf \'WINDOWS_ARG=<%s>\\n\' "$1"\n');
    await waitText(a, 'WINDOWS_ARG=<hello world>');

    // Save the current Windows path as a preset, then reread its edited contents on one click.
    await a.locator('#btn-transfer').click();
    await a.locator('#transfer-preset-name').fill('Windows 测试');
    await a.locator('#transfer-overwrite').check();
    await a.locator('#btn-file-preset-save').click();
    const windowsPreset = a.locator('.serial-file-preset-trigger').filter({ hasText: 'Windows 测试' });
    await windowsPreset.waitFor();
    fs.writeFileSync(source, 'printf \'WINDOWS_UPDATED=<%s>\\n\' "$1"\n');
    await windowsPreset.click();
    await a.waitForFunction(old => document.querySelector('#transfer-job').dataset.jobId !== old, job.id);
    job = await waitJob(a, 'windows-script.sh'); await waitText(a, 'WINDOWS_UPDATED=<hello world>');
    assert.equal(fs.readFileSync(path.join(hostRoot, 'target A/windows-script.sh'), 'utf8'), 'printf \'WINDOWS_UPDATED=<%s>\\n\' "$1"\n');

    // An interactive job on A remains running while B independently copies/executes.
    await a.locator('#btn-transfer').click();
    await a.locator('#transfer-source').selectOption('upload');
    await a.locator('#transfer-file').setInputFiles({ name: 'interactive.sh', mimeType: 'text/plain',
      buffer: Buffer.from('printf "WAIT_FOR_INPUT\\n"\nread answer\nprintf "ANSWER=<%s>\\n" "$answer"\n') });
    await a.locator('#transfer-args').fill(''); await a.locator('#btn-transfer-run').click();
    await waitJob(a, 'interactive.sh', 'running'); await waitText(a, 'WAIT_FOR_INPUT');
    await writable(a);
    await page.locator('#btn-new-serial').click();
    await page.waitForFunction(() => Array.from(document.querySelectorAll('iframe')).length === 2 &&
      Array.from(document.querySelectorAll('iframe')).every(frame => frame.contentDocument?.querySelector('#terminal-host')));
    const b = frames().find(frame => frame !== a); await ready(b);
    await b.locator('#cfg-port').fill('COM9'); await b.locator('#btn-connect').click(); await writable(b);
    await b.locator('#btn-transfer').click();
    await b.locator('#transfer-source').selectOption('board');
    await b.locator('#transfer-path').fill(boardRoot + '/board-source.sh');
    await b.locator('#transfer-dir').fill(targetB);
    await b.locator('#btn-transfer-run').click();
    await waitJob(b, 'board-source.sh'); await waitText(b, 'BOARD_PATH_OK');
    assert.equal((await getState(channelId(a))).extra.transferJob.phase, 'running');
    assert.equal(fs.readFileSync(path.join(hostRoot, 'target B/board-source.sh'), 'utf8'), 'printf "BOARD_PATH_OK\\n"\n');

    await b.locator('#btn-file-preset-add').click();
    await b.locator('#transfer-preset-name').fill('板子预设');
    await b.locator('#transfer-source').selectOption('board');
    await b.locator('#transfer-path').fill(boardRoot + '/board-source.sh');
    assert.equal(await b.locator('#transfer-overwrite').isChecked(), true);
    await b.locator('#btn-file-preset-save').click();
    const beforeBoardPreset = (await getState(channelId(b))).extra.transferJob.id;
    await b.locator('.serial-file-preset-trigger').filter({ hasText: '板子预设' }).click();
    await b.waitForFunction(old => document.querySelector('#transfer-job').dataset.jobId !== old, beforeBoardPreset);
    await waitJob(b, 'board-source.sh');

    await b.locator('#btn-file-preset-add').click();
    await b.locator('#transfer-preset-name').fill('导入预设');
    await b.locator('#transfer-source').selectOption('upload');
    await b.locator('#transfer-file').setInputFiles({ name: 'preset-imported.sh', mimeType: 'text/plain',
      buffer: Buffer.from('printf \'IMPORTED_ARG=<%s>\\n\' "$1"\n') });
    await b.locator('#btn-file-preset-save').click();
    await b.locator('.serial-file-preset-trigger').filter({ hasText: '导入预设' }).click();
    await waitJob(b, 'preset-imported.sh');
    await a.waitForFunction(() => Array.from(document.querySelectorAll('.serial-file-preset-trigger')).some(button => button.textContent.includes('导入预设')));
    assert.equal(await a.locator('.serial-file-preset-trigger').filter({ hasText: '导入预设' }).isDisabled(), true, 'A is still running an interactive job');
    await b.getByRole('button', { name: '编辑脚本预设 导入预设', exact: true }).click();
    assert.equal(await b.locator('#transfer-source').inputValue(), 'stored');
    await b.locator('#transfer-preset-name').fill('导入改名'); await b.locator('#transfer-args').fill("'foo bar'");
    await b.locator('#btn-file-preset-save').click();
    const beforeEditedPreset = (await getState(channelId(b))).extra.transferJob.id;
    await b.locator('.serial-file-preset-trigger').filter({ hasText: '导入改名' }).click();
    await b.waitForFunction(old => document.querySelector('#transfer-job').dataset.jobId !== old, beforeEditedPreset);
    await waitJob(b, 'preset-imported.sh'); await waitText(b, 'IMPORTED_ARG=<foo bar>');
    assert.equal(await b.locator('#transfer-args').inputValue(), '', 'preset editing preserves the manual transfer settings');
    await b.getByRole('button', { name: '编辑脚本预设 板子预设', exact: true }).click();
    await b.locator('#btn-file-preset-delete').click();
    await b.waitForFunction(() => !Array.from(document.querySelectorAll('.serial-file-preset-trigger')).some(button => button.textContent.includes('板子预设')));
    assert.equal(await b.locator('#transfer-dir').inputValue(), targetB);

    await drop(b, [{ name: 'dragged.sh', bytes: Buffer.from('echo DRAG_RUN_OK\r\n') }]);
    job = await waitJob(b, 'dragged.sh'); await waitText(b, 'DRAG_RUN_OK');
    assert.equal(fs.readFileSync(path.join(hostRoot, 'target B/dragged.sh'), 'utf8'), 'echo DRAG_RUN_OK\n');
    assert.equal((await getState(channelId(a))).extra.transferJob.name, 'interactive.sh');
    assert.equal(fs.existsSync(path.join(hostRoot, 'target A/dragged.sh')), false);
    await drop(b, [{ name: 'one.sh', bytes: Buffer.from('echo ONE\n') }, { name: 'two.sh', bytes: Buffer.from('echo TWO\n') }]);
    await b.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('每次请拖入一个'));
    assert.equal((await getState(channelId(b))).extra.transferJob.id, job.id);
    await select(a);
    await a.locator('#send-text').fill('user response'); await a.locator('#btn-send').click();
    await waitJob(a, 'interactive.sh'); await waitText(a, 'ANSWER=<user response>');

    // Copy/run input is denied for observers and does not silently take over the port.
    const observer = await context.newPage();
    await observer.goto(base + 'serial-session?channelId=' + channelId(b));
    await observer.waitForFunction(() => !document.querySelector('#btn-control').disabled);
    await observer.locator('.serial-file-preset-trigger').filter({ hasText: '导入改名' }).waitFor();
    assert.equal(await observer.locator('.serial-file-preset-trigger').filter({ hasText: '导入改名' }).isDisabled(), true);
    await drop(observer, [{ name: 'observer.sh', bytes: Buffer.from('echo FORBIDDEN\n') }]);
    await observer.waitForFunction(() => document.querySelector('#serial-status').textContent.includes('请先取得当前串口'));
    assert.equal(fs.existsSync(path.join(hostRoot, 'target B/observer.sh')), false);
    await observer.close();

    // Reload preserves channel-specific transfer settings and never reconnects the UART.
    await select(b); await page.reload();
    await page.waitForFunction(() => Array.from(document.querySelectorAll('iframe')).length === 2 &&
      Array.from(document.querySelectorAll('iframe')).every(frame => frame.contentDocument?.querySelector('#btn-transfer')));
    const restored = frames().find(frame => channelId(frame) === channelId(b));
    await restored.waitForFunction(dir => document.querySelector('#transfer-dir').value === dir, targetB);
    await restored.locator('.serial-file-preset-trigger').filter({ hasText: '导入改名' }).waitFor();
    await restored.locator('.serial-file-preset-trigger').filter({ hasText: 'Windows 测试' }).waitFor();
    assert.equal((await device()).opens, 2);
    await restored.locator('#btn-control').click(); await writable(restored);
    await drop(restored, [{ name: 'stop.sh', bytes: Buffer.from('echo STOP_WAIT\nread answer\n') }]);
    await waitJob(restored, 'stop.sh', 'running');
    const runningState = await getState(channelId(restored));
    await restored.locator('#btn-transfer-stop').click();
    await waitJob(restored, 'stop.sh', 'cancelled');
    await context.request.post(base + '__test__/state-event', { data: { channelId: channelId(restored), state: runningState } });
    await context.request.post(base + '__test__/feed', { data: { channelId: channelId(restored), data: Buffer.from('\r\nSTALE_STATE_DELIVERED\r\n').toString('base64') } });
    await waitText(restored, 'STALE_STATE_DELIVERED');
    assert.equal((await restored.locator('#transfer-job-text').textContent()).includes('已停止'), true, 'queued SSE cannot revert the newer job result');
    assert.equal((await device()).writes[1].map(value => Buffer.from(value, 'base64').toString()).filter(value => value === '\x03').length, 1);
    // The shell mock has no PTY signal processing. Finish its read separately; never claim Ctrl+C guarantees exit.
    await restored.locator('#send-text').fill('finish mock'); await restored.locator('#btn-send').click();
    if (output) await page.screenshot({ path: path.join(output, 'serial-transfer-tabs.png'), fullPage: true });
    await restored.locator('#btn-transfer').click();
    if (output) await page.screenshot({ path: path.join(output, 'serial-transfer-dialog.png'), fullPage: true });
    await restored.locator('#btn-transfer-cancel').click();
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ ok: true, physicalPorts: 0, checks: ['Windows path', 'file picker', 'board path',
      'drag copies and runs', 'UTF-8/CRLF copy retained', 'per-channel destination', 'concurrent interactive run',
      'Windows/board/imported presets', 'one-click rerun', 'edit and delete preset', 'shared preset list', 'preset persistence',
      'observer denied', 'multiple-file drop rejected', 'settings survive reload', 'stop sends one Ctrl+C'], artifacts: output }));
  } finally {
    if (context && base) await context.request.post(base + '__test__/shutdown', { data: {} }).catch(() => {});
    if (browser) await browser.close();
    if (fixture.exitCode === null) {
      await Promise.race([new Promise(resolve => fixture.once('exit', resolve)), new Promise(resolve => setTimeout(resolve, 3000))]);
      if (fixture.exitCode === null) fixture.kill();
    }
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
