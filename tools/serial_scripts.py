# -*- coding: utf-8 -*-
"""Unrestricted shell text, a local library, and acknowledged UART transfers."""
import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict

from toolbase import shell_join
from tools.script_runner import MAX_SCRIPT_BYTES, safe_filename, split_args

CHUNK_BYTES = 256
MAX_WIRE_LINE = 3000
ACK_TIMEOUT = 15


def execution_command(invocation, path, nonce):
    return ("(printf '\\036ATS:%%s:START:0\\037\\n' '%s'; %s; __ats_rc=$?; rm -f %s; "
            "printf '\\036ATS:%%s:DONE:%%s\\037\\n' '%s' \"$__ats_rc\")") % (
                nonce, invocation, path, nonce)


def script_bytes(content):
    if not isinstance(content, str):
        raise ValueError("脚本内容必须是 UTF-8 文本")
    content = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in content:
        raise ValueError("脚本文本不能包含 NUL 字节")
    data = content.encode("utf-8")
    if not data.strip():
        raise ValueError("脚本内容不能为空")
    if len(data) > MAX_SCRIPT_BYTES:
        raise ValueError("单个脚本超过 2 MB，请拆分文件；脚本命令和脚本数量不设白名单")
    return data


class ScriptLibrary:
    def __init__(self, app_dir):
        self.directory = os.path.join(app_dir, "serial_scripts")
        self.manifest = os.path.join(app_dir, "config", "serial_monitor.scripts.json")
        self.lock = threading.RLock()
        self.items = []
        try:
            with open(self.manifest, encoding="utf-8") as stream:
                records = json.load(stream)
            if isinstance(records, list):
                self.items = [item for item in records if isinstance(item, dict) and
                              re.fullmatch(r"[a-f0-9]{32}", str(item.get("id", ""))) and
                              isinstance(item.get("name"), str)]
        except (OSError, ValueError):
            pass

    def _path(self, sid):
        if not isinstance(sid, str) or not re.fullmatch(r"[a-f0-9]{32}", sid):
            raise ValueError("脚本编号不合法")
        return os.path.join(self.directory, sid + ".sh")

    def _persist(self):
        os.makedirs(os.path.dirname(self.manifest), exist_ok=True)
        temporary = self.manifest + ".tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(self.items, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, self.manifest)

    def listing(self):
        with self.lock:
            return [dict(item) for item in self.items]

    def get(self, sid):
        with self.lock:
            record = next((item for item in self.items if item["id"] == sid), None)
            if record is None:
                raise ValueError("脚本不存在，请刷新脚本库")
            with open(self._path(sid), "rb") as stream:
                data = stream.read(MAX_SCRIPT_BYTES + 1)
            if len(data) > MAX_SCRIPT_BYTES:
                raise ValueError("脚本超过 2 MB")
            return {**record, "content": data.decode("utf-8")}

    def save(self, sid, name, content):
        data = script_bytes(content)
        with self.lock:
            if sid and not any(item["id"] == sid for item in self.items):
                raise ValueError("原脚本不存在，请新建后保存")
            sid = sid or secrets.token_hex(16)
            path = self._path(sid)
            os.makedirs(self.directory, exist_ok=True)
            with open(path + ".tmp", "wb") as stream:
                stream.write(data)
            os.replace(path + ".tmp", path)
            record = {"id": sid, "name": safe_filename(name), "size": len(data), "updatedAt": time.time()}
            old = next((i for i, item in enumerate(self.items) if item["id"] == sid), None)
            if old is None:
                self.items.append(record)
            else:
                self.items[old] = record
            self._persist()
            return {**record, "content": data.decode("utf-8")}

    def delete(self, sid):
        with self.lock:
            if not any(item["id"] == sid for item in self.items):
                raise ValueError("脚本不存在")
            path = self._path(sid)
            remaining = [item for item in self.items if item["id"] != sid]
            previous, self.items = self.items, remaining
            try:
                self._persist()
            except OSError:
                self.items = previous
                raise
            try:
                os.remove(path)
            except FileNotFoundError:
                pass


