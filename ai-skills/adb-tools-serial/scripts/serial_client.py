#!/usr/bin/env python3
"""Portable, standard-library client for ADB Tool Studio shared serial sessions."""
import argparse
import base64
import codecs
import getpass
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlencode, parse_qs
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

FORMAT = "adb-tools-serial-v1"
API = "api/serial_monitor/"


class BridgeError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def local_url(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
            or parsed.username or parsed.password):
        raise BridgeError("仅支持软件的本机 HTTP 共享地址")
    port = parsed.port or 80
    if not 1 <= port <= 65535:
        raise BridgeError("共享地址端口不合法")
    host = "[::1]" if parsed.hostname == "::1" else parsed.hostname
    return "http://%s:%d/" % (host, port)


class Bridge:
    def __init__(self, url=None, session_file=None, timeout=5, channel_id=None):
        self.timeout = timeout
        self.path = Path(session_file).expanduser().resolve() if session_file else None
        self.session = {}
        if self.path and self.path.exists():
            if self.path.stat().st_size > 16384:
                raise BridgeError("会话文件过大")
            self.session = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.session, dict) or self.session.get("format") != FORMAT:
                raise BridgeError("不是本工具生成的会话文件")
            if any(not isinstance(self.session.get(key), str) for key in ("url", "clientId", "token")):
                raise BridgeError("会话文件缺少地址或窗口凭证，请重新 join")
        self.url = local_url(url or self.session.get("url") or "")
        if self.session and self.url != local_url(self.session["url"]):
            raise BridgeError("共享地址与会话文件不一致，请为另一个服务重新 join")
        channel_id = channel_id or (parse_qs(urlsplit(url).query).get("channelId", [None])[0] if url else None)
        saved_channel = self.session.get("channelId")
        if channel_id and saved_channel and channel_id != saved_channel:
            raise BridgeError("串口标签与会话文件不一致，请为目标标签重新 join")
        self.channel_id = channel_id or saved_channel or ""
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        tools = self.request("api/tools").get("tools", [])
        if not any(tool.get("id") == "serial_monitor" for tool in tools):
            raise BridgeError("该地址没有共享串口功能，请核对地址或软件版本")

    def request(self, route, body=None):
        if route.startswith(API) and self.channel_id:
            if body is None:
                route += ("&" if "?" in route else "?") + urlencode({"channelId": self.channel_id})
            else:
                body = {**body, "channelId": self.channel_id}
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(self.url + route, raw, {"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                result = json.loads(response.read(2 * 1024 * 1024))
        except HTTPError as exc:
            try:
                error = json.loads(exc.read(4096)).get("error", "HTTP %d" % exc.code)
            except (ValueError, UnicodeError):
                error = "HTTP %d" % exc.code
            if exc.code == 401:
                error += "；请重新 join 并观察当前会话后再取得控制权"
            raise BridgeError(error, exc.code) from None
        except (URLError, TimeoutError, OSError):
            raise BridgeError("本机接口连接失败或超时；写入结果可能未知，未自动重发，请核对软件和终端状态") from None
        if not isinstance(result, dict):
            raise BridgeError("接口响应不是有效的状态对象")
        if result.get("ok") is False:
            raise BridgeError(result.get("error") or result.get("message") or "接口返回失败")
        return result

    def state(self):
        return self.request(API + "state")

    def save(self):
        if self.path is None:
            handle, name = tempfile.mkstemp(prefix="adb-tools-serial-", suffix=".json")
            os.close(handle)
            self.path = Path(name)
        self.session.update(format=FORMAT, url=self.url)
        if self.channel_id:
            self.session["channelId"] = self.channel_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=self.path.name + ".", dir=str(self.path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(self.session, stream, ensure_ascii=False)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def sync(self, state):
        actual = state["extra"].get("channelId")
        if actual and self.channel_id and actual != self.channel_id:
            raise BridgeError("接口返回了其他串口标签，已停止操作")
        if actual:
            self.channel_id = actual
        sid = state["extra"]["sessionId"]
        changed = sid != self.session.get("sessionId", "")
        if changed:
            self.session.update(sessionId=sid, after=0, utf8="")
        if self.session.get("token"):
            self.save()
        return changed

    def post(self, action, body=None, generation=False):
        if not self.session.get("token"):
            raise BridgeError("请先 join，再使用返回的 --session-file")
        if generation and self.state()["extra"]["sessionId"] != self.session.get("sessionId"):
            raise BridgeError("板子会话已变化；请先 status/read 重新观察并取得控制权，未发送数据")
        return self.request(API + action, {**(body or {}), "clientId": self.session["clientId"],
                                          "token": self.session["token"],
                                          "sessionId": self.session.get("sessionId", "")})

    def status(self, state=None):
        state = state or self.state()
        changed = self.sync(state)
        extra = state["extra"]
        owner = extra.get("controller")
        return {"ok": True, "url": self.url, "sessionFile": str(self.path) if self.path else None,
                "sessionId": extra["sessionId"], "sessionChanged": changed,
                "channelId": self.channel_id, "connected": extra["connected"], "phase": extra["phase"], "error": extra["error"],
                "connection": extra.get("connection") or state["config"], "controller": owner,
                "isController": bool(owner and owner["clientId"] == self.session.get("clientId")),
                "firstSeq": extra["firstSeq"], "lastSeq": extra["lastSeq"]}

    def join(self, name):
        if not self.channel_id:
            try:
                channels = self.request(API + "channels").get("channels", [])
            except BridgeError as exc:
                if exc.status != 404:
                    raise
                channels = []
            if len(channels) > 1:
                raise BridgeError("当前有多个串口标签，请先 channels 列举，再用 --channel ID join")
            if channels:
                self.channel_id = channels[0]["channelId"]
        if self.session.get("token"):
            # Explicitly replacing an identity must not leave its old writer lock behind.
            try:
                current = self.state()
                owner = current["extra"].get("controller")
                if owner and owner["clientId"] == self.session.get("clientId"):
                    raise BridgeError("本会话仍持有控制权，请先 release 或继续使用现有会话")
                self.post("clients/leave")
            except BridgeError as exc:
                if exc.status != 401:
                    raise
        reply = self.request(API + "clients/join", {"name": name})
        self.session = {"clientId": reply["clientId"], "token": reply["token"],
                        "sessionId": reply["state"]["extra"]["sessionId"], "after": 0, "utf8": ""}
        self.save()
        return self.status(reply["state"])

    def read(self, seconds=0, tail=False):
        changed = self.sync(self.state())
        if tail:
            self.session.update(after=0, utf8="")
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        decoder.setstate((base64.b64decode(self.session.get("utf8", "")), 0))
        deadline = time.monotonic() + seconds
        parts, gap = [], False
        while True:
            result = self.post("output", {"after": self.session.get("after", 0)})
            if result["gap"]:
                decoder.reset()
                gap = True
            data = b"".join(base64.b64decode(frame["data"]) for frame in result["frames"])
            parts.append(decoder.decode(data))
            self.session["after"] = result["lastSeq"]
            if time.monotonic() >= deadline:
                break
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        self.session["utf8"] = base64.b64encode(decoder.getstate()[0]).decode()
        self.save()
        return {"ok": True, "sessionId": self.session.get("sessionId"), "sessionChanged": changed,
                "lastSeq": self.session["after"], "gap": gap, "text": "".join(parts)}

    def send(self, payload):
        if not 1 <= len(payload) <= 16384:
            raise BridgeError("单次发送须为 1 到 16384 字节；请拆分任务，不自动拆分或重发命令")
        reply = self.post("input", {"data": base64.b64encode(payload).decode(),
                                    "writeId": secrets.token_hex(16)}, generation=True)
        return {"ok": True, "bytesSent": reply["bytesSent"], "duplicate": reply["duplicate"]}

    @staticmethod
    def file_body(args):
        body = {"remoteDir": args.to, "interpreter": args.interpreter, "args": args.args,
                "timeout": args.timeout, "overwrite": args.overwrite, "filename": args.name or "",
                "requestId": secrets.token_hex(16)}
        if args.file:
            path = Path(args.file)
            with path.open("rb") as stream:
                content = stream.read(2 * 1024 * 1024 + 1)
            if len(content) > 2 * 1024 * 1024:
                raise BridgeError("单个脚本不能超过 2 MB")
            body.update(source="upload", name=path.name, data=base64.b64encode(content).decode())
        else:
            body.update(source="windows" if args.windows_path else "board", path=args.windows_path or args.board_path)
        return body

    def run_file(self, args):
        body = self.file_body(args)
        reply = self.post("files/run", body, generation=True)
        return {"ok": True, "duplicate": reply["duplicate"], "channelId": self.channel_id,
                "job": reply["state"]["extra"]["transferJob"]}

    def connect(self, args):
        config = {"port": args.port, "baudrate": args.baud}
        for option, key in (("bits", "bytesize"), ("parity", "parity"), ("stops", "stopbits"), ("flow", "flow")):
            if getattr(args, option) is not None:
                config[key] = getattr(args, option)
        for key in ("dtr", "rts"):
            if getattr(args, key) is not None:
                config[key] = getattr(args, key) == "on"
        reply = self.post("start", {"config": config})
        self.sync(reply["state"])
        deadline = time.monotonic() + 5
        state = reply["state"]
        while state["extra"]["phase"] == "opening" and time.monotonic() < deadline:
            time.sleep(0.1)
            state = self.state()
        if state["extra"]["error"]:
            raise BridgeError(state["extra"]["error"])
        return self.status(state)

    def leave(self):
        state = self.state()
        owner = state["extra"].get("controller")
        if owner and owner["clientId"] == self.session.get("clientId"):
            self.post("control/release", generation=True)
        self.post("clients/leave")
        if self.path:
            self.path.unlink()
        return {"ok": True, "left": True, "serialDisconnected": False}


def discover(app_dir=None):
    logs = []
    if app_dir:
        logs.append(Path(app_dir) / "logs/app.log")
    for key in ("LOCALAPPDATA", "APPDATA"):
        if os.environ.get(key):
            logs.append(Path(os.environ[key]) / "ADB-Tool-Studio/logs/app.log")
    candidates = []
    for log in logs:
        try:
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 65536))
                urls = re.findall(rb"http://(?:127\.0\.0\.1|localhost):\d+/", stream.read())
                candidates.extend(url.decode() for url in reversed(urls))
        except OSError:
            pass
    found = []
    for url in list(dict.fromkeys(candidates))[:8]:
        try:
            found.append(Bridge(url, timeout=0.8).status())
        except (BridgeError, ValueError):
            pass
    return {"ok": True, "services": found,
            "message": "请按目标板子选择服务" if found else "未发现可用服务，请从软件复制共享地址"}


def bounded_seconds(value):
    seconds = float(value)
    if not 0 <= seconds <= 60:
        raise argparse.ArgumentTypeError("读取时长须为 0 到 60 秒")
    return seconds


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--url", help="软件复制的本机共享地址")
    result.add_argument("--channel", help="channels 返回的串口标签 ID；多个串口时必须明确选择")
    result.add_argument("--session-file", help="join 返回的本任务会话文件（不要展示内容）")
    result.add_argument("--app-dir", help="discover 读取的应用目录")
    commands = result.add_subparsers(dest="command", required=True)
    for name in ("status", "ports", "release", "disconnect", "leave", "discover", "channels", "close-channel", "file-status"):
        commands.add_parser(name)
    commands.add_parser("join").add_argument("--name", default="AI 串口会话")
    commands.add_parser("acquire").add_argument("--takeover", action="store_true")
    read = commands.add_parser("read")
    read.add_argument("--tail", action="store_true")
    read.add_argument("--seconds", type=bounded_seconds, default=0)
    send = commands.add_parser("send")
    content = send.add_mutually_exclusive_group(required=True)
    content.add_argument("--text", help="普通命令或用户名；密码请用 --secret")
    content.add_argument("--secret", action="store_true")
    content.add_argument("--key", choices=("enter", "ctrl-c"))
    send.add_argument("--newline", choices=("cr", "lf", "crlf", "none"), default="cr")
    connect = commands.add_parser("connect")
    connect.add_argument("--port", required=True)
    connect.add_argument("--baud", type=int, required=True)
    connect.add_argument("--bits", type=int, choices=(5, 6, 7, 8))
    connect.add_argument("--parity", choices=("N", "E", "O", "M", "S"))
    connect.add_argument("--stops", type=float, choices=(1, 1.5, 2))
    connect.add_argument("--flow", choices=("none", "rtscts", "xonxoff", "dsrdtr"))
    connect.add_argument("--dtr", choices=("on", "off"))
    connect.add_argument("--rts", choices=("on", "off"))
    commands.add_parser("new-channel").add_argument("--name", default="AI 串口")
    for name in ("run-file", "save-file-preset"):
        transfer = commands.add_parser(name, help="复制执行文件" if name == "run-file" else "保存脚本文件预设")
        source = transfer.add_mutually_exclusive_group(required=True)
        source.add_argument("--file", help="当前 AI 所在机器的脚本路径，读取后上传")
        source.add_argument("--windows-path", help="运行 ADB Tool Studio 的 Windows 电脑上的脚本路径")
        source.add_argument("--board-path", help="已经在板子上的脚本绝对路径")
        transfer.add_argument("--to", default="/tmp/adb-tools", help="板子目标目录")
        transfer.add_argument("--name", help="保存文件名，默认原文件名")
        transfer.add_argument("--interpreter", default="sh")
        transfer.add_argument("--args", default="", help="传给脚本的参数，带选项时可写 --args='--flag value'")
        transfer.add_argument("--timeout", type=float, default=0, help="运行秒数上限，0 不限时")
        transfer.add_argument("--overwrite", action="store_true")
        if name == "save-file-preset":
            transfer.add_argument("--title", default="", help="预设按钮名称")
            transfer.add_argument("--id", default="", help="编辑已有预设时指定 ID")
    commands.add_parser("file-presets")
    commands.add_parser("run-file-preset").add_argument("--id", required=True)
    commands.add_parser("delete-file-preset").add_argument("--id", required=True)
    commands.add_parser("file-stop").add_argument("--job-id", required=True)
    return result


def run(args):
    if args.command == "discover":
        return discover(args.app_dir)
    client = Bridge(args.url, args.session_file, channel_id=getattr(args, "channel", None))
    if args.command == "status":
        return client.status()
    if args.command == "ports":
        return client.request(API + "ports", {})
    if args.command == "join":
        return client.join(args.name)
    if args.command == "read":
        return client.read(args.seconds, args.tail)
    if args.command == "connect":
        return client.connect(args)
    if args.command == "channels":
        return client.request(API + "channels")
    if args.command == "new-channel":
        return client.request(API + "channels/create", {"name": args.name})
    if args.command == "close-channel":
        reply = client.post("channels/close", generation=True)
        if client.path:
            client.path.unlink(missing_ok=True)
        return reply
    if args.command == "run-file":
        return client.run_file(args)
    if args.command == "file-presets":
        return client.post("file-presets/list")
    if args.command == "save-file-preset":
        body = client.file_body(args)
        if body["source"] == "upload":
            body["originalName"] = body.pop("name")
        body.update(id=args.id, name=args.title)
        return client.post("file-presets/save", body)
    if args.command == "run-file-preset":
        reply = client.post("file-presets/run", {"id": args.id, "requestId": secrets.token_hex(16)}, generation=True)
        return {"ok": True, "duplicate": reply["duplicate"], "job": reply["state"]["extra"]["transferJob"]}
    if args.command == "delete-file-preset":
        return client.post("file-presets/delete", {"id": args.id})
    if args.command == "file-status":
        return client.post("files/status")
    if args.command == "file-stop":
        reply = client.post("files/cancel", {"jobId": args.job_id}, generation=True)
        return {"ok": True, "job": reply["state"]["extra"]["transferJob"]}
    if args.command == "send":
        if args.key:
            payload = b"\r" if args.key == "enter" else b"\x03"
        else:
            text = getpass.getpass("请输入密码（隐藏输入）: ") if args.secret else args.text
            payload = (text + {"cr": "\r", "lf": "\n", "crlf": "\r\n", "none": ""}[args.newline]).encode("utf-8")
        return client.send(payload)
    if args.command == "leave":
        return client.leave()
    action = {"acquire": "control/acquire", "release": "control/release", "disconnect": "stop"}[args.command]
    reply = client.post(action, {"force": args.takeover} if args.command == "acquire" else {}, generation=True)
    return client.status(reply.get("state"))


def main():
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    try:
        result = run(args)
    except (BridgeError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
