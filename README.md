# ADB Tool Studio

adb 小工具集合：一个 Python 标准库后端 + 一套纯静态页面，浏览器直接打开就能用；
再套一层 Windows 原生窗口 + 托盘，就能打包成 exe。

功能包括 always-adb、adb 反向隧道、脚本执行、替换镜像、推送文件、串口监控与共享会话、HTTP 隧道。网页版和桌面版共用
同一份 `server.py` 和 `static/`，`python3 server.py` 照样能跑，不用装桌面依赖。
串口功能需要 `pyserial>=3.5,<4`；桌面依赖已包含它。终端组件随软件离线打包，不依赖 CDN。

版本变更与升级说明见 [更新记录](CHANGELOG.md)。

程序里自带一页**使用说明**（`/help`，侧边栏底部那个按钮）：功能卡片从 `/api/tools`
自动生成，每个功能的「什么时候用 / 怎么用 / 容易踩的坑 / 等价命令」写在 `static/help.js`
的 `DETAILS` 表里。加新工具时卡片会自动出现，忘了补条目只会少一段说明，不会谎报功能。

## 桌面版多了什么

| | 网页版 | 桌面版 |
|---|---|---|
| 怎么开 | 敲命令，自己开浏览器、记端口 | 双击 exe |
| 端口 | 固定 8765，撞了就起不来 | 系统随机分配，永不冲突 |
| 关掉之后 | 服务跟着没 | 缩进托盘继续跑 |
| 开机自启 | 得自己写计划任务 | 托盘里勾一下 |
| 同时开两个 | 可以，各跑各的 | 拦住，只留一个 |

## 连接方式

设置页顶部的「连接方式」在 ADB、SSH 和串口之间切换，切一次，脚本执行、替换镜像、
推送文件和反向隧道全部跟随。切到串口后侧边栏只保留串口监控和 HTTP 隧道，其余功能
隐藏；串口参数仍在串口页选择。串口页在 ADB / SSH 模式下也一直可见，可以同时使用。
SSH 使用系统 OpenSSH（Windows 10+ 自带），只支持密钥 / ssh-agent 免密，不提供
密码输入：

- 地址、端口、用户名、密钥文件分开填，不用 `~/.ssh/config` 别名
- 登录用户是 root；SSH 模式下没有 adb root / remount 步骤
- 反向隧道在 SSH 模式下默认把开发板的 22 转发到远端，页面不加新字段
- 切回 ADB 后行为与以前一致，原来的序列号不会被 SSH 的合成序列号覆盖

跑测试（标准库 unittest，不装 pytest）：

```bash
python3 -m unittest discover -s tests -v
```

## 用法

### 源码方式跑（调试用）

```bash
pip install -r requirements-desktop.txt
python3 desktop/app.py                 # 开窗口
python3 desktop/app.py --minimized     # 直接进托盘，不弹窗
```

网页版照旧：

```bash
pip install "pyserial>=3.5,<4"           # 需要串口功能时安装；其他网页工具不需要
python3 server.py                      # 默认 http://127.0.0.1:8765/
python3 server.py --port 9000 --host 0.0.0.0
```

### 打包成 exe

在 Windows 上双击 `build.bat`，或者在命令行里跑：

```bat
build.bat
```

它会建一个独立的虚拟环境 `.venv-build`（**别在全局环境里打** ——
PyInstaller 会把当前环境扫得到的包全塞进 exe，打出来又大又杂），
装依赖、生成图标、打包。产物在 `dist\ADB-Tool-Studio.exe`。

### 打包的三种方式

```bat
build.bat           普通打包，单文件 exe
build.bat dir       出文件夹而不是单文件
build.bat clean     清掉 PyInstaller 缓存重打
```

**开发期间用 `build.bat dir`**：单文件每次都要把整个包重新压一遍，改一行代码也得等很久；
文件夹模式只重写变了的那些文件，快得多，启动也快、杀软误报也少。对外发的时候再换回单文件。

**`clean` 平时不要加** —— 它会清空 PyInstaller 的缓存，每次都是全量重打。
只有改了 `build.spec`、或者怀疑缓存脏了才需要。
（缓存放在 `build\build\`。分析和 PYZ 都在里面，所以第二次打同一份代码基本是秒过。）

### 打包前会先关掉正在跑的实例

`build.bat` 的第 5 步会自动 `taskkill` 掉正在跑的 `ADB-Tool-Studio.exe`，然后把
`dist\ADB-Tool-Studio.exe` 删一次试试还占不占得住。看到这两行是正常的：

```
[5/6] 关掉正在跑的实例 ...
     发现 ADB-Tool-Studio.exe 还在跑，已经关掉它。
