# 无 Python 时使用本机 HTTP

直接使用宿主已有的 PowerShell `Invoke-RestMethod`、Node `fetch` 或其他 HTTP 工具。
只连接用户确认的 `http://127.0.0.1:PORT/`，不要设置远程代理或跟随到其他主机的重定向。
省略 Origin 的本机命令行请求可直接使用；浏览器则必须同源。以下 PORT 是实际运行端口。

## 读取当前输出的 PowerShell 示例

这段只加入观察，不取得控制权，不打开或关闭物理串口。不要直接输出 `$joined`，它带令牌。

```powershell
$serialBase = 'http://127.0.0.1:PORT'
$joined = Invoke-RestMethod -DisableKeepAlive -Method Post -Uri "$serialBase/api/serial_monitor/clients/join" -ContentType 'application/json' -Body '{"name":"AI observer"}'
$serialAuth = @{
  clientId = $joined.clientId
  token = $joined.token
  sessionId = $joined.state.extra.sessionId
}
try {
  $serialRead = @{} + $serialAuth
  $serialRead.after = 0
  $received = Invoke-RestMethod -DisableKeepAlive -Method Post -Uri "$serialBase/api/serial_monitor/output" -ContentType 'application/json' -Body ($serialRead | ConvertTo-Json -Compress)
  $serialBytes = [System.Collections.Generic.List[byte]]::new()
  foreach ($serialFrame in $received.frames) {
    $serialBytes.AddRange([Convert]::FromBase64String($serialFrame.data))
  }
  [pscustomobject]@{
    sessionId = $received.sessionId
    lastSeq = $received.lastSeq
    gap = $received.gap
    text = [Text.Encoding]::UTF8.GetString($serialBytes.ToArray())
  } | ConvertTo-Json
} finally {
  $null = Invoke-RestMethod -DisableKeepAlive -Method Post -Uri "$serialBase/api/serial_monitor/clients/leave" -ContentType 'application/json' -Body ($serialAuth | ConvertTo-Json -Compress)
}
```

## 需要发送命令时

在同一进程中保留自己的窗口凭证和接收游标，不把令牌放进对话或日志。独立进程间需要
恢复身份时，可使用本次任务私有的会话文件；不要与其他 AI 任务并发共享同一身份。

| 方法及路径（前缀 `/api/serial_monitor/`） | 参数及含义 |
|---|---|
| GET `state` | 当前 `extra.sessionId`、`connected`、`controller`、串口参数；不必 join |
| POST `ports` | `{}` 枚举端口，不会打开端口 |
| POST `clients/join` | `{name}`，返回 `clientId`、`token`、`state` |
| POST `clients/heartbeat` | 窗口凭证；每 5–30 秒一次，或持续 read 保持活跃 |
| POST `output` | 窗口凭证 + `sessionId` + `after`；返回 Base64 `frames`、`lastSeq`、`gap` |
| POST `control/acquire` | 窗口凭证 + `sessionId`；默认其他窗口占用时返回 409，已获授权接管才加 `force:true` |
| POST `input` | 窗口凭证 + `sessionId` + `data`（Base64）+ `writeId`（新的 UUID/随机十六进制字符串） |
| POST `control/release` | 窗口凭证 + `sessionId`，只交还控制权 |
| POST `clients/leave` | 窗口凭证；退出前先交还自己持有的控制权，不断开串口 |
| POST `start` | 窗口凭证 + `config:{port,baudrate,...}`；先确认参数，无活动会话时才连接 |
| POST `stop` | 窗口凭证 + `sessionId`；当前控制者才可断开串口，仅在用户要求时使用 |
| POST `scripts/list` / `scripts/get` | 窗口凭证；get 加 `id`，返回本机串口脚本库/脚本文本 |
| POST `scripts/save` / `scripts/delete` | 保存带 `name`、`content`、可选 `id`；删除带 `id`，不执行板子命令 |
| POST `scripts/run` | 窗口凭证 + `sessionId` + 新的 `requestId`；`content` 或 `scriptId`，可选 `interpreter`、`args`、`remoteDir`、`timeout` |
| POST `scripts/cancel` | 窗口凭证 + `sessionId` + `jobId`；要求当前控制权，请求停止任务并发 Ctrl+C |

输入最多 16384 字节，普通 Shell 命令通常需要追加 `\r` 再编码；回车为 `0x0d`，Ctrl+C 为
`0x03`。服务器不保存发送原文，但板子回显会出现在接收流中。读取字节应按序拼接再解码，
轮询之间保留增量 UTF-8 解码状态，避免跨块中文被截断。

每个写请求携带发送前确认的 `sessionId`，不要在报错后悄悄替换为新的会话编号再重发。
`writeId` 只为最近 256 次成功写入提供去重；网络超时、部分写入后的结果未知，必须先观察，
不能依靠重复请求判断命令是否执行。401 要重新 join；409 要核对控制者或会话是否变化。
200 仅表示接口请求成功，命令是否执行成功仍要读取本次发送后的真实输出确认。

串口脚本的任务状态在 `state.extra.scriptJob`，运行阶段为 `preparing`、`uploading`、
`starting`、`running`；结束后 `active=false`，阶段为 `completed`、`failed`、`cancelled`
或 `timeout`。`exitCode` 只有收到板子真实退出标记后才会给出。准备/传输/校验/启动期间
拒绝普通 `input`，运行阶段允许交互；控制权交接不停止后台脚本，停止需显式调用 cancel。
运行时长 `timeout:0` 表示不限；取消或超时只请求 Ctrl+C，不能据此保证板子进程结束。
