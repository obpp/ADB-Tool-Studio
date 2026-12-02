# 串口模块的 HTTP 隧道（设计记录）

日期：2026-12-02
状态：已实现

## 意图

串口文档里让用户手动执行 `ssh -N -R 127.0.0.1:18765:127.0.0.1:<本机 HTTP 端口>`，
把软件的 HTTP 服务端口外露给远程服务器。希望像 ADB 模块的「反向隧道」一样，
把它做成串口模块里的一个独立功能。

## 目标 / 非目标

**目标**

- 串口模式侧边栏新增「HTTP 隧道」，排在「串口监控」下面。
- 本地目标固定为本软件当前的 HTTP 服务端口（只读），远程绑定端口可配，默认 18765。
- 复用现有隧道的 ssh 参数、重连、保活、端口占用提示和日志。
- 只在串口模式显示；ADB / SSH 模式下不出现。

**非目标**

- 不改现有「反向隧道」的 adb / 开发板 22 端口行为。
- 不引入 HTTP 鉴权。
- 不把 HTTP 隧道加入 ADB / SSH 模式。

## 设计

### 后端

- `runtime.py`：进程内保存当前 `app_port`；`AppServer.__init__` 绑定端口后写入。
  避免工具反向 import `server` 造成循环依赖。
- `tools/http_tunnel.py`：继承 `SshTunnelTool`，只覆盖目标、配置校验和提示：
  - `active_target()` 返回 `{remotePort, 127.0.0.1, app_port}`。
  - `default_config()`：远程端口 18765，其余 ssh 参数与现有隧道一致。
  - `run_loop()`：拿不到 app 端口时直接报错退出。
  - `_hint_when_up()`：补一句「远程访问 http://127.0.0.1:<端口>/」，并提示本服务无鉴权。
- `tools/ssh_tunnel.py`：把启动后的模式提示抽成可覆盖的 `connected_hint()`，现有行为不变。
- `server.py`：
  - `AppServer` 绑定端口后写 `runtime.app_port`。
  - `tool_summaries()`：ADB / SSH 模式隐藏 `http_tunnel`；串口模式只留 `serial_monitor` + `http_tunnel`。
  - `mode_switch_blockers()`：HTTP 隧道与串口会话都不阻止切换连接方式。
  - 串口模式的 start 拦截放行 `http_tunnel`。

### 前端

- `static/http-tunnel.html` / `http-tunnel.js`：SSH 连接参数、转发设置、本机目标（只读）、
  命令预览与复制、启停、日志。
- `static/help.js`：新增 `http_tunnel` 说明，并同步串口页「选中自动复制 / 右键粘贴」等变化。

## 测试

- `tests/test_http_tunnel.py`：目标指向本机 HTTP 端口、默认远程端口、命令内容、
  GatewayPorts、端口钳制、runtime 端口回退、extra 输出。
- `tests/test_server.py`：串口模式工具列表、ADB/SSH 隐藏、串口模式放行启动、页面可访问。
- `tests/test_frontend_contract.py`：页面 DOM、JS 引用、帮助条目。
- 全量 unittest 通过。
