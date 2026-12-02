(function () {
  'use strict';
  var ADB = window.ADB, $ = ADB.$;
  var client = new ADB.ToolClient('serial_monitor');
  var events = new ADB.LogConsole($('#event-log'), null, { max: 160 });
  var credentials = null, state = null, sessionId = '', cursor = 0;
  var dirty = false, joining = null, recovering = null, pendingFrames = [];
  var renderQueue = [], rendering = false, replaying = false, epoch = 0;
  var txChain = Promise.resolve(), writeCounter = 0, ownerId = null, previousPhase = '';
  var selectedScript = '', scriptDirty = false, scriptSubmitting = false;
  var selectedPreset = '', presetItems = [], presetSaving = false;
  var clipboardBusy = false, intentionalPaste = false;
  var macroItems = [], macroRevision = -1, macroLoading = null, editingMacroId = '', macroSaving = false;
  var macroEndings = { none: '', cr: '\r', lf: '\n', crlf: '\r\n' };
  var terminal = new Terminal({ fontSize: 13, fontFamily: 'Consolas, "Courier New", monospace',
    cursorBlink: true, scrollback: 5000, disableStdin: true, convertEol: false, rightClickSelectsWord: false,
    theme: { selectionBackground: 'rgba(108, 111, 216, 0.55)',
             selectionInactiveBackground: 'rgba(108, 111, 216, 0.28)' } });
  var fit = new FitAddon.FitAddon();
  var fitFrame = 0;
  terminal.loadAddon(fit);
  terminal.open($('#terminal-host'));
  function fitTerminal() { try { fit.fit(); } catch (e) { /* hidden during layout */ } }
  new ResizeObserver(function () {
    if (fitFrame) return;
    fitFrame = requestAnimationFrame(function () { fitFrame = 0; fitTerminal(); });
  }).observe($('#terminal-host'));
  fitTerminal();

  var workspace = $('.serial-workspace'), splitter = $('#serial-splitter');
  var consolePane = $('#serial-console'), paramsWidth = 240, resizeStart = null;
  try {
    var savedWidth = Number(localStorage.getItem('serial-params-width'));
    if (savedWidth >= 210 && savedWidth <= 400) paramsWidth = savedWidth;
  } catch (e) { /* optional layout preference */ }
  function setParamsWidth(value, save) {
    if (matchMedia('(max-width: 760px)').matches) return;
    var css = getComputedStyle(workspace);
    var available = workspace.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
    var maximum = Math.max(210, Math.min(400, available - 384 - 8 - 2 * parseFloat(css.columnGap)));
    paramsWidth = Math.max(210, Math.min(maximum, value));
    workspace.style.setProperty('--serial-params-width', paramsWidth + 'px');
    splitter.setAttribute('aria-valuemin', '210');
    splitter.setAttribute('aria-valuemax', String(Math.round(maximum)));
    splitter.setAttribute('aria-valuenow', String(Math.round(paramsWidth)));
    if (save) {
      try { localStorage.setItem('serial-params-width', String(paramsWidth)); } catch (e) { /* optional */ }
    }
  }
  function finishResize() {
    if (!resizeStart) return;
    resizeStart = null;
    document.body.classList.remove('serial-resizing');
    setParamsWidth(paramsWidth, true);
  }
  splitter.addEventListener('pointerdown', function (event) {
    if (event.button !== 0) return;
    event.preventDefault();
    resizeStart = { x: event.clientX, width: paramsWidth };
    splitter.setPointerCapture(event.pointerId);
    document.body.classList.add('serial-resizing');
  });
  splitter.addEventListener('pointermove', function (event) {
    if (resizeStart) setParamsWidth(resizeStart.width + event.clientX - resizeStart.x, false);
  });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (event) {
    splitter.addEventListener(event, finishResize);
  });
  splitter.addEventListener('dblclick', function () { setParamsWidth(240, true); });
  splitter.addEventListener('keydown', function (event) {
    var value = { ArrowLeft: paramsWidth - 10, ArrowRight: paramsWidth + 10, Home: 210, End: 400 }[event.key];
    if (value === undefined) return;
    event.preventDefault(); setParamsWidth(value, true);
  });
  window.addEventListener('resize', function () { setParamsWidth(paramsWidth, false); });
  setParamsWidth(paramsWidth, false);
  $('#btn-maximize-terminal').addEventListener('click', function () {
    var expanded = consolePane.classList.toggle('is-expanded');
    this.textContent = expanded ? '还原' : '最大化';
    this.title = expanded ? '恢复参数区与终端布局' : '让终端占满窗口';
    this.setAttribute('aria-pressed', String(expanded));
    ['#sidebar', '.nameplate', '.pane-params'].forEach(function (selector) { $(selector).inert = expanded; });
    splitter.inert = expanded;
    requestAnimationFrame(fitTerminal);
  });

  var stage = $('#serial-stage'), heightSplitter = $('#serial-height-splitter');
  var terminalHeight = null, heightStart = null;
  try {
    var savedHeight = Number(localStorage.getItem('serial-terminal-height'));
    if (savedHeight >= 120 && savedHeight <= 1600) terminalHeight = savedHeight;
  } catch (e) { /* optional layout preference */ }
  function updateHeightAria() {
    heightSplitter.setAttribute('aria-valuemin', matchMedia('(max-width: 760px)').matches ? '440' : '120');
    heightSplitter.setAttribute('aria-valuemax', '1600');
    heightSplitter.setAttribute('aria-valuenow', String(Math.round(stage.getBoundingClientRect().height)));
  }
  function setTerminalHeight(value, save) {
    terminalHeight = value === null ? null : Math.max(120, Math.min(1600, value));
    if (terminalHeight === null) {
      consolePane.removeAttribute('data-terminal-height');
      consolePane.style.removeProperty('--serial-terminal-height');
    } else {
      var minimum = matchMedia('(max-width: 760px)').matches ? 440 : 120;
      consolePane.setAttribute('data-terminal-height', '');
      consolePane.style.setProperty('--serial-terminal-height', Math.max(minimum, terminalHeight) + 'px');
    }
    if (save) {
      try {
        if (terminalHeight === null) localStorage.removeItem('serial-terminal-height');
        else localStorage.setItem('serial-terminal-height', String(terminalHeight));
      } catch (e) { /* optional */ }
    }
    updateHeightAria();
  }
  function finishHeightResize() {
    if (!heightStart) return;
    heightStart = null;
    document.body.classList.remove('serial-resizing-height');
    setTerminalHeight(terminalHeight, true);
  }
  heightSplitter.addEventListener('pointerdown', function (event) {
    if (event.button !== 0 || consolePane.classList.contains('is-expanded')) return;
    event.preventDefault();
    heightStart = { y: event.clientY, height: stage.getBoundingClientRect().height };
    heightSplitter.setPointerCapture(event.pointerId);
    document.body.classList.add('serial-resizing-height');
  });
  heightSplitter.addEventListener('pointermove', function (event) {
    if (heightStart) setTerminalHeight(heightStart.height + event.clientY - heightStart.y, false);
  });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (event) {
    heightSplitter.addEventListener(event, finishHeightResize);
  });
  heightSplitter.addEventListener('dblclick', function () { setTerminalHeight(null, true); });
  heightSplitter.addEventListener('keydown', function (event) {
    var height = stage.getBoundingClientRect().height;
    var value = { ArrowUp: height - 20, ArrowDown: height + 20, Home: 120, End: 1600 }[event.key];
    if (value === undefined) return;
    event.preventDefault(); setTerminalHeight(value, true);
  });
  new ResizeObserver(updateHeightAria).observe(stage);
  window.addEventListener('resize', function () { setTerminalHeight(terminalHeight, false); });
  setTerminalHeight(terminalHeight, false);

  var macroPanel = $('#serial-macros'), macroSplitter = $('#serial-macro-splitter');
  var macroWidth = 164, renderedMacroWidth = 164, macroResizeStart = null;
  try {
    var savedMacroWidth = localStorage.getItem('serial-macro-width');
    if (savedMacroWidth !== null && savedMacroWidth !== '' && Number(savedMacroWidth) >= 0 && Number(savedMacroWidth) <= 400) {
      macroWidth = Number(savedMacroWidth);
    }
  } catch (e) { /* optional layout preference */ }
  function setMacroWidth(value, save) {
    macroWidth = value < 80 ? 0 : Math.max(132, Math.min(400, value));
    var mobile = matchMedia('(max-width: 760px)').matches;
    var scripts = consolePane.getAttribute('data-view') === 'scripts';
    macroSplitter.hidden = mobile || scripts;
    macroPanel.hidden = scripts || (!mobile && macroWidth === 0);
    updateMacroToggle();
    if (save) {
      try { localStorage.setItem('serial-macro-width', String(macroWidth)); } catch (e) { /* optional */ }
    }
    if (mobile || scripts) return;
    var maximum = Math.max(132, Math.min(400, stage.clientWidth - 220 - 12));
    renderedMacroWidth = Math.min(maximum, macroWidth);
    stage.style.setProperty('--serial-macro-width', renderedMacroWidth + 'px');
    macroSplitter.setAttribute('aria-valuemin', '0');
    macroSplitter.setAttribute('aria-valuemax', String(Math.round(maximum)));
    macroSplitter.setAttribute('aria-valuenow', String(Math.round(renderedMacroWidth)));
    macroSplitter.setAttribute('aria-valuetext', renderedMacroWidth ? '快捷宏宽度 ' + Math.round(renderedMacroWidth) + ' 像素' : '快捷宏已收起，向左拖动可展开');
  }
  function finishMacroResize() {
    if (!macroResizeStart) return;
    macroResizeStart = null;
    document.body.classList.remove('serial-resizing-macro');
    setMacroWidth(macroWidth, true);
  }
  macroSplitter.addEventListener('pointerdown', function (event) {
    if (event.button !== 0) return;
    event.preventDefault();
    macroResizeStart = { x: event.clientX, width: renderedMacroWidth };
    macroSplitter.setPointerCapture(event.pointerId);
    document.body.classList.add('serial-resizing-macro');
  });
  macroSplitter.addEventListener('pointermove', function (event) {
    if (macroResizeStart) setMacroWidth(macroResizeStart.width - event.clientX + macroResizeStart.x, false);
  });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (event) {
    macroSplitter.addEventListener(event, finishMacroResize);
  });
  macroSplitter.addEventListener('dblclick', function () { setMacroWidth(164, true); });
  macroSplitter.addEventListener('keydown', function (event) {
    var value = { ArrowLeft: renderedMacroWidth ? renderedMacroWidth + 20 : 132,
      ArrowRight: renderedMacroWidth <= 132 ? 0 : renderedMacroWidth - 20, Home: 400, End: 0 }[event.key];
    if (value === undefined) return;
    event.preventDefault(); setMacroWidth(value, true);
  });
  new ResizeObserver(function () { setMacroWidth(macroWidth, false); }).observe(stage);
  window.addEventListener('resize', function () { setMacroWidth(macroWidth, false); });
  setMacroWidth(macroWidth, false);

  function updateMacroToggle() {
    var button = $('#btn-macro-toggle');
    if (!button) return;
    var shown = macroWidth !== 0;
    button.setAttribute('aria-pressed', shown ? 'true' : 'false');
    button.title = shown ? '收起快捷宏，给终端让出宽度' : '展开快捷宏';
  }
  $('#btn-macro-toggle').addEventListener('click', function () {
    setMacroWidth(macroWidth === 0 ? 164 : 0, true);
  });

  $('#cfg-baud-preset').addEventListener('change', function () {
    if (this.disabled || !this.value) return;
    $('#cfg-baud').value = this.value;
    this.value = '';
    $('#cfg-baud').dispatchEvent(new Event('input', { bubbles: true }));
    $('#cfg-baud').focus();
  });

  function show(message, tone) {
    $('#serial-status').textContent = message;
    $('#serial-status').setAttribute('data-tone', tone || '');
  }
  function bytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(1) + ' MB';
  }
  function canWrite() {
    return !!(credentials && state && state.extra.connected && state.status === 'running' &&
      state.extra.controller && state.extra.controller.clientId === credentials.clientId);
  }
  function canInput() {
    var job = state && state.extra.scriptJob;
    return canWrite() && (!job || !job.active || job.phase === 'running');
  }
  function signed(body) {
    return Object.assign({}, body || {}, credentials || {}, { sessionId: sessionId });
  }
  function post(action, body) {
    if (!credentials) return Promise.reject(new Error('正在加入共享会话，请稍后重试'));
    return client.post(action, signed(body)).then(function (data) {
      if (!data || !data.ok) {
        if (data && data.needsJoin) { credentials = null; join(); }
        throw new Error((data && (data.error || data.message)) || '请求失败');
      }
      return data;
    });
  }
  function fail(err) { show(err.message || '请求失败，结果未确认；请检查终端后再操作', 'error'); }
  function decode(value) {
    var raw = atob(value), out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }
  function encode(value) {
    var raw = '';
    for (var i = 0; i < value.length; i++) raw += String.fromCharCode(value[i]);
    return btoa(raw);
  }
  function renderNext() {
    if (rendering || !renderQueue.length) return;
    var item = renderQueue.shift();
    if (item.sessionId !== sessionId) { renderNext(); return; }
    rendering = true;
    replaying = item.replay;
    terminal.write(item.data, function () {
      rendering = false; replaying = false; renderNext();
    });
  }
  function resetStream(id, firstSeq) {
    sessionId = id || ''; cursor = Math.max(0, (firstSeq || 1) - 1);
    pendingFrames = []; renderQueue = []; epoch++;
    terminal.reset();
  }
  function acceptFrames(frames, replay) {
    (frames || []).forEach(function (frame) {
      if (frame.sessionId !== sessionId || frame.seq <= cursor) return;
      if (frame.seq !== cursor + 1) { pendingFrames.push(frame); return; }
      cursor = frame.seq;
      renderQueue.push({ sessionId: sessionId, data: decode(frame.data), replay: !!replay });
    });
    renderNext();
  }
  function recover() {
    if (recovering || !credentials || !sessionId) return recovering;
    var expected = sessionId;
    recovering = post('output', { after: cursor }).then(function (data) {
      if (sessionId !== expected || data.sessionId !== expected) return;
      if (data.gap) {
        resetStream(expected, data.firstSeq);
        show('较早的接收内容已超出缓冲区，当前已同步剩余输出。', '');
      }
      acceptFrames(data.frames, true);
      var waiting = pendingFrames.splice(0).sort(function (a, b) { return a.seq - b.seq; });
      acceptFrames(waiting, false);
    }).catch(fail).finally(function () { recovering = null; });
    return recovering;
  }
  function applyConfig(cfg) {
    if (!cfg || dirty) return;
    $('#cfg-port').value = cfg.port || '';
    $('#cfg-baud').value = cfg.baudrate;
    $('#cfg-bits').value = cfg.bytesize;
    $('#cfg-parity').value = cfg.parity;
    $('#cfg-stops').value = cfg.stopbits;
    $('#cfg-flow').value = cfg.flow;
    $('#cfg-save-log').checked = cfg.saveLog;
    updateFormatSummary();
  }
  function updateFormatSummary() {
    var flow = $('#cfg-flow');
    $('#serial-format').textContent = $('#cfg-bits').value + $('#cfg-parity').value + $('#cfg-stops').value +
      ' · ' + flow.options[flow.selectedIndex].text;
  }
  function renderState(next) {
    if (!next || !next.extra) return;
    state = next;
    var extra = next.extra, active = next.status !== 'idle', connected = extra.connected;
    if (sessionId !== extra.sessionId) resetStream(extra.sessionId, extra.firstSeq);
    var controller = extra.controller;
    var currentOwner = controller && controller.clientId;
    if (ownerId !== currentOwner) { ownerId = currentOwner; epoch++; }
    applyConfig(next.config);
    $('#serial-config').querySelectorAll('input,select').forEach(function (input) { input.disabled = active; });
    $('#btn-connect').disabled = active || !credentials;
    $('#btn-disconnect').disabled = !active || !credentials || currentOwner !== credentials.clientId;
    var controlBtn = $('#btn-control');
    controlBtn.disabled = !connected || !credentials;
    var owns = canWrite();
    controlBtn.textContent = owns ? '交还控制权' : (controller ? '接管控制权' : '取得控制权');
    controlBtn.classList.toggle('primary', !owns);
    controlBtn.classList.toggle('ghost', owns);
    controlBtn.title = owns
      ? '交还写入控制权，其他窗口可以输入'
      : '取得写入控制权后才能向板子发送命令';
    ['#send-text', '#btn-send', '#btn-enter', '#btn-interrupt'].forEach(function (id) { $(id).disabled = !canInput(); });
    terminal.options.disableStdin = !canInput();
    renderScriptState();
    renderMacroAccess();
    if (credentials && extra.macroRevision > macroRevision && !macroLoading) refreshMacros();
    $('#control-status').setAttribute('data-owner', canWrite() ? 'self' : 'other');
    $('#control-status').textContent = canWrite() ? '控制模式 · 本窗口可输入' :
      (controller ? '观察模式 · ' + controller.name + ' 持有控制权' + (controller.stale ? '（窗口可能已离开）' : '') : '观察模式 · 暂无写入者');
    $('#control-status').title = $('#control-status').textContent;
    var cfg = extra.connection || next.config;
    $('#meta-port').textContent = cfg.port ? cfg.port + ' @ ' + cfg.baudrate : '—';
    $('#meta-rx').textContent = bytes(next.stats.rxBytes);
    $('#meta-tx').textContent = bytes(next.stats.txBytes);
    $('#meta-viewers').textContent = extra.viewers;
    $('#meta-uptime').textContent = active ? ADB.duration(next.uptime) : '—';
    $('#session-id').textContent = extra.sessionId || '—';
    $('#log-path').textContent = extra.logPath || '未开启 / 尚未连接';
    $('#btn-copy-log-path').disabled = !extra.logPath;
    $('#btn-export').disabled = !sessionId || !credentials || !extra.lastSeq;
    $('#buffer-status').textContent = (extra.trimmed ? '显示最近缓冲' : '接收缓冲') +
      ' · ' + bytes(extra.bufferBytes) + ' / ' + bytes(extra.bufferLimit);
    $('#buffer-status').title = '序号 ' + cursor + '；清屏仅影响本窗口。';
    var badge = { tone: connected ? 'running' : (extra.error ? 'error' : 'idle'),
      icon: connected ? '●' : '■', text: connected ? '已连接' : (extra.phase === 'opening' ? '连接中' : (extra.error ? '连接异常' : '未连接')) };
    ADB.paintBadge($('#badge'), next.status, badge);
    if (extra.error) show(extra.error, 'error');
    else if (previousPhase !== extra.phase) {
      if (connected) show('串口已连接；共享输出已开启。', 'ok');
      else if (extra.phase === 'disconnected') show('串口未连接；其他窗口关闭不会自动断开连接。', '');
    }
    previousPhase = extra.phase;
    if (credentials && extra.lastSeq > cursor && !recovering) recover();
  }
  client.onState(renderState);
  client.onLog(function (entry) { events.append(entry); });
  var source = client.connect(function (snap) {
    renderState(snap);
    events.clear(); events.appendAll(snap.history);
    var first = snap.extra.firstSeq;
    if (cursor < first - 1) resetStream(snap.extra.sessionId, first);
    acceptFrames(snap.serialHistory, true);
  });
  source.addEventListener('serial', function (ev) {
    var frame = JSON.parse(ev.data);
    if (frame.sessionId !== sessionId) return;
    if (recovering) pendingFrames.push(frame);
    else {
      acceptFrames([frame], false);
      if (pendingFrames.length) recover();
    }
  });
  source.addEventListener('serial_tx', function (ev) {
    var data = JSON.parse(ev.data);
    if (data.sessionId !== sessionId) return;
    show(data.name + ' 发送了 ' + data.bytes + ' 字节（发送内容不记录）', '');
  });

  function join() {
    if (joining) return joining;
    joining = client.post('clients/join', { name: $('#viewer-name').value }).then(function (data) {
      if (!data.ok) throw new Error(data.error || '无法加入会话');
      credentials = { clientId: data.clientId, token: data.token };
      macroRevision = -1;
      renderState(data.state);
      refreshMacros();
      refreshScripts().catch(fail);
      refreshPresets();
      if (!data.state.extra.error) show('已加入共享会话。关闭页面不会断开串口。', '');
    }).catch(fail).finally(function () { joining = null; });
    return joining;
  }
  try { $('#viewer-name').value = localStorage.getItem('serial-viewer-name') || ''; } catch (e) { /* optional */ }
  if (!$('#viewer-name').value) $('#viewer-name').value = '操作窗口 ' + Math.random().toString(16).slice(2, 6);
  join();
  setInterval(function () {
    if (!credentials) { join(); return; }
    post('clients/heartbeat').catch(fail);
  }, 5000);
  window.addEventListener('pagehide', function () {
    if (credentials && navigator.sendBeacon) {
      navigator.sendBeacon('/api/serial_monitor/clients/leave', new Blob([JSON.stringify(signed())], { type: 'application/json' }));
    }
  });

  function config() {
    return { port: $('#cfg-port').value.trim(), baudrate: Number($('#cfg-baud').value),
      bytesize: Number($('#cfg-bits').value), parity: $('#cfg-parity').value,
      stopbits: Number($('#cfg-stops').value), flow: $('#cfg-flow').value,
      saveLog: $('#cfg-save-log').checked };
  }
  $('#serial-config').addEventListener('input', function () { dirty = true; updateFormatSummary(); });
  $('#serial-config').addEventListener('change', function () { dirty = true; updateFormatSummary(); });
  $('#serial-config').addEventListener('submit', function (ev) { ev.preventDefault(); });
  function connectSerial() {
    if (!$('#serial-config').reportValidity()) return Promise.resolve(false);
    return post('start', { config: config() }).then(function (data) {
      dirty = false;
      var extra = data.state && data.state.extra;
      if (extra && extra.error) show(extra.error, 'error');
      else show(extra && extra.connected ? '串口已连接；共享输出已开启。' : '正在连接串口…', '');
      return true;
    }).catch(function (err) { fail(err); return false; });
  }
  $('#btn-connect').addEventListener('click', connectSerial);
  $('#btn-disconnect').addEventListener('click', function () {
    post('stop').then(function () { show('正在断开串口；板子本身不会重启。', ''); }).catch(fail);
  });
  function refreshPorts() {
    $('#ports-status').textContent = '正在检测串口…';
    return client.post('ports', {}).then(function (data) {
      if (!data.ok) throw new Error(data.error || '枚举失败');
      var list = $('#serial-ports'); list.textContent = '';
      (data.ports || []).forEach(function (port) {
        var option = document.createElement('option'); option.value = port.port;
        option.label = port.description; list.appendChild(option);
      });
      $('#ports-status').textContent = data.message || (data.ports.length ? '发现 ' + data.ports.length + ' 个串口' : '未发现串口，可手动填写。');
    }).catch(function (err) { $('#ports-status').textContent = err.message; });
  }
  $('#btn-refresh-ports').addEventListener('click', refreshPorts); refreshPorts();
  $('#btn-control').addEventListener('click', function () {
    if (canWrite()) {
      post('control/release').then(function () {
        show('已交还控制权；板子当前程序继续运行。', '');
      }).catch(fail);
      return;
    }
    var other = state && state.extra.controller &&
      state.extra.controller.clientId !== credentials.clientId;
    if (other && !window.confirm('接管后原窗口将变为只读。此操作不会中断板子程序或清除半条输入；请先确认终端状态。')) return;
    post('control/acquire', { force: !!other }).then(function () { terminal.focus(); }).catch(fail);
  });
  $('#btn-rename').addEventListener('click', function () {
    post('clients/rename', { name: $('#viewer-name').value }).then(function () {
      try { localStorage.setItem('serial-viewer-name', $('#viewer-name').value); } catch (e) { /* optional */ }
    }).catch(fail);
  });

  /* ---------------- 串口会话预设 ---------------- */

  function presetLabel(preset) {
    return (preset.port || '—') + ' @ ' + preset.baudrate + ' ' +
      preset.bytesize + preset.parity + preset.stopbits;
  }

  function renderPresetSelection() {
    var list = $('#serial-preset-list');
    if (selectedPreset && !presetItems.some(function (item) {
      return item.id === selectedPreset;
    })) {
      selectedPreset = '';
    }
    list.querySelectorAll('.serial-preset-item').forEach(function (item) {
      var active = item.dataset.presetId === selectedPreset;
      item.classList.toggle('is-active', active);
      item.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    $('#btn-preset-delete').disabled = !selectedPreset;
  }

  function applyPresets(data) {
    presetItems = (data && data.presets) || [];
    var list = $('#serial-preset-list');
    list.textContent = '';
    if (!presetItems.length) {
      var empty = document.createElement('li');
      empty.className = 'hint';
      empty.textContent = '还没有保存的会话。填好参数后点「保存当前为预设」。';
      list.appendChild(empty);
    }
    presetItems.forEach(function (preset) {
      var item = document.createElement('li');
      item.className = 'serial-preset-item';
      item.dataset.presetId = preset.id;
      item.tabIndex = 0;
      item.setAttribute('role', 'button');
      item.title = '单击填入参数，双击直接连接';
      var name = document.createElement('span');
      name.className = 'preset-name';
      name.textContent = preset.name;
      var target = document.createElement('span');
      target.className = 'preset-target';
      target.textContent = presetLabel(preset);
      item.appendChild(name);
      item.appendChild(target);
      function open(connect) {
        selectedPreset = preset.id;
        fillPreset(preset);
        renderPresetSelection();
        if (!connect) return;
        if (state && state.status !== 'idle') {
          show('串口已连接，预设参数已填入；断开后可用新预设重新连接。', '');
          return;
        }
        connectSerial();
      }
      item.addEventListener('click', function () { open(false); });
      item.addEventListener('dblclick', function () { open(true); });
      item.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') { ev.preventDefault(); open(true); }
        else if (ev.key === ' ') { ev.preventDefault(); open(false); }
      });
      list.appendChild(item);
    });
    renderPresetSelection();
  }

  function fillPreset(preset) {
    $('#cfg-port').value = preset.port || '';
    $('#cfg-baud').value = preset.baudrate;
    $('#cfg-bits').value = preset.bytesize;
    $('#cfg-parity').value = preset.parity;
    $('#cfg-stops').value = preset.stopbits;
    $('#cfg-flow').value = preset.flow;
    $('#cfg-save-log').checked = !!preset.saveLog;
    dirty = true;          // 避免 SSE 状态把刚填入的预设覆盖掉
    updateFormatSummary();
  }

  function refreshPresets() {
    if (!credentials) return;
    post('presets/list').then(applyPresets).catch(fail);
  }

  function openPresetEditor() {
    var current = presetItems.filter(function (item) {
      return item.id === selectedPreset;
    })[0];
    $('#serial-preset-title').textContent = current ? '编辑串口预设' : '新增串口预设';
    $('#serial-preset-name').value = current ? current.name :
      ($('#cfg-port').value ? $('#cfg-port').value + ' @ ' + $('#cfg-baud').value : '');
    $('#serial-preset-status').textContent = '';
    $('#serial-preset-status').removeAttribute('data-tone');
    $('#serial-preset-dialog').showModal();
    $('#serial-preset-name').focus();
    $('#serial-preset-name').select();
  }

  $('#btn-preset-save').addEventListener('click', openPresetEditor);
  $('#btn-preset-cancel').addEventListener('click', function () {
    $('#serial-preset-dialog').close();
  });
  $('#serial-preset-form').addEventListener('submit', function (event) {
    event.preventDefault();
    if (presetSaving) return;
    presetSaving = true;
    $('#btn-preset-confirm').disabled = true;
    var body = config();
    body.id = selectedPreset || '';
    body.name = $('#serial-preset-name').value;
    post('presets/save', body).then(function (data) {
      selectedPreset = data.preset.id;
      applyPresets(data);
      $('#serial-preset-dialog').close();
      show('已保存串口预设。', 'ok');
    }).catch(function (err) {
      $('#serial-preset-status').textContent = err.message || '保存失败';
      $('#serial-preset-status').setAttribute('data-tone', 'error');
    }).finally(function () {
      presetSaving = false;
      $('#btn-preset-confirm').disabled = false;
    });
  });

  $('#btn-preset-delete').addEventListener('click', function () {
    if (!selectedPreset || !window.confirm('删除这个串口预设？')) return;
    post('presets/delete', { id: selectedPreset }).then(function (data) {
      selectedPreset = '';
      applyPresets(data);
      show('已删除串口预设。', 'ok');
    }).catch(fail);
  });

  $('#btn-preset-new').addEventListener('click', function () {
    selectedPreset = '';
    $('#cfg-port').value = '';
    $('#cfg-baud').value = 115200;
    $('#cfg-bits').value = 8;
    $('#cfg-parity').value = 'N';
    $('#cfg-stops').value = 1;
    $('#cfg-flow').value = 'none';
    $('#cfg-save-log').checked = true;
    dirty = true;
    updateFormatSummary();
    renderPresetSelection();
    $('#cfg-port').focus();
  });

  function enqueueInput(data) {
    if (!canInput() || !data.length) return Promise.resolve(false);
    var expectedEpoch = epoch, expectedSession = sessionId;
    var chunks = [], sent = 0;
    for (var offset = 0; offset < data.length; offset += 4096) chunks.push(data.slice(offset, offset + 4096));
    chunks.forEach(function (chunk) {
      var id = credentials.clientId.slice(0, 12) + '_' + (++writeCounter);
      txChain = txChain.then(function () {
        if (expectedEpoch !== epoch || expectedSession !== sessionId || !canInput()) return;
        return post('input', { data: encode(chunk), writeId: id }).then(function (result) { sent += result.bytesSent; });
      }).catch(function (err) { epoch++; fail(err); });
    });
    return txChain.then(function () { return sent === data.length; });
  }
  terminal.onData(function (data) { if (!replaying || intentionalPaste) enqueueInput(new TextEncoder().encode(data)); });
  terminal.onBinary(function (data) {
    if (replaying) return;
    var bytes = new Uint8Array(data.length);
    for (var i = 0; i < data.length; i++) bytes[i] = data.charCodeAt(i) & 255;
    enqueueInput(bytes);
  });
  $('#terminal').addEventListener('click', function () { terminal.focus(); });

  function nativeClipboard(method) {
    var api = window.pywebview && window.pywebview.api;
    return api && typeof api[method] === 'function' ? api : null;
  }
  var copiedSelection = '', copyTimer = 0;
  function copyTerminalSelection() {
    // 选中即复制（MobaXterm 习惯）；失败时静默，不打断操作。
    var text = terminal.getSelection();
    if (!text || text === copiedSelection) return;
    var bridge = nativeClipboard('write_clipboard');
    var operation;
    if (bridge) operation = bridge.write_clipboard(text).then(function (result) {
      if (!result || !result.ok) throw new Error(result && result.error || '复制失败');
    });
    else if (navigator.clipboard && navigator.clipboard.writeText) {
      operation = navigator.clipboard.writeText(text);
    } else {
      return;
    }
    copiedSelection = text;
    operation.catch(function () { copiedSelection = ''; });
  }
  function queueCopySelection() {
    clearTimeout(copyTimer);
    copyTimer = setTimeout(copyTerminalSelection, 80);
  }
  terminal.onSelectionChange(function () {
    if (!terminal.getSelection()) copiedSelection = '';
    queueCopySelection();
  });
  function pasteTerminalClipboard() {
    if (!canInput()) {
      show(canWrite() ? '脚本正在传输或校验，暂时不能粘贴。' : '当前为观察模式，请先取得控制权再粘贴。', 'error');
      return;
    }
    if (clipboardBusy) return;
    var expectedEpoch = epoch, expectedSession = sessionId;
    var expectedClient = credentials.clientId;
    var job = state.extra.scriptJob || {};
    var expectedJob = job.id, expectedPhase = job.phase;
    var bridge = nativeClipboard('read_clipboard'), operation;
    clipboardBusy = true;
    if (bridge) operation = bridge.read_clipboard().then(function (result) {
      if (!result || !result.ok) throw new Error('无法读取剪贴板');
      return result.text;
    });
    else if (navigator.clipboard && navigator.clipboard.readText) operation = navigator.clipboard.readText();
    else operation = Promise.reject(new Error('剪贴板不可用'));
    operation.then(function (text) {
      var currentJob = state && state.extra.scriptJob || {};
      if (!canInput() || epoch !== expectedEpoch || sessionId !== expectedSession ||
          credentials.clientId !== expectedClient || currentJob.id !== expectedJob || currentJob.phase !== expectedPhase) {
        show('控制权或终端状态已变化，未粘贴；确认后请重试。', 'error'); return;
      }
      if (typeof text !== 'string' || !text.length) { show('剪贴板中没有文本。', ''); return; }
      terminal.focus();
      // Keep xterm's newline normalization and bracketed-paste behavior.
      intentionalPaste = true;
      try { terminal.paste(text); } finally { intentionalPaste = false; }
    }).catch(function () {
      show('无法读取剪贴板，请在终端使用 Ctrl+V 粘贴。', 'error');
    }).finally(function () {
      clipboardBusy = false;
    });
  }
  $('#terminal').addEventListener('mousedown', function (event) {
    if (event.button === 2) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  $('#terminal').addEventListener('contextmenu', function (event) {
    event.preventDefault(); event.stopImmediatePropagation();
    pasteTerminalClipboard();
  }, true);
  $('#send-form').addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (!canInput()) return;
    var value = $('#send-text').value;
    var ending = { cr: '\r', lf: '\n', crlf: '\r\n', none: '' }[$('#send-newline').value];
    $('#send-text').value = '';
    enqueueInput(new TextEncoder().encode(value + ending));
  });
  $('#sensitive-input').addEventListener('change', function () {
    $('#send-text').type = this.checked ? 'password' : 'text';
    $('#send-text').value = '';
  });
  $('#btn-enter').addEventListener('click', function () { enqueueInput(new Uint8Array([13])); });
  $('#btn-interrupt').addEventListener('click', function () { enqueueInput(new Uint8Array([3])); });
  $('#btn-clear-terminal').addEventListener('click', function () { terminal.clear(); });
  $('#btn-share').addEventListener('click', function () { ADB.copyText(location.href, $('#share-status'), '已复制，在本机其他窗口打开即可'); });
  $('#btn-copy-log-path').addEventListener('click', function () { if (state.extra.logPath) ADB.copyText(state.extra.logPath, $('#log-copy-status'), '已复制'); });
  $('#btn-export').addEventListener('click', function () {
    post('output', { after: 0 }).then(function (data) {
      var blob = new Blob(data.frames.map(function (frame) { return decode(frame.data); }), { type: 'application/octet-stream' });
      var url = URL.createObjectURL(blob), link = document.createElement('a');
      link.href = url; link.download = 'serial-' + data.sessionId.slice(0, 12) + '.log';
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      show(data.trimmed ? '已导出最近接收缓冲；更早内容请查看本地滚动日志。' : '已导出接收缓冲。', 'ok');
    }).catch(fail);
  });

  function setView(view) {
    var scripts = view === 'scripts';
    $('.serial-console-pane').setAttribute('data-view', view);
    $('#terminal').hidden = scripts;
    $('#serial-script-view').hidden = !scripts;
    setMacroWidth(macroWidth, false);
    heightSplitter.hidden = scripts;
    $('#serial-terminal-controls').hidden = scripts;
    $('#tab-terminal').setAttribute('aria-selected', String(!scripts));
    $('#tab-scripts').setAttribute('aria-selected', String(scripts));
    if (!scripts) requestAnimationFrame(fitTerminal);
  }
  $('#tab-terminal').addEventListener('click', function () { setView('terminal'); });
  $('#tab-scripts').addEventListener('click', function () { setView('scripts'); });

  function renderMacroAccess() {
    $('#btn-macro-add').disabled = !credentials;
    $('#serial-macro-list').querySelectorAll('.serial-macro-trigger').forEach(function (button) {
      button.disabled = !canInput();
    });
  }
  function applyMacros(data) {
    if (data.revision <= macroRevision) return;
    macroItems = data.macros || []; macroRevision = data.revision;
    var list = $('#serial-macro-list'), scroll = list.scrollTop;
    list.textContent = '';
    if (!macroItems.length) {
      var empty = document.createElement('p'); empty.className = 'hint';
      empty.textContent = '还没有宏。点“新增”，保存常用指令，例如 root。'; list.appendChild(empty);
    }
    macroItems.forEach(function (macro) {
      var row = document.createElement('div'); row.className = 'serial-macro-row';
      var button = document.createElement('button'); button.type = 'button'; button.className = 'btn ghost small serial-macro-trigger';
      button.dataset.macroId = macro.id;
      button.title = macro.name + ' · ' + (macro.ending === 'none' ? '仅输入，不追加回车' : '末尾追加 ' + macro.ending.toUpperCase());
      var name = document.createElement('span'); name.className = 'macro-name'; name.textContent = macro.name; button.appendChild(name);
      if (macro.ending !== 'none') {
        var ending = document.createElement('span'); ending.className = 'serial-macro-ending'; ending.textContent = macro.ending.toUpperCase(); button.appendChild(ending);
      }
      button.addEventListener('click', function () {
        if (!canInput()) { show('请先取得控制权，并等待终端允许输入。', 'error'); return; }
        var payload = new TextEncoder().encode(macro.content + macroEndings[macro.ending]);
        enqueueInput(payload).then(function (sent) {
          if (sent) show('已发送宏“' + macro.name + '”' + (macro.ending === 'none' ? '（未追加回车）' : ''), 'ok');
        });
        terminal.clearSelection(); terminal.focus();
      });
      var edit = document.createElement('button'); edit.type = 'button'; edit.className = 'btn ghost small serial-macro-edit';
      edit.textContent = '⋯'; edit.title = '编辑或删除'; edit.setAttribute('aria-label', '编辑宏 ' + macro.name);
      edit.addEventListener('click', function () { openMacroEditor(macro); });
      row.appendChild(button); row.appendChild(edit); list.appendChild(row);
    });
    list.scrollTop = scroll;
    renderMacroAccess();
  }
  function refreshMacros() {
    if (!credentials || macroLoading) return macroLoading;
    macroLoading = post('macros/list').then(applyMacros).catch(fail).finally(function () {
      macroLoading = null;
      if (state && state.extra.macroRevision > macroRevision && macroRevision >= 0) refreshMacros();
    });
    return macroLoading;
  }
  function macroEditorError(error) {
    $('#serial-macro-editor-status').textContent = error.message || '保存失败';
    $('#serial-macro-editor-status').setAttribute('data-tone', 'error');
  }
  function openMacroEditor(macro) {
    if (macroSaving) return;
    macro = macro || {};
    editingMacroId = macro.id || '';
    $('#serial-macro-title').textContent = editingMacroId ? '编辑快捷宏' : '新增快捷宏';
    $('#serial-macro-name').value = macro.name || '';
    $('#serial-macro-content').value = macro.content || '';
    $('#serial-macro-ending').value = macro.ending || 'none';
    $('#btn-macro-delete').hidden = !editingMacroId;
    $('#serial-macro-editor-status').textContent = '';
    $('#serial-macro-editor-status').removeAttribute('data-tone');
    $('#serial-macro-dialog').showModal();
    $('#serial-macro-content').focus();
  }
  $('#btn-macro-add').addEventListener('click', function () { openMacroEditor(); });
  $('#btn-macro-cancel').addEventListener('click', function () { $('#serial-macro-dialog').close(); });
  $('#serial-macro-form').addEventListener('submit', function (event) {
    event.preventDefault();
    if (macroSaving || !this.reportValidity()) return;
    var content = $('#serial-macro-content').value, ending = $('#serial-macro-ending').value;
    if (new TextEncoder().encode(content + macroEndings[ending]).length > 16384) {
      macroEditorError(new Error('单个宏含末尾换行最多 16384 字节，请拆成多个宏。')); return;
    }
    macroSaving = true; $('#btn-macro-save').disabled = true;
    post('macros/save', { id: editingMacroId, name: $('#serial-macro-name').value, content: content, ending: ending })
      .then(function (data) { applyMacros(data); $('#serial-macro-dialog').close(); })
      .catch(macroEditorError).finally(function () { macroSaving = false; $('#btn-macro-save').disabled = false; });
  });
  $('#btn-macro-delete').addEventListener('click', function () {
    if (macroSaving || !editingMacroId || !window.confirm('删除这个快捷宏？')) return;
    macroSaving = true; $('#btn-macro-delete').disabled = true;
    post('macros/delete', { id: editingMacroId }).then(function (data) {
      applyMacros(data); $('#serial-macro-dialog').close();
    }).catch(macroEditorError).finally(function () { macroSaving = false; $('#btn-macro-delete').disabled = false; });
  });
  function renderScriptState() {
    var job = state && state.extra.scriptJob || { active: false, phase: 'idle' };
    $('#btn-script-run').disabled = !canWrite() || job.active || scriptSubmitting || !$('#serial-script-content').value.trim();
    $('#btn-script-cancel').disabled = !canWrite() || !job.active;
    $('#btn-script-save').disabled = !credentials || !$('#serial-script-content').value.trim();
    $('#btn-script-delete').disabled = !selectedScript || (job.active && job.scriptId === selectedScript);
    $('#serial-script-job').hidden = !job.id;
    $('#serial-script-job').setAttribute('data-phase', job.phase);
    var titles = { preparing: '准备传输', uploading: '正在传输', starting: '启动脚本', running: '正在执行',
      completed: '执行完成', failed: '执行失败', cancelled: '任务已停止', timeout: '任务超时' };
    if (job.id) $('#serial-script-progress').textContent = job.name + ' · ' + (titles[job.phase] || job.phase) +
      (job.active && job.phase !== 'running' ? ' · ' + bytes(job.uploadedBytes) + ' / ' + bytes(job.totalBytes) : '') +
      (job.exitCode !== null ? ' · 退出码 ' + job.exitCode : '') + (job.error ? ' · ' + job.error : '');
  }
  function fillScriptList(items) {
    var list = $('#serial-script-library');
    list.textContent = '';
    var draft = document.createElement('option'); draft.value = ''; draft.textContent = '临时脚本（未保存）'; list.appendChild(draft);
    (items || []).forEach(function (item) {
      var option = document.createElement('option'); option.value = item.id;
      option.textContent = item.name + ' · ' + bytes(item.size); list.appendChild(option);
    });
    if (selectedScript && !(items || []).some(function (item) { return item.id === selectedScript; })) {
      selectedScript = ''; scriptDirty = true;
      $('#serial-script-editor-status').textContent = '原脚本已从库中移除，当前内容可另存。';
    }
    list.value = selectedScript;
    renderScriptState();
  }
  function refreshScripts() {
    return post('scripts/list').then(function (data) { fillScriptList(data.scripts); });
  }
  function loadScript(script) {
    selectedScript = script.id || '';
    $('#serial-script-name').value = script.name || 'script.sh';
    $('#serial-script-content').value = script.content || '';
    $('#serial-script-library').value = selectedScript;
    scriptDirty = false;
    $('#serial-script-editor-status').textContent = selectedScript ? '已从脚本库载入。' : '临时脚本仅在本页保留。';
    renderScriptState();
  }
  function mayReplaceScript() {
    return !scriptDirty || window.confirm('当前脚本有未保存修改，是否放弃这些修改？');
  }
  ['#serial-script-content', '#serial-script-name'].forEach(function (id) {
    $(id).addEventListener('input', function () {
      scriptDirty = true; $('#serial-script-editor-status').textContent = '有未保存修改；执行会使用编辑器当前内容。'; renderScriptState();
    });
  });
  $('#btn-script-refresh').addEventListener('click', function () { refreshScripts().catch(fail); });
  $('#btn-script-new').addEventListener('click', function () { if (mayReplaceScript()) loadScript({}); });
  $('#serial-script-library').addEventListener('change', function () {
    var id = this.value;
    if (!mayReplaceScript()) { this.value = selectedScript; return; }
    if (!id) { loadScript({}); return; }
    post('scripts/get', { id: id }).then(function (data) { loadScript(data.script); }).catch(fail);
  });
  $('#btn-script-save').addEventListener('click', function () {
    post('scripts/save', { id: selectedScript, name: $('#serial-script-name').value,
      content: $('#serial-script-content').value }).then(function (data) {
      selectedScript = data.script.id; fillScriptList(data.scripts); loadScript(data.script);
      $('#serial-script-editor-status').textContent = '已保存到脚本库。';
    }).catch(fail);
  });
  $('#btn-script-delete').addEventListener('click', function () {
    if (!selectedScript || !window.confirm('删除脚本库中的这个脚本？')) return;
    post('scripts/delete', { id: selectedScript }).then(function (data) {
      loadScript({}); fillScriptList(data.scripts);
    }).catch(fail);
  });
  $('#btn-script-import').addEventListener('click', function () {
    if (mayReplaceScript()) $('#serial-script-files').click();
  });
  $('#serial-script-files').addEventListener('change', function () {
    var files = Array.from(this.files || []), last = null;
    this.value = '';
    files.reduce(function (chain, file) {
      return chain.then(function () {
        if (file.size > 2 * 1024 * 1024) throw new Error(file.name + ' 超过单个脚本 2 MB 的导入上限');
        return file.arrayBuffer().then(function (buffer) {
          var content;
          try { content = new TextDecoder('utf-8', { fatal: true }).decode(buffer); }
          catch (err) { throw new Error(file.name + ' 不是 UTF-8 文本，请转换编码后导入'); }
          return post('scripts/save', { name: file.name, content: content });
        }).then(function (data) { last = data.script; fillScriptList(data.scripts); });
      });
    }, Promise.resolve()).then(function () {
      if (last) { loadScript(last); $('#serial-script-editor-status').textContent = '已导入 ' + files.length + ' 个脚本。'; }
    }).catch(fail);
  });
  $('#btn-script-run').addEventListener('click', function () {
    if (scriptSubmitting || !canWrite()) return;
    var timeout = Number($('#serial-script-timeout').value);
    if (!Number.isFinite(timeout) || timeout < 0) { fail(new Error('超时须为非负秒数，0 表示不限时')); return; }
    scriptSubmitting = true; renderScriptState(); setView('terminal');
    post('scripts/run', { scriptId: selectedScript, name: $('#serial-script-name').value,
      content: $('#serial-script-content').value, interpreter: $('#serial-script-interpreter').value,
      args: $('#serial-script-args').value, remoteDir: $('#serial-script-directory').value,
      timeout: timeout, requestId: credentials.clientId.slice(0, 12) + '_script_' + (++writeCounter) })
      .catch(fail).finally(function () { scriptSubmitting = false; renderScriptState(); });
  });
  $('#btn-script-cancel').addEventListener('click', function () {
    var job = state && state.extra.scriptJob;
    if (job && job.active) post('scripts/cancel', { jobId: job.id }).catch(fail);
  });
  function updateTheme() {
    var css = getComputedStyle(document.documentElement);
    terminal.options.theme = { background: css.getPropertyValue('--sunk').trim(),
      foreground: css.getPropertyValue('--ink').trim(), cursor: css.getPropertyValue('--accent').trim() };
  }
  new MutationObserver(updateTheme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  var media = matchMedia('(prefers-color-scheme: dark)');
  if (media.addEventListener) media.addEventListener('change', updateTheme);
  updateTheme();
})();
