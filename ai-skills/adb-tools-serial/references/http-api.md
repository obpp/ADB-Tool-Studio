# 多串口 HTTP 接口

BASE 是软件的实际本机地址，或服务器 SSH 反向转发后的回环地址。
请求体使用 JSON；串口接口限制回环来源和同源页面。

## 选择标签

- `GET /api/serial_monitor/channels`：返回标签列表，含 channelId、port、baudrate、connected 和 phase。
- `POST /api/serial_monitor/channels/create`：可传 name；只创建空标签，不打开串口。
- `GET /api/serial_monitor/state?channelId=ID`：目标标签快照。
- `GET /api/serial_monitor/events?channelId=ID`：该标签的 SSE 输出与状态。

每个标签独立保存连接代次、接收序号和参与者身份。多个标签时明确指定目标。
后面的 POST 请求都携带 channelId；旧客户端不带标签的请求会按其参与者定位，首次加入默认标签。

## 加入和控制

1. `POST .../clients/join`，传 `{channelId,name}`，保存返回的 clientId、token 和 state.extra.sessionId。
2. 后续请求携带 `{channelId,clientId,token,sessionId}`，不要展示或上传 token。
3. `control/acquire` 取得控制权；`force:true` 表示显式接管，需先有用户授权。
4. `input` 另外传 Base64 的 data 和唯一 writeId；单次最多 16384 字节。
5. `output` 传 after 序号，返回 frames、lastSeq 和 gap。frame.data 是 Base64 原始字节。
6. `control/release` 交还控制权；`clients/leave` 离开观察者。

`start` 另外传 config，至少核对 port 和 baudrate；已连接标签直接共享，不重连。
`stop` 要求本次连接的控制者，断开目标标签；其他标签继续运行。
`channels/close` 要求标签已停止，检查该标签的窗口凭证和连接代次后移除标签。
最后一个标签关闭后保留一个空会话入口。

`macros/list`、`macros/save`、`macros/delete` 继续管理共用快捷宏；点击执行通过目标标签的 input 完成。
`presets/list`、`presets/save`、`presets/delete` 管理共用的连接参数预设。
串口 `scripts/*` 接口已移除，返回 410，不发送板子命令。

## 复制并执行文件

`POST .../files/run` 除会话凭证外，传唯一 `requestId`，以及以下任一来源：

- `{source:"windows",path:"D:\\scripts\\test.sh"}`：由 Windows 服务读取本机文件。
- `{source:"board",path:"/root/test.sh"}`：在目标板子内部复制文件。
- `{source:"upload",name:"test.sh",data:"BASE64"}`：上传 AI 本地或浏览器选中 / 拖入的文件。

通用字段：`remoteDir` 默认 `/tmp/adb-tools`；`filename` 留空沿用原文件名；`interpreter` 默认 `sh`；
`args` 是按 Shell 引号规则拆分的参数文本；`timeout:0` 不限运行时间；`overwrite:false` 拒绝覆盖同名文件。
Windows / 上传脚本限制 2 MB，UTF-8 文本，去 BOM 并转换 CRLF。板子需有 printf、cat、cp、mv、rm 及 sha256sum / cksum / b2sum 之一。
复制到临时文件、校验、保存至目标文件后执行，副本保留。默认以 POSIX Shell 的防覆盖重定向创建目标文件，不依赖 mv -n。
复制失败不启动，退出非零也保留副本。

`files/status` 返回 `{job,settings}`；SSE 状态的 `extra.transferJob` 也有相同进度。
job 含 id、active、phase、uploadedBytes、totalBytes、remotePath、copied、exitCode 和 error。
`files/cancel` 另传当前 `jobId`，仅本标签本连接的控制者可停止。传输期间普通 input 暂停，Ctrl+C 仍可用；运行后允许交互。
相同参与者和连接代次下，相同 requestId 与相同请求内容不重复执行。请求超时先查任务，不自动生成新编号重发。

## 脚本文件预设

- `file-presets/list` 返回 `{presets,revision}`；列表只给路径与选项，导入脚本正文不进入广播或列表。
- `file-presets/save` 保存 `{id?,name,source,path,remoteDir,filename,interpreter,args,timeout,overwrite}`。
  `name` 是按钮名称；`source` 可用 windows / board。导入文件用 upload，另传 originalName 和 Base64 的 data；最大 2 MB。
  编辑已导入文件时可以保持列表返回的 stored 来源和原 id，不必重新上传；替换文件则再次传 upload。
- `file-presets/run` 传 `{id,requestId}`，需要目标 channelId 对应的控制权和本次 sessionId，返回文件执行任务。
- `file-presets/delete` 传 `{id}`，删除预设及软件管理的导入副本，不删除用户的 Windows 源文件。

以上均携带窗口凭证。保存和删除不发送板子命令，执行走相同的复制、校验和运行流程。
预设共用，运行任务按串口独立；Windows 路径在每次运行时重新读取。支持重复运行时应显式设置 overwrite:true。

## PowerShell 示例

```powershell
$base = 'http://127.0.0.1:PORT'
$channel = 'CHANNEL_ID'
function Call-Serial($action, $body) {
  Invoke-RestMethod "$base/api/serial_monitor/$action" -Method Post -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json -Compress)))
}
$joined = Call-Serial 'clients/join' @{channelId=$channel; name='AI observer'}
$actor = @{channelId=$channel; clientId=$joined.clientId; token=$joined.token; sessionId=$joined.state.extra.sessionId; after=0}
$output = Call-Serial 'output' $actor
$bytes = [Collections.Generic.List[byte]]::new()
foreach ($frame in $output.frames) { $bytes.AddRange([Convert]::FromBase64String($frame.data)) }
$null = Call-Serial 'clients/leave' $actor
@{text=[Text.Encoding]::UTF8.GetString($bytes.ToArray()); gap=$output.gap; lastSeq=$output.lastSeq} | ConvertTo-Json -Compress
```

这里的 CHANNEL_ID、端口、参数和凭证必须取本次实际值，不能默认操作第一块板子。