class ScriptCancelled(Exception):
    pass


class ScriptTimedOut(Exception):
    pass


class SerialScripts:
    def __init__(self, tool):
        self.tool = tool
        self.library = ScriptLibrary(tool.app_dir)
        self.changed = threading.Condition(tool.lock)
        self.thread = None
        self.cancel_event = threading.Event()
        self.job = {"id": "", "active": False, "phase": "idle"}
        self._wire = b""
        self._requests = OrderedDict()
        self._last_publish = 0
        self._interrupted = False

    def snapshot(self):
        with self.tool.lock:
            return dict(self.job)

    def feed(self, data, session_id):
        if self.job["active"] and session_id == self.job["sessionId"]:
            self._wire = (self._wire + data)[-8192:]
            self.changed.notify_all()

    def input_allowed(self):
        return not self.job["active"] or self.job["phase"] == "running"

    def abort_connection(self):
        with self.changed:
            self.cancel_event.set()
            self.changed.notify_all()

    def manual_interrupt(self):
        if self.job["active"]:
            self._interrupted = True
            self.cancel_event.set()
            self.changed.notify_all()

    def cleanup(self):
        self.abort_connection()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)

    def _publish(self, force=False):
        if force or time.monotonic() - self._last_publish >= 0.2:
            self._last_publish = time.monotonic()
            self.tool.publish_state()

    def _check_owner(self, data):
        client = self.tool._client(data)
        if not client or self.tool._controller != client["id"]:
            raise ValueError("请先取得控制权，再执行或停止串口脚本")
        if data.get("sessionId") != self.tool._session_id:
            raise ValueError("串口会话已变化，请重新观察终端后操作")
        if self.tool._port is None or self.tool._phase != "connected" or self.tool.status != "running":
            raise ValueError("请先连接串口并登录到板子的 Shell")
        return client

    @staticmethod
    def _options(data):
        interpreter = data.get("interpreter", "sh")
        arguments = data.get("args", "")
        directory = data.get("remoteDir", "/tmp")
        if any(not isinstance(value, str) or "\x00" in value or "\r" in value or "\n" in value
               for value in (interpreter, arguments, directory)):
            raise ValueError("解释器、参数和目录必须是单行文本")
        argv = split_args(interpreter)
        if not argv or not argv[0]:
            raise ValueError("请填写板子上可用的 Shell 解释器，例如 sh 或 /bin/bash")
        args = split_args(arguments)
        if not directory.startswith("/") or len(directory.encode("utf-8")) > 300:
            raise ValueError("板子临时目录必须是绝对路径，且不超过 300 字节")
        timeout = data.get("timeout", 0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("运行超时必须是非负秒数，0 表示不限时")
        return argv, args, directory.rstrip("/") or "/", float(timeout)

    def start(self, data):
        with self.tool.lock:
            client = self._check_owner(data)
            script = self.library.get(data["scriptId"]) if data.get("scriptId") else None
            content = data.get("content", script["content"] if script else None)
            payload = script_bytes(content)
            argv, args, directory, timeout = self._options(data)
            request_id = data.get("requestId")
            if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
                raise ValueError("缺少脚本请求编号 requestId")
            key = (self.tool._session_id, client["id"], request_id)
            digest = hashlib.sha256(payload + json.dumps([argv, args, directory, timeout]).encode()).digest()
            previous = self._requests.get(key)
            if previous:
                if previous[0] != digest:
                    raise ValueError("相同脚本请求编号对应了不同内容，已拒绝重复执行")
                if previous[1] != self.job["id"]:
                    raise ValueError("此请求已执行过，未再次执行，请刷新任务状态")
                return {"ok": True, "duplicate": True, "state": self.tool.snapshot()}
            if self.job["active"]:
                raise ValueError("已有串口脚本正在执行，请等待完成或先停止")
            nonce = secrets.token_hex(16)
            path = directory.rstrip("/") + "/ats-serial-" + nonce + ".sh"
            invocation = shell_join(argv + [path] + args)
            execution = execution_command(invocation, shell_join([path]), nonce)
            if len(execution.encode("utf-8")) + 1 > MAX_WIRE_LINE:
                raise ValueError("解释器或参数超过串口单行可承载长度，请把长参数写进脚本")
            self.job = {"id": nonce, "active": True, "phase": "preparing", "sessionId": self.tool._session_id,
                        "scriptId": data.get("scriptId", ""),
                        "name": safe_filename(data.get("name") or (script["name"] if script else "临时脚本.sh")),
                        "startedBy": client["name"], "startedAt": time.time(), "finishedAt": None,
                        "totalBytes": len(payload), "uploadedBytes": 0, "exitCode": None,
                        "remotePath": path, "timeout": timeout, "error": ""}
            self.cancel_event.clear()
            self._interrupted = False
            self._wire = b""
            self._requests[key] = (digest, nonce)
            while len(self._requests) > 128:
                self._requests.popitem(last=False)
            self.thread = threading.Thread(target=self._run, args=(payload, execution, client["id"]),
                                           name="serial-script", daemon=True)
            self.thread.start()
            self._publish(True)
            return {"ok": True, "duplicate": False, "state": self.tool.snapshot()}

    def _check_live(self):
        if self.cancel_event.is_set():
            raise ScriptCancelled()
        if (self.tool.stop_event.is_set() or self.tool._phase != "connected" or self.tool._port is None
                or self.tool._session_id != self.job["sessionId"]):
            raise RuntimeError("串口已断开或会话变化，板子上的执行结果未确认")

    def _write(self, command, client_id):
        payload = command.encode("utf-8") + b"\r"
        if len(payload) > MAX_WIRE_LINE:
            raise ValueError("传输指令超过串口单行长度，已停止发送")
        with self.tool.lock:
            self._check_live()
            self._wire = b""
            self.tool.write_bytes(payload, client_id, "串口脚本")

    def _wait(self, label, deadline):
        pattern = re.compile(b"\x1eATS:" + self.job["id"].encode() + b":" + label.encode() + b":([^\x1f]*)\x1f")
        with self.changed:
            while True:
                self._check_live()
                match = pattern.search(self._wire)
                if match:
                    return match[1].decode("ascii").strip()
                if deadline is not None and time.monotonic() >= deadline:
                    raise ScriptTimedOut()
                self.changed.wait(0.1)

    def _ack_deadline(self, command):
        baud = max(1, self.tool._session_config.get("baudrate", 115200))
        return time.monotonic() + ACK_TIMEOUT + len(command.encode("utf-8")) * 12 / baud

    def _ack_command(self, command, label, client_id):
        # The command contains literal backslash escapes, never the actual RS/US marker.
        framed = "(%s; __ats_rc=$?; printf '\\036ATS:%%s:%s:%%s\\037\\n' '%s' \"$__ats_rc\")" % (
            command, label, self.job["id"])
        self._write(framed, client_id)
        if self._wait(label, self._ack_deadline(framed)) != "0":
            raise RuntimeError("板子执行传输指令失败，请查看终端；未运行不完整脚本")

    def _interrupt(self, client_id):
        with self.tool.lock:
            if self._interrupted:
                return True
            if (self.tool._port is not None and self.tool._phase == "connected" and self.tool.status == "running"
                    and not self.tool.stop_event.is_set() and self.tool._session_id == self.job["sessionId"]):
                try:
                    self.tool.write_bytes(b"\x03", client_id, "停止串口脚本")
                    return True
                except OSError:
                    pass
        return False

    def _run(self, payload, execution, client_id):
        phase, error, exit_code = "failed", "", None
        try:
            path = shell_join([self.job["remotePath"]])
            self.tool.log("info", "开始串口脚本：%s；请保持已登录 Shell" % self.job["name"])
            self._ack_command("umask 077; : > " + path, "READY", client_id)
            with self.tool.lock:
                self.job["phase"] = "uploading"
                self._publish(True)
            for offset in range(0, len(payload), CHUNK_BYTES):
                chunk = payload[offset:offset + CHUNK_BYTES]
                encoded = "".join("\\0%03o" % byte for byte in chunk)
                self._ack_command("printf '%%b' '%s' >> %s" % (encoded, path), "C%d" % offset, client_id)
                with self.tool.lock:
                    self.job["uploadedBytes"] = offset + len(chunk)
                    self._publish()
            command = "(__ats_n=$(wc -c < %s) || __ats_n=error; printf '\\036ATS:%%s:SIZE:%%s\\037\\n' '%s' \"$__ats_n\")" % (
                path, self.job["id"])
            self._write(command, client_id)
            if self._wait("SIZE", self._ack_deadline(command)) != str(len(payload)):
                raise RuntimeError("板子脚本长度校验失败（需要 wc），已拒绝执行，请查看终端")
            with self.tool.lock:
                self.job["phase"] = "starting"
                self._write(execution, client_id)
                self._publish(True)
            if self._wait("START", self._ack_deadline(execution)) != "0":
                raise RuntimeError("板子未确认脚本启动，请查看共享终端")
            with self.tool.lock:
                self.job["phase"] = "running"
                self._publish(True)
                timeout = self.job["timeout"]
            result = self._wait("DONE", time.monotonic() + timeout if timeout else None)
            if not re.fullmatch(r"[0-9]{1,3}", result):
                raise RuntimeError("脚本退出码不合法，执行结果未确认")
            exit_code = int(result)
            phase = "completed" if exit_code == 0 else "failed"
            error = "" if exit_code == 0 else "脚本退出码 %d，请查看共享终端输出" % exit_code
        except ScriptCancelled:
            sent = self._interrupt(client_id)
            phase = "cancelled"
            error = ("已发送 Ctrl+C；请在终端确认板子程序是否结束" if sent else
                     "已停止后台任务；串口已断开，板子程序状态未确认")
        except ScriptTimedOut:
            sent = self._interrupt(client_id)
            phase = "timeout"
            error = ("等待板子确认或脚本运行超时，已发送 Ctrl+C；请查看终端确认状态" if sent else
                     "任务超时且串口不可用，板子执行结果未确认")
        except Exception as exc:
            error = str(exc)
        finally:
            with self.tool.lock:
                self.job.update(active=False, phase=phase, finishedAt=time.time(), exitCode=exit_code, error=error)
                self._wire = b""
                self.tool.log("ok" if phase == "completed" else "warn", "串口脚本%s：%s" % (
                    "完成" if phase == "completed" else "结束", error or "退出码 0"))
                self._publish(True)

    def api(self, action, data):
        try:
            if action == "scripts/list":
                return {"ok": True, "scripts": self.library.listing()}, 200
            if action == "scripts/get":
                return {"ok": True, "script": self.library.get(data.get("id"))}, 200
            if action == "scripts/save":
                item = self.library.save(data.get("id", ""), data.get("name"), data.get("content"))
                return {"ok": True, "script": item, "scripts": self.library.listing()}, 200
            if action == "scripts/delete":
                with self.tool.lock:
                    if self.job["active"] and self.job.get("scriptId") == data.get("id"):
                        raise ValueError("正在执行这个脚本，结束后再删除")
                    self.library.delete(data.get("id"))
                return {"ok": True, "scripts": self.library.listing()}, 200
            if action == "scripts/run":
                return self.start(data), 200
            if action == "scripts/cancel":
                with self.changed:
                    self._check_owner(data)
                    if not self.job["active"] or data.get("jobId") != self.job["id"]:
                        raise ValueError("脚本任务已变化或已经结束，未发送中断")
                    self.cancel_event.set()
                    self.changed.notify_all()
                return {"ok": True, "state": self.tool.snapshot()}, 200
            return None
        except (ValueError, UnicodeError) as exc:
            return {"ok": False, "error": str(exc)}, 409 if action in ("scripts/run", "scripts/cancel") else 400
        except OSError as exc:
            return {"ok": False, "error": "本地脚本库不可读写: %s" % exc}, 500
