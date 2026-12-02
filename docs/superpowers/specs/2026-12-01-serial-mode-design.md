# 串口作为第三种连接模式（A1）设计

日期：2026-12-01
状态：已实现（2026-12-01）

## 1. 意图

当前左下角「连接」只在 ADB / SSH 之间切换；串口监控（`serial_monitor`）是侧边栏里的一个独立页面，且串口页会隐藏这行连接状态（`bc71b02` 为保持 "UART independent of global ADB/SSH status" 有意为之）。

希望把「串口」提升为和 ADB / SSH 并列的第三种**可切换模式**：在左下角菜单里选「串口」就进入串口终端，选 ADB / SSH 则回到对应通道的工具集合。

## 2. 目标 / 非目标

**目标**

- 左下角「连接」菜单三档：ADB / SSH / 串口，当前档打勾。
- 切到串口模式：侧边栏只保留「串口监控」，ADB/SSH 相关功能隐藏；后端接口同步拦截，防止绕过界面调用。
- 串口页不再隐藏「连接」行，改为显示当前档位。
- 串口页在 ADB / SSH 模式下**仍然可见**（可一边用 adb/ssh 工具一边看串口）。
- 设置页「连接方式」卡片增加第三档「串口」。

**非目标**

- 不改串口会话、控制权交接、快捷宏、AI/HTTP 接口的逻辑。
- 不把串口参数（端口/波特率）并入全局 `connection.json`，仍由串口页自己的配置管理。
- 不持久化"上次打开的页面"。

## 3. 现状（改动会碰到的地方）

- `connection.py`：`MODE_ADB` / `MODE_SSH`、`MODES`、`validate()`、`info()`；`ConnectionMonitor` 只在 SSH 模式起线程。
- `server.py`：`tool_summaries()`（SSH 模式隐藏 always_adb）、`connection_state()`、`apply_connection_change()`、`_connection_action()`（运行中禁止切换）、`do_POST` 里 always-adb 的 SSH 拦截、首页 `/` 取 `tool_summaries()[0]`。
- `static/shell.js`：`connRow.hidden = activeId === 'serial_monitor'`、`renderConnection()`、`openToggleMenu()`、`switchTo()`、`renderDevice()`。
- `static/connection.js` + `static/settings.html`：设置页 `#conn-card` 的 ADB/SSH 两档。
- `tools/serial_monitor.py`：`brief()` 返回 `port · baud · 已连接/已断开`；`extra()` 有 `connected` / `phase` / `error` / `connection`。

## 4. 方案与取舍

- **A1（选用）**：串口作为第三档，串口页始终可见；串口模式下只隐藏 ADB/SSH 工具。保留"同时开串口 + 用 adb 工具"的现有能力，改动可控。
- A2：三种模式完全互斥，ADB/SSH 模式下也隐藏串口页。更纯粹但会丢掉现有叠加用法，改动更大。

默认取舍（已确认）：串口模式下其它功能**隐藏**而非置灰；串口页底部「连接」行恢复显示。

## 5. 具体设计

### 5.1 `connection.py`

- 新增 `MODE_SERIAL = "serial"`，`MODES = (MODE_ADB, MODE_SSH, MODE_SERIAL)`。
- `validate()`：未知模式报「连接方式只能是 adb、ssh 或 serial」；只有 `MODE_SSH` 才校验 host/user，串口模式不要求 SSH 参数。
- `info()`：串口模式 `modeName` / `display` 返回「串口」，`online`/`model` 等默认值；不做 SSH 探测。
- `ConnectionMonitor` 不变（仍只在 SSH 模式起线程）。

### 5.2 `server.py`

- `connection_state()`：串口模式下从 `serial_monitor` 工具补状态——`online = extra["connected"]`、`error = extra["error"]`、`display = "串口 · " + brief()`（如 `串口 · COM3 · 115200 · 已连接`；无会话时「串口 · 未连接」）。
- `tool_summaries()`：
  - SSH：隐藏 `always_adb`（不变）。
  - 串口：只返回 `serial_monitor`。
- 后端拦截：新增 `mode_allows_tool(tool_id)`，`do_POST` 的 start 分支在现有 always-adb 拦截之外，增加「串口模式下 tool_id != serial_monitor → 400『串口模式下该功能不可用』」。
- `apply_connection_change()`：串口模式不注册设备监听（现有 `if mode == SSH` 已覆盖）。
- `_connection_action()` 的运行中检查：从阻止列表中排除 `serial_monitor`，这样只有串口连着时也能切换模式；串口会话不随模式切换停止。
- 首页 `/` 无需改动，`tool_summaries()[0]` 在串口模式下自然落到串口页。

### 5.3 前端 `static/shell.js`

- 删除 `connRow.hidden = activeId === 'serial_monitor'`，串口页也显示「连接」行。
- `renderConnection()`：新增串口分支，主文本用服务端 `display`，`online` 决定 ok/warn 色调与副文本。
- `openToggleMenu()`：新增「串口」菜单项，副文本显示 `brief()` 或「未连接 · 去串口页」；`aria-checked` 按当前档；「⚙ SSH 设置…」改为「⚙ 连接设置…」。
- `switchTo('serial')`：POST `{mode:'serial'}`（不带 ssh），成功后 `location.href = '/'`（串口模式下首页即串口页）；`switchTo` 仍只对 ssh 附带 ssh 参数。
- `renderDevice()`：串口页隐藏设备行的现有逻辑保留。

### 5.4 设置页 `static/settings.html` + `static/connection.js`

- 卡片新增第三档按钮 `#conn-mode-serial` 和面板 `#conn-panel-serial`；串口面板只放说明：「串口参数在串口页选择，这里只切换当前通道。」
- `setModeButtons()` 改成三态：三个按钮的 active/aria-selected，三个面板的 hidden；「测试连接」仅在 SSH 档可用。
- `paintCard()` / `collectSsh()` / 保存逻辑保持，保存时 `mode` 可为 `serial`。
- 串口页仍不引入 `connection.js`（不需要）。

## 6. 测试

- `tests/test_connection.py`：serial 通过校验；serial 不要求 host/user；非法模式仍报错。
- `tests/test_server.py`：串口模式下 `tool_summaries()` 只剩 serial_monitor；串口模式下非串口工具 start 返回 400；串口模式下 `/` 返回串口页；只有串口在跑时允许切换模式。
- `tests/test_frontend_contract.py`：设置页三个档位；`shell.js` 包含 serial 切换；串口页不再隐藏连接行。
- 全量回归：ADB / SSH 现有功能与测试保持通过。

## 7. 风险

- 模式切换与串口会话并存：只允许"仅串口在跑"时切换，避免和现有"有任务在跑不许切"规则冲突；切换不会停串口。
- 直接访问被隐藏页面：页面仍可打开（静态文件），但 start 接口 400；与 always-adb 在 SSH 模式下的处理一致。
- 配置文件兼容：旧 `connection.json`（adb/ssh）无需迁移。
