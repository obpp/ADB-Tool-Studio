(function () {
  'use strict';
  var ADB = window.ADB, $ = ADB.$;
  var entries = new Map(), active = '', refreshing = false, revision = 0;
  try { active = sessionStorage.getItem('serial-active-channel') || ''; } catch (e) { /* optional */ }
  active = new URLSearchParams(location.search).get('channelId') || active;
  function status(message) { $('#serial-tabs-status').textContent = message; }
  function fail(error) { status(error.message || '无法载入串口标签，请重试'); }
  function select(id, focus) {
    if (!entries.has(id)) return;
    active = id;
    entries.forEach(function (entry, key) {
      var chosen = key === active;
      entry.frame.hidden = !chosen;
      entry.tab.classList.toggle('is-active', chosen);
      entry.button.setAttribute('aria-selected', String(chosen));
      entry.button.tabIndex = chosen ? 0 : -1;
    });
    try { sessionStorage.setItem('serial-active-channel', active); } catch (e) { /* optional */ }
    if (focus) entries.get(id).button.focus();
  }
  function add(channel) {
    var id = channel.channelId;
    var tab = document.createElement('div'); tab.className = 'serial-channel-tab'; tab.dataset.channelId = id;
    var button = document.createElement('button'); button.type = 'button'; button.setAttribute('role', 'tab');
    button.id = 'serial-channel-tab-' + id; button.setAttribute('aria-controls', 'serial-channel-view-' + id);
    var lamp = document.createElement('span'); lamp.className = 'channel-lamp'; lamp.setAttribute('aria-hidden', 'true');
    var label = document.createElement('span'); label.className = 'channel-name';
    button.appendChild(lamp); button.appendChild(label); tab.appendChild(button);
    var close = document.createElement('button'); close.type = 'button'; close.className = 'channel-close';
    close.textContent = '×'; close.setAttribute('aria-label', '关闭串口标签'); tab.appendChild(close);
    var frame = document.createElement('iframe'); frame.className = 'serial-channel-frame';
    frame.id = 'serial-channel-view-' + id; frame.title = '串口终端'; frame.hidden = true;
    frame.setAttribute('allow', 'clipboard-read; clipboard-write');
    frame.src = '/serial-session?embedded=1&channelId=' + encodeURIComponent(id);
    var entry = { tab: tab, button: button, label: label, frame: frame, closing: false };
    entries.set(id, entry); $('#serial-tabs').appendChild(tab); $('#serial-channel-views').appendChild(frame);
    button.addEventListener('click', function () { select(id); });
    button.addEventListener('keydown', function (event) {
      var ids = Array.from(entries.keys()), index = ids.indexOf(id), next;
      if (event.key === 'ArrowRight') next = ids[(index + 1) % ids.length];
      else if (event.key === 'ArrowLeft') next = ids[(index + ids.length - 1) % ids.length];
      else if (event.key === 'Home') next = ids[0];
      else if (event.key === 'End') next = ids[ids.length - 1];
      if (next) { event.preventDefault(); select(next, true); }
    });
    close.addEventListener('click', function () {
      if (entry.closing) return;
      select(id);
      var session = frame.contentWindow.serialSession;
      if (!session) { status('串口页面正在载入，请稍后再关闭'); return; }
      revision++; entry.closing = true; close.disabled = true;
      session.requestClose().then(function (closed) {
        if (closed) return refresh();
      }).catch(fail).finally(function () { entry.closing = false; close.disabled = false; });
    });
    return entry;
  }
  function render(channels) {
    var ids = new Set(channels.map(function (channel) { return channel.channelId; }));
    entries.forEach(function (entry, id) {
      if (!ids.has(id)) { entry.frame.remove(); entry.tab.remove(); entries.delete(id); }
    });
    channels.forEach(function (channel) {
      var entry = entries.get(channel.channelId) || add(channel);
      var name = channel.port || channel.name;
      entry.label.textContent = name;
      entry.button.title = name + ' · ' + channel.baudrate + ' · ' + (channel.connected ? '已连接' : '未连接');
      entry.frame.title = name + ' 串口终端'; entry.tab.dataset.phase = channel.phase;
    });
    if (!entries.has(active)) active = channels.length ? channels[0].channelId : '';
    if (active) select(active);
    status(channels.length + ' 个标签 · ' + channels.filter(function (item) { return item.connected; }).length + ' 个已连接');
  }
  function refresh() {
    if (refreshing) return Promise.resolve();
    refreshing = true;
    var requestedRevision = revision;
    return ADB.getJSON('/api/serial_monitor/channels').then(function (data) {
      if (!data.ok) throw new Error(data.error || '无法读取串口列表');
      if (requestedRevision === revision) render(data.channels);
    }).catch(fail).finally(function () { refreshing = false; });
  }
  $('#btn-new-serial').addEventListener('click', function () {
    var button = this; button.disabled = true; revision++;
    ADB.postJSON('/api/serial_monitor/channels/create', {}).then(function (data) {
      if (!data.ok) throw new Error(data.error || '新增串口标签失败');
      active = data.channelId; render(data.channels);
    }).catch(fail).finally(function () { button.disabled = false; });
  });
  refresh(); setInterval(refresh, 1500);
})();
