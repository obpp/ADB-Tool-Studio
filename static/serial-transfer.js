(function () {
  'use strict';
  var ADB = window.ADB, $ = ADB.$, MAX_BYTES = 2 * 1024 * 1024;
  ADB.SerialTransfer = function (options) {
    var dialog = $('#serial-transfer-dialog'), form = $('#serial-transfer-form');
    var terminal = $('#terminal'), picked = null, busy = false, loaded = false, job = {};
    var presetItems = [], presetRevision = -1, presetLoading = null, presetSaving = false;
    var editorMode = 'transfer', editingId = '', manualForm = null;
    var fields = ['source', 'path', 'dir', 'filename', 'interpreter', 'args', 'timeout', 'preset-name'];
    var labels = { preparing: '准备复制', uploading: '传送中', verifying: '校验中', copying: '板内复制中',
      starting: '正在启动', running: '执行中', completed: '执行完成', failed: '失败', cancelled: '已停止', timeout: '超时' };

    function error(message) {
      $('#transfer-error').textContent = message || '';
      $('#transfer-error').setAttribute('data-tone', message ? 'error' : '');
      if (message) options.fail(new Error(message));
    }
    function updateSource() {
      var source = $('#transfer-source').value, upload = source === 'upload' || source === 'stored';
      $('#transfer-path-label').textContent = source === 'board' ? '板子脚本路径' : upload ? '已选文件' : 'Windows 脚本路径';
      $('#transfer-path').readOnly = upload;
      $('#transfer-path').placeholder = source === 'board' ? '例如 /root/test.sh' : '例如 D:\\scripts\\test.sh';
      $('#btn-transfer-pick').hidden = source === 'board';
      if (source === 'upload') $('#transfer-path').value = picked ? picked.name : '';
    }
    $('#transfer-source').addEventListener('change', function () {
      $('#transfer-path').value = '';
      updateSource();
    });
    $('#btn-transfer').addEventListener('click', function () {
      editorMode = 'transfer'; editingId = ''; error('');
      $('#serial-transfer-title').textContent = '传送并执行';
      $('#btn-file-preset-delete').hidden = true;
      $('#btn-transfer-run').hidden = false;
      $('#btn-file-preset-save').textContent = '保存为预设';
      dialog.showModal();
    });
    $('#btn-transfer-cancel').addEventListener('click', function () { if (!presetSaving) dialog.close(); });
    dialog.addEventListener('cancel', function (event) { if (presetSaving) event.preventDefault(); });
    dialog.addEventListener('close', function () {
      if (manualForm) {
        fields.forEach(function (key) { $('#transfer-' + key).value = manualForm[key]; });
        $('#transfer-overwrite').checked = manualForm.overwrite;
        picked = manualForm.picked; manualForm = null;
        updateSource();
      }
      editorMode = 'transfer'; editingId = '';
      $('#transfer-source option[value="stored"]').hidden = true;
    });
    $('#btn-transfer-pick').addEventListener('click', function () { $('#transfer-file').click(); });
    $('#transfer-file').addEventListener('change', function () {
      picked = this.files[0] || null;
      if (!picked) return;
      $('#transfer-source').value = 'upload'; updateSource(); error('');
      this.value = '';
    });

    function encode(bytes) {
      var parts = [];
      for (var i = 0; i < bytes.length; i += 8192) parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 8192)));
      return btoa(parts.join(''));
    }
    function run(file) {
      if (!options.canWrite()) { error('请先取得当前串口的控制权，并登录到空闲 Shell。'); return Promise.resolve(); }
      if (busy || job.active) { error('当前串口已有传送或执行任务。'); return Promise.resolve(); }
      if (!form.reportValidity()) { if (!dialog.open) dialog.showModal(); return Promise.resolve(); }
      var generation = options.generation();
      var body = { source: file ? 'upload' : $('#transfer-source').value, path: $('#transfer-path').value,
        remoteDir: $('#transfer-dir').value, filename: $('#transfer-filename').value,
        interpreter: $('#transfer-interpreter').value, args: $('#transfer-args').value,
        timeout: Number($('#transfer-timeout').value), overwrite: $('#transfer-overwrite').checked,
        requestId: 'file_' + (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '') : Date.now() + '_' + Math.random().toString(36).slice(2)) };
      if (body.source === 'upload' && !file) file = picked;
      if (body.source === 'upload' && !file) { error('请先选择脚本文件。'); return Promise.resolve(); }
      if (file && file.size > MAX_BYTES) { error('单个脚本不能超过 2 MB。'); return Promise.resolve(); }
      busy = true; error(''); options.changed();
      return Promise.resolve(file ? file.arrayBuffer() : null).then(function (buffer) {
        if (file) { body.name = file.name; body.data = encode(new Uint8Array(buffer)); }
        return options.before();
      }).then(function () {
        var current = options.generation();
        if (!options.canWrite() || current.sessionId !== generation.sessionId || current.epoch !== generation.epoch) {
          throw new Error('准备文件期间串口或控制权已变化，未发送脚本。');
        }
        return options.post('files/run', body);
      }).then(function (reply) {
        options.state(reply.state);
        dialog.close();
      }).catch(function (err) { error(err.message || '请求失败，未自动重试，请查看任务状态。'); })
        .finally(function () { busy = false; options.changed(); });
    }
    form.addEventListener('submit', function (event) { event.preventDefault(); if (editorMode === 'preset') savePreset(); else run(); });
    $('#btn-transfer-stop').addEventListener('click', function () {
      if (!job.active || !options.canWrite()) return;
      options.post('files/cancel', { jobId: job.id }).then(function (reply) { options.state(reply.state); }).catch(options.fail);
    });

    function requestId() {
      return 'preset_' + (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '') : Date.now() + '_' + Math.random().toString(36).slice(2));
    }
    function presetAccess() {
      $('#btn-file-preset-add').disabled = !options.joined() || presetSaving;
      $('#btn-file-preset-save').disabled = !options.joined() || presetSaving;
      $('#btn-file-preset-delete').disabled = presetSaving;
      $('#btn-transfer-cancel').disabled = presetSaving;
      $('#file-preset-list').querySelectorAll('.serial-file-preset-trigger').forEach(function (button) {
        button.disabled = !options.canWrite() || busy || !!job.active;
      });
    }
    function applyPresets(reply) {
      if (typeof reply.revision !== 'number' || reply.revision < presetRevision) return;
      if (reply.revision === presetRevision) { presetAccess(); return; }
      presetRevision = reply.revision; presetItems = reply.presets || [];
      var list = $('#file-preset-list'), scroll = list.scrollTop;
      list.textContent = '';
      if (!presetItems.length) {
        var hint = document.createElement('p'); hint.className = 'hint';
        hint.textContent = '点“新增”保存脚本路径或文件，之后点击按钮执行。'; list.appendChild(hint);
      }
      presetItems.forEach(function (preset) {
        var row = document.createElement('div'); row.className = 'serial-macro-row';
        var button = document.createElement('button'); button.type = 'button';
        button.className = 'btn ghost small serial-macro-trigger serial-file-preset-trigger';
        var name = document.createElement('span'); name.className = 'macro-name'; name.textContent = preset.name;
        var source = document.createElement('span'); source.className = 'serial-macro-ending';
        source.textContent = { windows: 'Win', board: '板', stored: '文件' }[preset.source] || '';
        button.appendChild(name); button.appendChild(source);
        button.title = (preset.path || preset.originalName || '') + ' → ' + preset.remoteDir;
        button.addEventListener('click', function () { runPreset(preset); });
        var edit = document.createElement('button'); edit.type = 'button';
        edit.className = 'btn ghost small serial-macro-edit'; edit.textContent = '⋯';
        edit.setAttribute('aria-label', '编辑脚本预设 ' + preset.name);
        edit.addEventListener('click', function () { openPreset(preset); });
        row.appendChild(button); row.appendChild(edit); list.appendChild(row);
      });
      list.scrollTop = scroll; presetAccess();
    }
    function refreshPresets() {
      if (!options.joined() || presetLoading) return presetLoading;
      presetLoading = options.post('file-presets/list').then(applyPresets).catch(options.fail)
        .finally(function () { presetLoading = null; });
      return presetLoading;
    }
    function openPreset(preset) {
      if (presetSaving || dialog.open) return;
      manualForm = { overwrite: $('#transfer-overwrite').checked, picked: picked };
      fields.forEach(function (key) { manualForm[key] = $('#transfer-' + key).value; });
      preset = preset || {};
      editorMode = 'preset'; editingId = preset.id || ''; picked = null;
      $('#serial-transfer-title').textContent = editingId ? '编辑脚本预设' : '新增脚本预设';
      $('#transfer-preset-name').value = preset.name || '';
      $('#transfer-source').value = preset.source || 'windows';
      $('#transfer-source option[value="stored"]').hidden = preset.source !== 'stored';
      $('#transfer-path').value = preset.path || preset.originalName || '';
      $('#transfer-dir').value = preset.remoteDir || manualForm.dir;
      $('#transfer-filename').value = preset.filename || '';
      $('#transfer-interpreter').value = preset.interpreter || manualForm.interpreter;
      $('#transfer-args').value = preset.args || '';
      $('#transfer-timeout').value = preset.timeout || 0;
      $('#transfer-overwrite').checked = editingId ? !!preset.overwrite : true;
      $('#btn-file-preset-save').textContent = '保存预设';
      $('#btn-file-preset-delete').hidden = !editingId;
      $('#btn-transfer-run').hidden = true;
      updateSource(); error(''); presetAccess(); dialog.showModal(); $('#transfer-preset-name').focus();
    }
    function savePreset() {
      if (presetSaving || !form.reportValidity()) return;
      var source = $('#transfer-source').value, file = source === 'upload' ? picked : null;
      if (source === 'upload' && !file) { error('请先选择脚本文件。'); return; }
      if (file && file.size > MAX_BYTES) { error('单个脚本不能超过 2 MB。'); return; }
      var body = { id: editingId, name: $('#transfer-preset-name').value, source: source,
        path: $('#transfer-path').value, remoteDir: $('#transfer-dir').value, filename: $('#transfer-filename').value,
        interpreter: $('#transfer-interpreter').value, args: $('#transfer-args').value,
        timeout: Number($('#transfer-timeout').value), overwrite: $('#transfer-overwrite').checked };
      presetSaving = true; error(''); presetAccess();
      Promise.resolve(file ? file.arrayBuffer() : null).then(function (buffer) {
        if (file) { body.originalName = file.name; body.data = encode(new Uint8Array(buffer)); }
        return options.post('file-presets/save', body);
      }).then(function (reply) {
        applyPresets(reply); dialog.close(); options.notice('脚本预设已保存，点击右侧按钮即可在当前串口执行。');
      }).catch(function (err) { error(err.message); }).finally(function () { presetSaving = false; presetAccess(); });
    }
    function runPreset(preset) {
      if (!options.canWrite()) { error('请先取得当前串口的控制权，并登录到空闲 Shell。'); return; }
      if (busy || job.active) { error('当前串口已有传送或执行任务。'); return; }
      var generation = options.generation(), body = { id: preset.id, requestId: requestId() };
      busy = true; options.changed();
      options.before().then(function () {
        var current = options.generation();
        if (!options.canWrite() || current.sessionId !== generation.sessionId || current.epoch !== generation.epoch) {
          throw new Error('串口或控制权已变化，未执行脚本预设。');
        }
        return options.post('file-presets/run', body);
      }).then(function (reply) { options.state(reply.state); options.notice('已启动脚本预设“' + preset.name + '”。'); })
        .catch(options.fail).finally(function () { busy = false; options.changed(); });
    }
    $('#btn-file-preset-add').addEventListener('click', function () { openPreset(); });
    $('#btn-file-preset-save').addEventListener('click', savePreset);
    $('#btn-file-preset-delete').addEventListener('click', function () {
      if (presetSaving || !editingId || !window.confirm('删除这个脚本预设？')) return;
      presetSaving = true; presetAccess();
      options.post('file-presets/delete', { id: editingId }).then(function (reply) { applyPresets(reply); dialog.close(); })
        .catch(function (err) { error(err.message); }).finally(function () { presetSaving = false; presetAccess(); });
    });
    setInterval(refreshPresets, 5000);

    function hasFiles(event) { return event.dataTransfer && Array.from(event.dataTransfer.types || []).includes('Files'); }
    document.addEventListener('dragover', function (event) { if (hasFiles(event)) event.preventDefault(); });
    document.addEventListener('drop', function (event) { if (hasFiles(event)) event.preventDefault(); });
    terminal.addEventListener('dragover', function (event) {
      if (!hasFiles(event)) return;
      event.preventDefault(); event.dataTransfer.dropEffect = options.canWrite() && !busy && !job.active ? 'copy' : 'none';
      terminal.classList.add('is-file-drop');
    });
    terminal.addEventListener('dragleave', function (event) { if (!terminal.contains(event.relatedTarget)) terminal.classList.remove('is-file-drop'); });
    terminal.addEventListener('drop', function (event) {
      if (!hasFiles(event)) return;
      event.preventDefault(); event.stopPropagation(); terminal.classList.remove('is-file-drop');
      var files = event.dataTransfer.files;
      if (files.length !== 1) { error('每次请拖入一个脚本文件。'); return; }
      run(files[0]);
    });

    this.onJoin = function () { presetRevision = -1; };
    this.busy = function () { return busy; };
    this.render = function (state) {
      var settings = state.extra.transferSettings || {};
      if (!loaded && settings.remoteDir) {
        $('#transfer-dir').value = settings.remoteDir;
        $('#transfer-interpreter').value = settings.interpreter || 'sh';
        $('#transfer-overwrite').checked = !!settings.overwrite;
        loaded = true;
      }
      job = state.extra.transferJob || {};
      if (job.sessionId && job.sessionId !== state.extra.sessionId) job = {};
      $('#btn-transfer-run').disabled = busy || !!job.active || !options.canWrite();
      presetAccess();
      if (options.joined() && (presetRevision < 0 || state.extra.filePresetRevision > presetRevision)) refreshPresets();
      $('#btn-transfer-stop').disabled = !job.active || !options.canWrite();
      $('#transfer-job').hidden = !job.id;
      $('#transfer-job').dataset.jobId = job.id || '';
      var detail = (labels[job.phase] || '') + (job.remotePath ? ' · ' + job.remotePath : '');
      if (job.phase === 'uploading' && job.totalBytes) detail += ' · ' + Math.floor(job.uploadedBytes * 100 / job.totalBytes) + '%';
      if (job.exitCode !== null && job.exitCode !== undefined) detail += ' · 退出码 ' + job.exitCode;
      if (job.error) detail += ' · ' + job.error;
      $('#transfer-job-text').textContent = detail;
      $('#transfer-job').setAttribute('data-tone', job.error ? 'error' : job.phase === 'completed' ? 'ok' : '');
      $('#transfer-progress').hidden = !job.active;
      if (job.phase === 'uploading' && job.totalBytes) {
        $('#transfer-progress').max = job.totalBytes; $('#transfer-progress').value = job.uploadedBytes;
      } else $('#transfer-progress').removeAttribute('value');
      terminal.title = '选中日志后右键复制；无选区时右键粘贴；拖入脚本复制到 ' + $('#transfer-dir').value + ' 并执行';
    };
  };
})();
