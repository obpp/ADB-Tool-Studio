/* HTTP 隧道：把本软件的本机 HTTP 服务端口反向映射到远程主机 */
(function () {
  'use strict';

  var ADB = window.ADB;
  var $ = ADB.$;

  var client = new ADB.ToolClient('http_tunnel');
  var log = new ADB.LogConsole($('#log'), $('#follow'));

  var state = null;
  var cfgDirty = false;
  var lastCommand = '';
  var previewTimer = null;

  client.onState(renderState);
  client.onLog(function (entry) { log.append(entry); });

  client.connect(function (snap) {
    applyConfig(snap.config, true);
    log.clear();
    log.appendAll(snap.history);
    schedulePreview();
  });

  /* ---------------- 状态渲染 ---------------- */

  function badgeFor(s) {
    var extra = s.extra || {};
    if (extra.blockedPort && s.status !== 'idle') {
      return { tone: 'error', icon: '⚠', text: '远程端口 ' + extra.blockedPort + ' 被占用' };
    }
    if (s.status === 'reconnecting') return { tone: 'warn', icon: '↻', text: '重连中' };
    if (s.status === 'stopping') return { tone: 'warn', icon: '⏸', text: '断开中' };
    if (s.status === 'running') {
      return extra.connected
        ? { tone: 'running', icon: '▶', text: '隧道已建立' }
        : { tone: 'warn', icon: '…', text: '启动中' };
    }
    if (s.stats && s.stats.lastError) {
      return { tone: 'error', icon: '⚠', text: '上次连接失败' };
    }
    return { tone: 'idle', icon: '■', text: '未建立' };
  }

  function renderState(s) {
    state = s;
    var stats = s.stats || {};
    var extra = s.extra || {};

    ADB.paintBadge($('#badge'), s.status, badgeFor(s));

    $('#meta-tunnel').textContent = extra.remoteSpec
      ? extra.remoteSpec + ' → ' + extra.localSpec : '—';
    $('#meta-http').textContent = extra.appPort ? '127.0.0.1:' + extra.appPort : '—';
    $('#http-target').textContent = extra.localSpec || '—';
    $('#kpi-connects').textContent = ADB.num(stats.connects);
    $('#kpi-failures').textContent = ADB.num(stats.failures);
    $('#kpi-last').textContent = ADB.clockTime(stats.lastConnectedAt);

    if (extra.command && !cfgDirty) {
      lastCommand = extra.command;
      $('#cmd-preview').textContent = extra.command;
    }

    var running = s.status !== 'idle';
    $('#btn-start').disabled = running || !extra.appPort;
    $('#btn-stop').disabled = !running;

    updatePortHint(extra);
  }

  function updatePortHint(extra) {
    var el = $('#port-hint');
    if (!el) return;
    extra = extra || (state && state.extra) || {};
    var port = ADB.numberValue('#cfg-remoteport', 18765);
    var blocked = Number(extra.blockedPort) || 0;
    if (blocked && blocked === port) {
      var suggest = port < 65535 ? port + 1 : port - 1;
      el.hidden = false;
      el.setAttribute('data-tone', 'error');
      el.textContent = '端口 ' + port + ' 绑定失败（多半被占用）。改一个再启动，比如 ' + suggest + '。';
      return;
    }
    el.hidden = true;
    el.textContent = '';
    el.removeAttribute('data-tone');
  }

  setInterval(function () {
    var el = $('#meta-uptime');
    if (!state || !state.startedAt || state.status === 'idle') { el.textContent = '—'; return; }
    el.textContent = ADB.duration(Date.now() / 1000 - state.startedAt);
  }, 1000);

  /* ---------------- 命令行预览 ---------------- */

  function schedulePreview() {
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = setTimeout(updatePreview, 250);
  }

  function updatePreview() {
    previewTimer = null;
    client.preview(collectConfig()).then(function (data) {
      if (data.shell === undefined) return;
      lastCommand = data.shell;
      $('#cmd-preview').textContent = data.shell;
      var warn = $('#cmd-warn');
      if (data.warning) {
        warn.textContent = data.warning;
        warn.hidden = false;
      } else {
        warn.hidden = true;
      }
    }).catch(function () { /* 预览失败不打扰用户 */ });
  }

  $('#btn-copy').addEventListener('click', function () {
    if (!lastCommand) return;
    ADB.copyText(lastCommand, $('#copy-status'), '已复制');
  });

  /* ---------------- 配置 ---------------- */

  var cfgStatus = $('#cfg-status');

  function collectConfig() {
    return {
      sshPath: $('#cfg-ssh').value.trim(),
      host: $('#cfg-host').value.trim(),
      user: $('#cfg-user').value.trim(),
      sshPort: ADB.numberValue('#cfg-sshport', 22),
      identityFile: $('#cfg-identity').value.trim(),
      hostKeyPolicy: $('#cfg-hostkey').value,
      keepAlive: $('#cfg-keepalive').checked,
      batchMode: $('#cfg-batchmode').checked,
      remotePort: ADB.numberValue('#cfg-remoteport', 18765),
      gatewayPorts: $('#cfg-gateway').checked,
      autoReconnect: $('#cfg-autoreconnect').checked,
      reconnectInterval: ADB.numberValue('#cfg-reconnect', 3)
    };
  }

  function applyConfig(cfg, force) {
    if (!cfg) return;
    if (cfgDirty && !force) return;
    $('#cfg-ssh').value = cfg.sshPath || '';
    $('#cfg-host').value = cfg.host || '';
    $('#cfg-user').value = cfg.user || '';
    $('#cfg-sshport').value = cfg.sshPort;
    $('#cfg-identity').value = cfg.identityFile || '';
    $('#cfg-hostkey').value = cfg.hostKeyPolicy;
    $('#cfg-keepalive').checked = !!cfg.keepAlive;
    $('#cfg-batchmode').checked = !!cfg.batchMode;
    $('#cfg-remoteport').value = cfg.remotePort;
    $('#cfg-gateway').checked = !!cfg.gatewayPorts;
    $('#cfg-autoreconnect').checked = !!cfg.autoReconnect;
    $('#cfg-reconnect').value = cfg.reconnectInterval;
    cfgDirty = false;
  }

  function markDirty() {
    cfgDirty = true;
    schedulePreview();
    updatePortHint();
  }
  $('#config-form').addEventListener('input', markDirty);
  $('#config-form').addEventListener('change', markDirty);
  $('#forward-form').addEventListener('input', markDirty);
  $('#forward-form').addEventListener('change', markDirty);

  function saveConfig() {
    cfgStatus.removeAttribute('data-tone');
    cfgStatus.textContent = '保存中…';
    return client.saveConfig(collectConfig()).then(function (data) {
      if (data.ok) {
        applyConfig(data.config, true);
        cfgStatus.textContent = data.saved ? '已保存' : '已生效，但写入配置文件失败';
        if (!data.saved) cfgStatus.setAttribute('data-tone', 'error');
        setTimeout(function () { cfgStatus.textContent = ''; }, 3000);
      } else {
        cfgStatus.setAttribute('data-tone', 'error');
        cfgStatus.textContent = '保存失败';
      }
      return data;
    }).catch(function () {
      cfgStatus.setAttribute('data-tone', 'error');
      cfgStatus.textContent = '请求失败，后端还在吗？';
    });
  }

  ['#config-form', '#forward-form'].forEach(function (selector) {
    $(selector).addEventListener('submit', function (ev) {
      ev.preventDefault();
      saveConfig();
    });
  });

  /* ---------------- 启停 ---------------- */

  $('#btn-start').addEventListener('click', function () {
    client.saveConfig(collectConfig()).then(function () { return client.start(); });
  });
  $('#btn-stop').addEventListener('click', function () { client.stop(); });
  $('#btn-clear').addEventListener('click', function () {
    log.clear();
    ADB.postJSON('/api/http_tunnel/logs/clear', {});
  });

  /* ---------------- 启动 ---------------- */

  document.title = 'HTTP 隧道 · ADB Tool Studio';
  schedulePreview();
})();