```

**为什么要这么干**：Windows 不允许删掉正在运行的 exe。双击开着的那个程序缩在托盘里
没退的话，PyInstaller 会在**最后一步**（分析全跑完之后）才撞上这件事，报：

```
PermissionError: [WinError 5] 拒绝访问。: '...\dist\ADB-Tool-Studio.exe'
```

那不是代码有问题，就是文件被自己占着。关掉正在跑的那个实例就好，
而且重跑很快 —— 分析结果都缓存着，只有最后的组装那一步重来。

真关不掉（比如被别的用户启动着、或者杀软咬着不放）脚本会提前停下来说清楚，
不会让你白等一场。手动去任务管理器结束 `ADB-Tool-Studio.exe` 再跑一遍就行。

## 开发时怎么快速验证（别打包一次测一次）

改完代码，**绝大多数东西根本不用打包**，源码模式就能测：

```bat
dev.bat             源码模式 + 控制台，日志和报错直接打在屏幕上（日常用这个）
dev.bat pyw         用 pythonw 跑，没有控制台
dev.bat web         只跑网页版，用浏览器看
dev.bat popup       专门测「子进程会不会弹黑框」，十几秒出结论
```

第一次跑会自动建 `.venv-build` 并装桌面依赖（约一分钟），之后就是秒开。

什么时候**才必须**真打包：

| 要验证的 | 源码模式够吗 |
|---|---|
| 界面、HTML/CSS/JS、工具逻辑（adb/ssh） | ✅ 够 |
| 托盘、开机自启、单实例、关窗缩托盘 | ✅ 够 |
| 「没有控制台」时的行为（闪黑框就是这一类） | ⚠️ 得用 `dev.bat pyw` 才复现得出来 |
| `sys._MEIPASS` 路径、依赖有没有收全 | ❌ 必须打包 |
| 杀软误报、启动速度 | ❌ 必须打包 |

最后两类只在改了 `apppaths.py`、`build.spec`、或者新增第三方依赖时才要复查。

`dev.bat` 默认带 `--force` 跳过单实例检查 —— 不然托盘里还挂着一个旧实例时，
新起的那个会直接退出（这是设计如此，但开发时很烦）。

## 目录结构

```
ADB-Tool-Studio/
├── desktop/                  ← 桌面外壳（网页版不需要这一层）
│   ├── app.py                入口：内嵌服务 + 窗口 + 托盘
│   ├── tray.py               托盘图标与菜单
│   ├── autostart.py          开机自启（HKCU 的 Run 键）
│   ├── singleinstance.py     只允许跑一个
│   ├── devcheck.py           开发用：检查子进程会不会弹黑框
│   └── make_icon.py          用标准库生成 icon.ico（改了图标要重跑一次）
├── apppaths.py               ← 路径解析：源码模式 / 打包后两种
├── spawn.py                  ← 起子进程时别让 Windows 弹黑框
├── server.py                 后端；加了 AppServer 供桌面版内嵌
├── toolbase.py  adbkit.py  tools/  static/     ← 和网页版一致
├── icon.ico
├── dev.bat                   开发回路（源码模式，秒级）
├── build.spec  build.bat  requirements-desktop.txt   打包用
```

> `dev.bat` 和 `build.bat` **必须保持 GBK 编码 + CRLF 换行**。cmd 是按系统 ANSI
> 代码页逐字节读批处理的，存成 UTF-8 的话中文注释会把解析器带跑偏 ——
> 症状是 `'EM' 不是内部或外部命令` 这种莫名其妙的报错。
> `requirements-desktop.txt` 同理要保持 ASCII：pip 在中文 Windows 上按 cp936
> 解码它，UTF-8 注释可能直接抛 `UnicodeDecodeError`。

## 打包时最容易踩的三个坑

这个 spec 里已经处理好了，但值得知道为什么：

1. **`webview/js/*.js` 和 `webview/lib/*.dll` 是包数据**，不在 `.py` 里，
   PyInstaller 的静态分析看不见，得 `collect_data_files("webview")` 收进来。
   漏了 js 的表现是「窗口能开、内容全白」。
2. **pythonnet 和 `webview.platforms.*` 是运行时才 import 的**，
   静态分析同样扫不到，得写进 `hiddenimports`。Windows 上 pywebview 靠 pythonnet
   跟 WinForms/WebView2 说话。
3. **`static/` 和配置的落点**：只读资源和可写数据必须分开（见 `apppaths.py`）。
   单文件模式下 `sys._MEIPASS` 是个临时目录，**退出就删** ——
   配置写那儿会无声无息地丢。

### 文件放在哪

| | 只读资源（static/、icon.ico） | 可写数据（config/、logs/） |
|---|---|---|
| 源码模式 | 项目目录 | 项目目录 |
| 打包后 | 包里的 `sys._MEIPASS` | **exe 旁边**；写不进去（比如装在 Program Files）才退到 `%APPDATA%\ADB-Tool-Studio\` |

可写数据（`config/`、`scripts/`、`files/`、`logs/`）默认跟着 exe 走（绿色版要能整体拷走），
也可以在**设置页**整体换到别的目录，见下面的「数据目录（设置页）」。
日志在 `<可写数据目录>\logs\app.log`。桌面版没有控制台，**启动失败第一件事就是看它**，
日志超过 512KB 会轮转成 `app.log.1`。

**如果把 exe 放在映射的网络盘上**（比如把 Linux 的 samba 目录映射成 `Z:`），有两处会自动
改用本机盘，启动日志里会写明实际位置：

- **日志** → `%LOCALAPPDATA%\ADB-Tool-Studio\logs\`。网络盘上的日志在拔掉网线之后写不进去，
  而那时恰恰最需要它。
- **WebView2 用户数据** → `%LOCALAPPDATA%\ADB-Tool-Studio\webview\`。Chromium 的缓存、
  GPU 缓存、Crashpad 都在这里，**必须**在本地盘：网络一断，渲染进程会卡死，表现出来就是白屏。
  这一类白屏跟页面代码无关，重新导航也救不回来，所以路径从一开始就不该放在网络盘上。

### 白屏 / 页面没反应时看什么

页面每 10 秒给后端发一次心跳，JS 报错也会上报，这些都写进同一份 `app.log`：

| 日志 | 意思 |
|---|---|
| `页面已连接: /scripts` | 页面加载完成、心跳通了 |
| `页面报错[error] /scripts: …` | 页面里的 JS 异常，带文件和行号；最多记 20 条，同样的错 10 秒内只记一次 |
| `页面心跳中断: /scripts 已 120 秒没有心跳（可能白屏 / 渲染进程退出 / 刚从休眠唤醒）` | 页面不再运行了。之后的 `页面心跳恢复` 会记中断了多久 |
| `检测到系统休眠 / 长时间挂起: 约 N 秒没有运行` | 进程本身被冻住了这么久（合盖、休眠、整机卡死） |
| `已重新加载页面: /scripts（心跳中断）` | 自动/手动把白掉的页面重新导航回来了 |

「缩在托盘里」时 Chromium 会把定时器压到约每分钟一次，所以阈值是 120 秒；
如果日志里这句话后面写的是「最后状态是后台」，先确认是不是只是最小化了。

**自动恢复**：窗口重新显示时，如果最后一次心跳已经超过 90 秒，程序会自动
重新加载页面（合盖休眠、把笔记本拿走再回来，就是这种情况）。画面已经白了
的时候 JS 已经跑不动，所以重新导航走的是 WebView2 本身，不依赖页面里的
`location.reload()`。未保存的表单内容会丢，但那种时候页面本来也已经不能用了。
托盘右键也有「重新加载页面」，可以随时手动来一下。

**如果是把 exe 放在网络盘（`Z:`）上跑的**：拔网线 / 合盖带走之后画面变白，
多半是 WebView2 的缓存目录跟着网络盘一起掉了，不是页面代码的问题 —— 那种情况下
页面连心跳都发不出来。新版已经把 WebView2 的用户数据和日志挪到本机盘
（`%LOCALAPPDATA%\ADB-Tool-Studio\`），窗口再显示时会自动重新导航。要彻底避免，
最稳的做法还是把 exe 拷到本机盘（比如 `D:\Tools\`）再运行，别直接从映射盘启动。

想直接看页面内部，可以开调试模式或留一个外部调试端口：

```bat
.venv-build\Scripts\python.exe desktop\app.py --force --debug
.venv-build\Scripts\python.exe desktop\app.py --force --remote-debugging-port 9222
```

或者给 `dev.bat` 设个环境变量（`dev.bat` 本身不转发参数）：

```bat
set ATS_DEBUG=1
dev.bat
```

`--debug` / `ATS_DEBUG=1` 会打开窗口内的 DevTools（右键 → 检查，或
`Ctrl+Shift+I`）。**白屏时窗口里的 DevTools 可能点不开**，这时候用
`--remote-debugging-port 9222`，再用 Edge 打开 `http://127.0.0.1:9222`，
从外面连进去看 Console。打包后的 exe 同样支持这两个参数。

## 两个必须知道的前提

- **WebView2 运行时**：pywebview 在 Windows 上靠 Edge 的 WebView2，Win11 和装了 Edge 的 Win10 都自带。
  pywebview 已经把 SDK 和 Loader DLL 一起打包了，缺的只是运行时。
  程序启动时会查一眼注册表，查不到就直接用系统浏览器打开兜底，不会白屏。
  实在没有的话装一下：[WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)。
- **杀软误报**：PyInstaller 打出来的 exe 被拦是常事（尤其 onefile）。
  已经关掉 UPX 压缩降低概率，但还是可能需要加白名单，或者换成 onedir 模式。

## 托盘的用法

- **双击** 打开窗口；**右键** 出菜单
- 「重新加载页面」= 把当前页面重新导航一次。白屏或者画面卡住时用这个，
  页面自己已经跑不动了，所以它是从窗口这一层重新加载
- 关窗口（点 ×）**不退出**，只是收进托盘；要真退出走托盘的「退出」
- 「全部停止」= 把所有工具的后台任务都停掉（比如掐掉 ssh 隧道、中断一次烧写）
- 「开机自启」勾上后写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，
  只要用户权限、不弹 UAC。想取消就再点一下，或者去任务管理器的「启动」页关

## 现有功能

### 1. always-adb（`/always-adb`）

`_always_adb.bat` 的 Web 版：设置 `force_adb` → 成功了就 `root` + `sync` → 等一会儿 → 再来一轮；设置失败就按固定间隔重试。

| 原 bat | 本程序 |
|---|---|
| `:MAIN_LOOP` | 后端循环线程 |
| `:RETRY_FORCE_ADB` | 失败重试的内层循环 |
| `timeout /t 1` / `/t 10` | `retryInterval` / `waitSeconds`，页面可改 |
| `adb.exe root` / `shell "sync"` | `doRoot` / `doSync` 开关 |
| `Ctrl+C` 停不干净 | 「停止」会打断正在进行的等待，**0.5 秒内退出** |

比 bat 多做的几件事：

- **失败判定更严**：bat 只看 `errorlevel`。有些 adb 版本在 `settings put` 被系统拒绝时仍返回 0，只在输出里留一句 `SecurityException`；这里连输出一起看。
- **`root` 之后等设备回来**：`adb root` 会重启 adbd，紧接着的 `sync` 常常打到 "device not found"。`waitAfterRoot`（默认开）会先 `adb wait-for-device`。
- **root 假成功会被点破**：production build 上 `adb root` 返回 0 但打印 `adbd cannot run as root`，这里记一条警告，不假装成功。
- **多设备**：多于一台时必须在页面选定序列号，否则 adb 会报错。

### 2. adb 反向隧道（`/ssh-tunnel`）

把本机 adb server 反向映射到远程主机，等价于：

```bash
ssh -R 5037:127.0.0.1:5037 -N user@host
```

建好之后，**在远程主机上直接敲 `adb devices`，就能看到接在本机上的设备**（远程 adb 客户端默认就连 `127.0.0.1:5037`）。

页面可调：

| 参数 | 说明 |
|---|---|
| 远程主机 / SSH 用户名 / SSH 端口 | `user@host` 和 `-p`；**主机和用户名默认留空**，第一次用自己填（填过的存在 `config/ssh_tunnel.json` 里） |
| 远程绑定端口 | `-R` 的远程那一头，默认 `5037`；**改过之后服务端 adb 要设 `ANDROID_ADB_SERVER_PORT`** |
| 本地地址 / 本地端口 | `-R` 转发到本机的什么地址，默认 `127.0.0.1:5037` |
| 私钥文件 | `-i` + `IdentitiesOnly=yes`；留空用 ssh 默认密钥 |
| 主机指纹校验 | `accept-new` / 严格 / 不校验，对应 `StrictHostKeyChecking` |
| 断线自动重连 + 间隔 | ssh 退出后自动重新拉起 |
| 发送心跳保活 | `ServerAliveInterval=15` + `ServerAliveCountMax=3` |
| 禁止交互式提问 | `BatchMode=yes`，没有终端时快速失败而不是傻等 |
| 绑定到 0.0.0.0 | `-R 0.0.0.0:port:...`，**需要远程 sshd 开 `GatewayPorts`** |

页面顶部实时显示**这条命令的实际内容**，改了参数会跟着变，带「复制」按钮 —— 想手动敲一遍或者写进脚本都可以。

ssh 的常见报错会被翻译成一句人话（认证被拒、指纹校验失败、端口占用、网络不通……），每条只提示一次。

**远程端口被占用时**（`Warning: remote port forwarding failed for listen port ...`）：

- 页面左上角的状态变成「远程端口 5037 被占用」，「远程绑定端口」下面的提示标红，
  并直接给出一个建议值（当前端口 +1）
- 日志里写清楚：改哪个输入框、改成多少、服务端要跟着执行什么
- 如果是勾了「绑定到 0.0.0.0」才失败，还会提醒检查远程 sshd 的 `GatewayPorts`

**换端口之后**，服务端的 adb 客户端默认还是连 `5037`，必须让它改指隧道端口：

```bash
export ANDROID_ADB_SERVER_PORT=30717
```

这条提示在两个地方出现：远程端口不是 `5037` 时，页面在端口输入框下面常驻显示；
隧道建立后，日志里也会再写一遍（认证已过、进程活着），并且建议写进 `~/.bashrc` 持久化。

此外，第一次打开这个页面会弹窗提醒：

- 服务器的远端绑定端口如果被占用，需要更换端口，并在服务器端 `~/.bashrc`
  中添加 `export ANDROID_ADB_SERVER_PORT=<远程绑定端口>`
- 弹窗里的命令可以一键复制；换端口保存后，命令里的值会跟着更新
- 勾选「不再提示」再点「知道了」，以后进这个页面就不自动弹了
- 但只要改过参数并保存（点「建立隧道」时带着改过的参数也算），就会再弹一次 ——
  端口可能已经变了，命令要跟着换

> 「隧道已建立」这个判断是**启发式**的：`ssh -N` 成功时什么都不输出，没有可靠的信号。
> 程序的做法是——ssh 进程活过约 3 秒还没退出，就认为连上了（绑定失败、认证失败
> 因为 `ExitOnForwardFailure=yes` + `BatchMode=yes` 会在一秒内退出）。
> 判断早了也只是多一条提示，不会影响隧道本身。

**前提**：本机得有个活着的 adb server 在监听 `5037`（`adb start-server`）。隧道本身只是转发的管道，本地没有监听者的话，远程连过来会被拒。

### 3. 脚本执行（`/scripts`）

把本地脚本推到设备上，用 `adb shell sh` 跑，输出实时回到日志。等价于：

```bash
adb -s <序列号> push check.sh /data/local/tmp/ats-0d30815d-check.sh
adb -s <序列号> shell sh /data/local/tmp/ats-0d30815d-check.sh
```

**注意脚本是在设备上执行的**，不是在本机跑。设备上要有 `sh`（Android 都有）。

| 参数 | 说明 |
|---|---|
| adb 路径 | 默认用跟程序放在一起的 adb，其次 PATH |
| 目标设备 | 不选时只有「恰好一台在线」才自动选；多台必须自己选 |
| 远程目录 | 默认 `/data/local/tmp`，必须是 `/` 开头的绝对路径 |
| 超时 | 单次执行上限，默认 60 秒 |
| 循环执行 | 勾上后同一份脚本反复跑，用来做老化/压测 |
| 间隔 | 上一轮结束后等多久再开下一轮，默认 60 秒；填 0 就是一轮接一轮 |
| 次数 | 跑满这么多轮自动停；0 = 不限，跑到手动点「停止」 |
| 失败即停 | 不勾（默认）时某轮失败照常进入下一轮，勾上才在这一轮失败后停下 |
| 脚本参数 | 跟着选中的脚本保存；空格分隔，支持 `"..."` 和 `'...'`，执行时接在设备上的 `sh` 命令后面 |

脚本库：

- 「导入脚本…」打开文件浏览，也可以直接把文件拖到脚本库下方的任意位置（整个区域都是投放区）；**只导入，没有页内编辑器**
- 导入时去 UTF-8 BOM、把 CRLF 换成 LF —— 不换的话 Windows 上写的 `.sh` 到板子上必报 `: not found`
- 导入后的名字可以就地改，删除要点两次（第二次才算数，防手滑）
- **每次执行都重新推一份**，不做「设备上已有就跳过」：列表里显示的是哪份，跑的就一定是哪份
- 设备上的文件名带脚本 id 前缀（`ats-0d30815d-check.sh`），两个同名脚本不会互相覆盖
- 一次只跑一个，跑的时候不能删、不能再启动第二个
- 循环时每轮都重新推送一次，日志里以 `=== 第 3 轮 ===` 分隔，顶部徽标显示「运行中 · 第 3 轮」；
  「已执行」按轮计数，所以在跑满 N 轮之后就是 N
- 「停止」在轮间的等待里也能立刻打断；循环结束时日志会写「已跑满 N 轮，循环结束」或
  「循环已停止，共完成 N 轮」
- **参数跟着脚本存**：切回这个脚本时输入框里还是上次那串，失焦和执行前各存一次。
  带空格的参数要加引号（`--name "hello world"`）—— 后端会按设备上 `sh` 的规则再转义一层，
  不会到设备那头被拆成两个；引号没闭合直接拒绝执行，不会推到板子上白跑一趟
- 「停止」只是断开 adb 连接，**设备上正在跑的命令不一定跟着退出**
- **双击脚本库里的条目** = 选中并直接执行，和点「执行选中脚本」一样（勾了「循环执行」就按循环参数跑，不是只跑一轮）

### 4. 替换镜像（`/replace-image`）

把一个或多个本地镜像推到设备上，`dd` 写进对应的分区，全部成功后重启。等价于：

```bash
adb -s <序列号> push ~/rk3576_r8/kernel-6.1/boot.img /mnt/ats-47fb54bd-1-boot.img
adb -s <序列号> shell "dd if=/mnt/ats-47fb54bd-1-boot.img of=/dev/block/by-name/boot_a bs=1048576"
adb -s <序列号> shell "dd if=/mnt/ats-47fb54bd-1-boot.img of=/dev/block/by-name/boot_b bs=1048576"
adb -s <序列号> push ~/rk3576_r8/kernel-6.1/dtbo.img /mnt/ats-47fb54bd-2-dtbo.img
adb -s <序列号> shell "dd if=/mnt/ats-47fb54bd-2-dtbo.img of=/dev/block/by-name/dtbo_a bs=1048576"
adb -s <序列号> shell "dd if=/mnt/ats-47fb54bd-2-dtbo.img of=/dev/block/by-name/dtbo_b bs=1048576"
adb -s <序列号> shell "reboot"
```

**这个功能会直接写块设备，写错了设备就起不来。** 页面上的流程是：

1. 选一个预设（镜像与目标列表 + 推送目录 + 是否重启）
2. 点「执行选中预设」，或**直接双击列表里的预设** → 确认条会逐条列出「哪个镜像写到哪个分区」
3. 点「确认烧写」才真的开始

双击只是省掉「单击 + 点执行」两下，**确认条一步不少**。

预设：

- 一个预设可以有**多行「镜像 → 目标」**：`boot.img` 写 `boot_a`、`boot_b`，`dtbo.img` 写 `dtbo_a`、`dtbo_b` 都行；
  同一个镜像推到设备上一次，再分别 `dd` 到它的每个目标
- 目标可以写完整路径，也可以只写分区名（`boot_a boot_b`），只写名字时自动补成
  `/dev/block/by-name/`；一行里多个目标用空格或逗号分隔
- 同一个分区不能同时分给两个镜像，保存时就会拦下来
- 老的单镜像预设会在读取时自动折成一行，不用重新建
- 镜像**不复制进程序目录**，只记绝对路径 —— boot.img 动辄几十上百 MB，复制一份既费磁盘，改了源码目录里的文件还得再导一次
- 名称只是列表里的标签，不影响烧写；留空就用第一个镜像的文件名（`boot.img` → `boot`）
- 每行的「浏览…」在桌面版里直接弹系统的选文件对话框（和「导入脚本」一样），选完只把完整路径填回来；
  默认只看 `.img` / `.bin` / `.raw` / `.iso`。用浏览器跑网页版时浏览器不会把完整路径交给页面，退回服务端的目录浏览器
- 路径输入框可以直接粘贴；网页版的目录浏览器里可以回车跳转、换 Windows 盘符
- 推送目录默认 `/mnt`

执行时依次过这几道闸，**任何一道不过都不写分区，更不会重启**：

| 步骤 | 做什么 | 不过关时 |
|---|---|---|
| 参数校验 | 所有镜像存在且非空；目标是 `/dev/` 下的路径，禁止 `..` 和 shell 元字符；同一分区不能分给两个镜像 | 直接放弃 |
| 预检 `test -b` | **先把所有目标验一遍**，确认都是块设备（符号链接会跟过去） | 直接放弃 |
| 预检 `blockdev` | 每个镜像都不大于对应分区（设备没有 `blockdev` 时只警告） | 直接放弃 |
| `push` | 每个镜像推到 `<推送目录>/ats-<预设 id>-<序号>-<文件名>`，只推一次 | 直接放弃 |
| `wc -c` | 核对设备上的字节数和本地一致 | 直接放弃 |
| `dd` | 逐个目标写分区；返回码非 0，或输出里有 `No space left` / `I/O error` / `Permission denied` 也算失败 | 停止，不重启 |
| `sync` + `reboot` | 所有 dd 都成功后才执行 | — |

先验全再写，是为了 A/B 分区：写了一半才发现 `boot_b` 不存在，比一个都没写更麻烦。

几个要知道的点：

- 参数里的「单步超时」默认 600 秒，每次 push / dd 各算各的；大镜像推得慢就把这个调大（最大 7200 秒）
- 写 `/dev/block/by-name/...` 通常需要 adbd 已经是 root；没有权限时 dd 会失败，程序会中止并且**不重启**
- 中途失败或点「停止」时，**已经写进去的分区不会回滚**，日志里会写清楚「已写入 N/M 个分区」；
  这时设备上的 A/B 两个槽可能对不上，需要重新完整烧一次
- 「停止」在 dd 中途生效时，当前分区可能只写了一半，程序不会自动重启
- 推上去的镜像烧完不删，重启后还在推送目录里（`/mnt` 是 tmpfs 的话重启自然消失）
- 网页版退回的目录浏览器能列本机任意目录，这是「只记录路径」的代价；服务默认只监听 `127.0.0.1`，用 `--host 0.0.0.0` 时请记住整站本来就没有鉴权
- 桌面版的选文件对话框走的是 pywebview 的 `js_api`（`PageApi.pick_image`），只有 exe / `dev.bat` 里才有；浏览器里没有这座桥

### 5. 推送文件（`/push-file`）

普通的 `adb push`：把本地文件搬到设备上的指定目录，**不写分区、不重启**。

左边只有两块：**参数**（adb 路径、目标设备）和**推送内容**。推送内容顶上用
「临时文件 / 预设」两个标签切换推什么；页头那个「开始推送」推的永远是当前标签里的东西，
不另设第二个主按钮。

**临时文件标签**

- 源文件有两种加法：拖进那个虚线框（拖拽范围就是框本身，拖到框外不会上传），
  或点「选择文件…」多选。桌面版和网页版都这样 —— 窗口里的页面拿不到本机完整路径，
  能拿到的只有 `File` 对象，所以统一「先传到后端再推」
- 上传是流式写盘（临时目录 `ats-push-*`），不把整个文件读进内存；程序退出时删掉临时副本。
  本机的原文件不会被复制进程序目录，也不会被改
- 推送目录自己填，或点「浏览」在设备上选：只列目录（`adb shell ls -a -p -L`），
  路径带空格会按设备上 `sh` 的规则转义。快捷按钮 `/data/local/tmp`（默认）、
  `/sdcard/Download`、`/mnt` 只是填进输入框，仍要保存
- 设备上同名文件会被直接覆盖，日志里会写最终路径；一批里有同名文件时先警告
- 一个文件失败不影响后面的，最后汇总「成功 N 个，失败 M 个」
- 「停止」只打断**正在推的那一个**；已经推完的文件不会回滚，当前这个可能只推了一半
- 单个文件上限 4 GB；推送超时按大小放宽：至少 120 秒，每 1 MB 再加 1 秒，最多 7200 秒
- 推送目录必须是 `/` 开头的绝对路径，相对路径在页面上就会被拦下

**预设标签**

- 一个预设 = 名字 + 设备上的目录 + 一组本地文件。推送时才从原位置读，
  换机器、挪了文件，界面上会提示找不到并跳过那一个
- 加文件和临时文件一样有两种方式：拖进虚线框，或点「选择文件…」
  - **桌面版点按钮**：直接弹系统的多选对话框（原生桥 `pick_files`），
    拿到的是本机完整路径，只记路径、不复制
  - **拖进去，或在网页版里选**：浏览器只给 `File` 对象、没有路径，
    所以先把文件复制一份到数据目录 `files\push_file\`，预设记的是这份副本的路径。
    内容相同（按 SHA-1）只存一份；从预设里移除、或删掉预设后，
    没有别的预设在用的副本会被清掉
- 「已保存的预设」这一块可以点标题收起（和左边参数区块一样，开合状态也会记住），
  收起后标题行仍显示预设个数和「新建」；展开时列表最多占 240px，多了在列表里滚，
  不会把下面的编辑表单一直往下顶
- 选中列表里的预设后，页头「开始推送」就按预设执行，不用往虚线框里加文件；
  **双击列表里的预设**等于选中它再点「开始推送」；
  表单有未保存的修改时会拦住，先保存再推
- 清单存在 `config/push_file.presets.json`（运行时数据，不进仓库）；同名文件在设备上
  后面的会覆盖前面的，保存时日志里会警告
- 预设里有文件被删了不会阻止推送：找不到的跳过并在日志里记一笔，其余照推
- 标签页的选择记在 `localStorage`（`ats-push-mode`），下次打开还是上次那个

**只读分区（root + remount）**

- 开关只在「预设」标签里出现：勾上后，推送前依次执行 `adb root` → `adb wait-for-device`
  → `adb remount`，三步都成功才开始推
- 任何一步失败就停在这一步，不会接着让每个文件各报一次只读错误：
  `adb root` 失败（生产版固件常见）提示先解锁 / 换 eng 版本；
  `adb remount` 失败提示可能需要 `adb disable-verity` 后重启
- 这个设置跟着参数一起保存，下次打开仍在

### 6. 串口监控与共享会话（`/serial-monitor`）

连接板子串口，支持终端输入、选中自动复制 / 右键粘贴、快捷宏、接收日志、Shell 脚本和串口会话预设；
配套的「HTTP 隧道」可把本机 HTTP 服务端口反向映射到远程服务器。
人和 AI 可同时监控，通过交接控制权轮流发送；服务器也可经 SSH 隧道接入。

使用步骤和通道命令见 **[串口监控 README](docs/serial-monitor/README.md)**；
AI 操作说明见 [adb-tools-serial 技能](ai-skills/adb-tools-serial/SKILL.md)。

## 日志过滤

每个页面的日志框上方有一排按钮：`全部` 加上 `命令 / 信息 / 成功 / 警告 / 失败` 五类，
后面跟的是这一类当前有多少条。点一下隐藏这一类，再点恢复。
`全部` 是反选：有类型被关掉时点它**全部打开**，已经全开时点它**全部关掉**；
不全开时它会变成 `全选`。

- `命令` 这一类的行（标签和命令原文）用蓝墨色显示，和终端里「这是要执行的命令」一个道理；
  它表达的是类型不是状态，所以既不占状态色，也不改左侧的警告/错误色条
- 过滤只切显示，**不会删日志**，关掉再打开就又是原样；关掉之后新来的同类日志也一样隐藏，但计数照加
- 选择存在 `localStorage` 里，换页面、重开窗口都沿用
- 一类都不剩时日志框中间会提示「没有符合当前过滤条件的日志（共 N 条）」，不会看起来像卡住了

## 数据目录（设置页）

侧边栏底部的**设置**可以改 `config/`、`scripts/`、`files/`、`logs/` 存在哪。
换位置有两种方式：

- **复制并切换**：把当前数据复制到新位置，再切过去。目标里已有的同名文件会先列出来
  让你再确认一次，旧目录只复制不删除，后悔了把路径填回去就行。
- **使用已有目录**：目标目录里本来就有旧配置（备份、旧安装、另一台机器拷来的），
  直接认它当数据目录。切换前会列出里面找到的子目录和文件数；只写指针，
  **不复制、也不修改**那个目录。目录必须已经存在，且至少含有下面一个子目录。

- 数据目录内容：`config/`（参数、预设、清单）、`scripts/`、`serial_scripts/`（串口脚本库）、`files/`（推送文件副本）、`logs/`
- 指针文件 `data_dir.json` 永远留在**默认**数据目录里；它不跟着搬，否则下次启动就找不到新位置
- 切换**立即生效**：后端重建工具实例，新配置从新目录读；桌面版的 `app.log` 也会改写到新目录
- 有工具正在运行 / 停止中时不允许切换，先点侧边栏的「全部停止」
- 其他已经打开的页面不会自动换实例，切换完成后刷新一下
- 新目录被删掉、U 盘没插或写不进去时，启动会回退默认位置，设置页会写明原因；
  这时点「恢复默认位置」可以清掉失效指针
- 推送预设记的是 `files/push_file/` 下副本的绝对路径：复制切换时会一起改到新路径，
  所以删掉旧目录后预设照样能用；使用已有目录时保持原样，如果那个目录是手动拷到
  新路径的，个别预设可能还指向旧位置，需要重新选一下文件
- **网络盘例外**：`logs/` 落在 Windows 映射盘 / UNC 共享上时仍写本机
  `%LOCALAPPDATA%\ADB-Tool-Studio\logs\`；设置页的「日志实际写入」显示真实路径
- 网页版拿不到原生文件夹对话框，直接填写或粘贴路径；桌面版点「浏览…」选文件夹
- 服务仍然没有鉴权，默认只监听 `127.0.0.1`。能打开设置页的人就能改数据目录，
  用 `--host 0.0.0.0` 暴露到局域网时请记住这一点

## 左边的参数区可以收起

五个工具页左边的参数区分成了几块（参数 / 设备 / 脚本库 / 预设 / 源文件 / 推送目录 …），
每块标题左边有个三角：**▾ 是展开，◂ 是收起**，点标题那一行就开合，Tab 到标题上按空格或回车也行。

- 默认全部展开，和以前一模一样，只是多了个箭头
- 收起之后只留标题那一行，日志区会把腾出来的高度吃掉
- 标题行里的按钮（「导入脚本…」「刷新」这些）照常点，不会顺手把整块收起来
- 开合状态按页面分别记在 `localStorage`（键名 `ats-groups-closed`），换页面、重开窗口都沿用；
  隐私模式下只是不记忆，开合照常
- 日志区本身不收起 —— 它是这个页面最主要的内容，收起来只会让人以为坏了

## 侧边栏底部的两个状态

侧边栏最下面有两行独立的状态，颜色和文字同时表意：

- **服务**：页面与本地后端的 HTTP 连接。每 3 秒请求一次 `/api/tools`，失败自动重试；
  后面跟的「推送正常 / 推送重连中」是当前页 SSE 长连接的状态。
  它只表示页面和后端之间通不通，**不代表 adb 设备或 adb server 的状态**。
- **设备**：当前页面工具看到的 adb 设备。后端常驻 `adb wait-for-device` /
  `wait-for-disconnect`，设备上线、掉线会立即推送，不依赖轮询。
  在线时绿点并显示序列号；待授权/离线时黄点并说明原因；没有设备是灰点。
  ssh 隧道这类不涉及 adb 的页面不显示这一行。它**不代表 Web 后端连接状态**。

窄窗口（≤1000px）侧边栏收成图标条：通道只留圆点，底部四个按钮换成一字图标
（■ / ◐ / ? / ⚙），完整说明放在悬浮提示（`title`）里。

## 加新功能

1. 在 `tools/` 下写一个 `Tool` 子类，实现 `default_config()` / `sanitize_config()` / `run_loop()`；
   想要卡片摘要就覆盖 `brief()`，想要额外状态就覆盖 `extra()`。
2. 在 `tools/__init__.py` 的 `TOOL_CLASSES` 里加一行。
3. 在 `static/` 下加一个页面，用 `common.js` 里的 `ToolClient` / `LogConsole` / `paintBadge`。

路由、SSE、启停、配置持久化都是基类给的，不用重复写。
**桌面版不用改** —— 它只是把同一份 registry 和静态页面套进窗口而已。

## HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 一级页面 |
| GET | `/<page>` | 二级页面，如 `/always-adb`、`/ssh-tunnel`、`/scripts`、`/replace-image`、`/push-file`、`/serial-monitor`、`/help`、`/settings` |
| GET | `/api/tools` | 所有工具的状态摘要（一级页面用） |
| GET | `/api/settings` | 数据目录现状：当前 / 默认 / 日志实际路径、指针状态、各目录文件统计、正在运行的工具 |
| POST | `/api/settings/data-dir` | 切换数据目录。默认复制：`path`、`overwrite`；`reset: true` 回默认。使用已有目录：`mode: "adopt"` + `path`，加 `dryRun: true` 只检查并返回预览（不改状态）。有工具在跑时 409；复制时目标有同名文件返回 409 + `conflicts` / `conflictCount` |
| GET | `/api/<id>/state` | 单个工具的全量状态 + 最近 500 条日志 |
| GET | `/api/<id>/events` | SSE 流，事件：`snapshot` / `state` / `log` |
| GET | `/api/<id>/devices` | 刷新并返回设备列表（always-adb、脚本执行、替换镜像、推送文件） |
| POST | `/api/<id>/start` | 启动，body 可带选项（always-adb `once`、脚本执行 `scriptId`、替换镜像 `presetId`、推送文件 `presetId`：按预设推，不传则推虚线框里的文件） |
| POST | `/api/<id>/stop` | 停止，会打断正在进行的等待并杀掉子进程 |
| POST | `/api/<id>/config` | 更新配置，按补丁合并，字段范围夹紧后落盘 |
| POST | `/api/<id>/preview` | 只返回命令行预览，不执行（隧道） |
| POST | `/api/<id>/logs/clear` | 清空服务端日志历史 |
| POST | `/api/client/heartbeat` | 页面每 10 秒一次的心跳，用于检测白屏 / 渲染进程退出 |
| POST | `/api/client/log` | 页面里的 JS 报错上报，写进桌面版的 `app.log` |
| POST | `/api/script_runner/scripts/import?name=` | 导入脚本，body 是原始字节（上限 2 MB） |
| POST | `/api/script_runner/scripts/rename` | 脚本改名 |
| POST | `/api/script_runner/scripts/delete` | 删除脚本（执行中返回 409） |
| POST | `/api/script_runner/scripts/args` | 保存某个脚本的参数（`id` + `args`） |
| POST | `/api/replace_image/presets/save` | 新建或更新镜像预设 |
| POST | `/api/replace_image/presets/delete` | 删除预设（烧写中返回 409） |
| POST | `/api/replace_image/fs/list` | 列本机目录，供网页版的镜像浏览器用（`path` + `all`） |
| POST | `/api/replace_image/fs/stat` | 查一个本地文件是否存在、多大 |
| POST | `/api/push_file/files/upload?name=` | 上传一个待推送文件，body 是原始字节（流式写盘，上限 4 GB，必须带 `Content-Length`） |
| POST | `/api/push_file/files/remove` | 从待推送列表移除一个（`id`；推送中返回 409） |
| POST | `/api/push_file/files/clear` | 清空待推送列表（推送中返回 409） |
| POST | `/api/push_file/fs/list` | 列设备上的目录，供目录浏览器用（`path`；只返回目录） |
| POST | `/api/push_file/presets/upload?name=` | 把一个文件复制进预设文件目录 `files/push_file/`，返回副本的绝对路径（拖拽 / 网页版选文件用，流式写盘，上限 4 GB） |
| POST | `/api/push_file/presets/save` | 保存或新建预设（`id` 可空、`name`、`dir`、`files` 为路径或 `{path}` 列表） |
| POST | `/api/push_file/presets/delete` | 删除预设（`id`；正在推送这个预设时返回 409） |

工具自己的动作走 `Tool.api()` 这个通用出口（`server.py` 里不用为每个功能加分支），
返回 `None` 表示不认识这个 action，最后统一落到 404。

串口页面通过 `/api/serial_monitor/clients/join` 获取本窗口凭证，其余写请求携带
`clientId`、`token` 和 `sessionId`。`ports` 枚举端口，`start` 连接，`stop` 断开，
`clients/heartbeat` / `rename` / `leave` 管理窗口，`control/acquire` / `release` 交接控制权，
`input` 发送 Base64 字节（带 `writeId`，最近 256 次成功写入可去重），`output` 按接收序号补齐。
SSE 在通用事件外增加 `serial`（带序号的原始接收块）和 `serial_tx`（仅发送元数据）。
令牌仅存在页面内存中，不出现在广播或公共状态里；`config` 通用接口不接受串口参数更新，
参数随 `start` 一起验证并应用。上述接口为本机页面内部使用，其他工具的接口保持原样。

串口脚本接口同样使用窗口凭证：`scripts/list`、`scripts/get`（`id`）、`scripts/save`
（`id` 可空、`name`、`content`）、`scripts/delete`（`id`）管理脚本库。`scripts/run`
携带 `sessionId`、`requestId`（每次有意执行的新编号）、`content` 或 `scriptId`，以及可选的
`interpreter`、`args`、`remoteDir`、`timeout`；`scripts/cancel` 携带 `sessionId` 和 `jobId`。
执行/停止都要求当前控制权。任务状态在 `extra.scriptJob` 中推送，包含阶段、字节进度和
最终 `exitCode`，不广播脚本内容或参数。重复的同一执行请求不会再次启动脚本。

快捷宏接口使用同一窗口凭证：`macros/list` 返回 `{macros,revision}`；`macros/save` 接收
`id`（新增时为空）、`name`、`content`、`ending`（`none` / `cr` / `lf` / `crlf`）；
`macros/delete` 接收 `id`。保存只写本机配置，终端点击宏时将内容及选定结尾通过通用
`input` 接口发送，因此继续受控制权、会话编号和输入请求去重检查。状态只广播
`extra.macroRevision`，不会把宏正文或窗口令牌塞进公共快照。

文件上传是唯一的例外：`files/upload` / `presets/upload` 在 `server.py` 里赶在 `_read_body()`
之前接走，直接交给工具的 `upload(rfile, length, query, action)` 边读边写盘 —— 通用那条路
有 2 MB 上限，而这里可能是几个 GB。响应用完就关连接（中途拒绝时请求体可能没读完，
keep-alive 会串包）。

设备列表不靠前端轮询来发现上线：页面第一次请求 `/api/<id>/devices` 后，后端会为这个工具
常驻一条 `adb wait-for-device`（当前无设备）或 `adb -s <序列号> wait-for-disconnect`（已有设备）。
设备上线/掉线时重新查一次列表，通过 SSE 的 `state` 事件推给页面；空闲时没有轮询开销。
配置里的 adb 路径或序列号一变，旧的等待会被杀掉、按新配置重建；程序退出时一并清理。

## 注意

- 服务本身**没有鉴权**。桌面版默认只监听 `127.0.0.1`，不对外。
  真给 `--host 0.0.0.0` 暴露到局域网时，同网段任何人都能通过这个页面跑 `adb root`、
  或者在你的机器上开 ssh 隧道。
- 页面上的设备型号、adb 报错原文、ssh 输出都按**纯文本**渲染，不拼 HTML（这些是不可信数据）。
- 状态颜色只做辅助：每种状态都同时带图标和文字，色觉障碍或黑白打印下同样可读。
- 反向隧道是把「本机的 adb 控制权」交给远程主机 —— 只在可信的远程主机上开。
