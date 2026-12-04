"""Copy a host/uploaded/board script into a board directory, then execute it over UART."""
import base64
import hashlib
import json
import math
import ntpath
import os
import re
import secrets
import threading
import time
from collections import OrderedDict

from toolbase import shell_join
from tools.script_runner import MAX_SCRIPT_BYTES, split_args
from tools.serial_scripts import script_bytes

CHUNK_BYTES = 256
MAX_WIRE_LINE = 3000
ACK_TIMEOUT = 15
ACTIVE_INPUT_PHASES = ("preparing", "uploading", "verifying", "copying", "starting")
HASH_FUNCTION = ("__ats_hash() { if command -v sha256sum >/dev/null 2>&1; then printf 'sha256 '; sha256sum; "
                 "elif command -v cksum >/dev/null 2>&1; then printf 'cksum '; cksum; "
                 "elif command -v b2sum >/dev/null 2>&1; then printf 'b2sum '; b2sum; else return 127; fi; }; ")


def posix_checksum(payload):
    """POSIX cksum (including the byte length), also available in BusyBox."""
    table = []
    for value in range(256):
        crc = value << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
        table.append(crc)
    crc = 0
    for byte in payload:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ table[(crc >> 24) ^ byte]
    length = len(payload)
    while length:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ table[(crc >> 24) ^ (length & 255)]
        length >>= 8
    return "%d %d" % ((~crc) & 0xFFFFFFFF, len(payload))


class TransferCancelled(Exception):
    pass


class TransferTimedOut(Exception):
    pass


class SerialTransfer:
    def __init__(self, tool):
        self.tool = tool
        self.changed = threading.Condition(tool.lock)
        self.thread = None
        self.cancel_event = threading.Event()
        self.job = {"id": "", "active": False, "phase": "idle"}
        self.settings = {"remoteDir": "/tmp/adb-tools", "interpreter": "sh", "overwrite": False}
        self.settings_path = os.path.splitext(tool.config_path())[0] + ".transfer.json"
        try:
            with open(self.settings_path, encoding="utf-8") as stream:
                saved = json.load(stream)
            self._options(saved)
            self.settings.update({key: saved[key] for key in self.settings if key in saved})
        except (OSError, ValueError, TypeError):
            pass
        self._wire = b""
        self._acks = {}
        self._requests = OrderedDict()
        self._last_publish = 0
        self._revision = 0
        self._interrupted = False

    def snapshot(self):
        with self.tool.lock:
            return dict(self.job)

    def feed(self, data, session_id):
        if self.job["active"] and session_id == self.job["sessionId"]:
            self._wire = (self._wire + data)[-16384:]
            pattern = b"\x1eATS:" + self.job["id"].encode() + b":([A-Za-z0-9]+):([^\x1f]*)\x1f"
            for match in re.finditer(pattern, self._wire):
                self._acks[match[1].decode("ascii")] = match[2].decode("ascii", "replace").strip()
            self.changed.notify_all()

    def input_allowed(self):
        return not self.job["active"] or self.job["phase"] not in ACTIVE_INPUT_PHASES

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
        self._revision += 1
        self.job["revision"] = self._revision
        if force or time.monotonic() - self._last_publish >= 0.2:
            self._last_publish = time.monotonic()
            self.tool.publish_state()

    def _check_owner(self, data):
        client = self.tool._client(data)
        if not client or self.tool._controller != client["id"]:
            raise ValueError("请先取得当前串口的控制权")
        if data.get("sessionId") != self.tool._session_id:
            raise ValueError("串口会话已变化，请重新观察终端后操作")
        if self.tool._port is None or self.tool._phase != "connected" or self.tool.status != "running":
            raise ValueError("请先连接串口，并登录到板子的空闲 Shell")
        return client

    @staticmethod
    def _line(value, label, limit=600):
        if (not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value)
                or len(value.encode("utf-8")) > limit):
            raise ValueError(label + "必须是单行文本，且长度不能超过 %d 字节" % limit)
        return value

    @classmethod
    def _options(cls, data):
        if not isinstance(data, dict):
            raise ValueError("传送参数格式错误")
        argv = split_args(cls._line(data.get("interpreter", "sh"), "解释器"))
        args = split_args(cls._line(data.get("args", ""), "脚本参数", 1600))
        if not argv or not argv[0] or argv[0].startswith("-"):
            raise ValueError("请填写板子上的解释器，例如 sh、bash 或 python3")
        directory = cls._line(data.get("remoteDir", "/tmp/adb-tools"), "板子目标目录", 300)
        if not directory.startswith("/"):
            raise ValueError("板子目标目录必须是绝对路径")
        timeout = data.get("timeout", 0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("运行超时必须是非负秒数，0 表示不限时")
        if not isinstance(data.get("overwrite", False), bool):
            raise ValueError("覆盖同名文件必须是布尔值")
        return argv, args, directory.rstrip("/") or "/", float(timeout)

    def _source(self, data):
        source, path = data.get("source"), ""
        if source in ("windows", "board"):
            path = self._line(data.get("path"), "脚本路径", 1000).strip()
            if len(path) >= 2 and path[0] == path[-1] and path[0] in "\"'":
                path = path[1:-1]
            if source == "windows":
                if not os.path.isabs(path):
                    raise ValueError("Windows 脚本请填写绝对路径")
                with open(path, "rb") as stream:
                    raw = stream.read(MAX_SCRIPT_BYTES + 1)
            else:
                if not path.startswith("/") or path.endswith("/"):
                    raise ValueError("板子脚本请填写文件的绝对路径")
                return source, path, None, path.rsplit("/", 1)[-1]
            name = ntpath.basename(path)
        elif source == "upload":
            encoded = data.get("data")
            if not isinstance(encoded, str) or len(encoded) > (MAX_SCRIPT_BYTES + 2) // 3 * 4:
                raise ValueError("上传的脚本超过 2 MB 或内容格式不正确")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except ValueError:
                raise ValueError("上传的脚本编码不正确") from None
            name = data.get("name", "script.sh")
        else:
            raise ValueError("请选择 Windows 路径、板子路径或上传文件")
        if len(raw) > MAX_SCRIPT_BYTES:
            raise ValueError("单个脚本不能超过 2 MB")
        try:
            payload = script_bytes(raw.decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise ValueError("请选择 UTF-8 文本脚本；Windows 换行会自动转换为 LF") from None
        return source, path, payload, name

    def start(self, data):
        with self.tool.lock:
            client = self._check_owner(data)
            request_id = data.get("requestId")
            if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
                raise ValueError("缺少传送请求编号 requestId")
            # Deduplicate the original request before rereading a potentially changed host file.
            digest = hashlib.sha256(json.dumps({key: value for key, value in data.items()
                                               if key not in ("token", "clientId", "channelId")},
                                              sort_keys=True).encode("utf-8")).digest()
            key = (self.tool._session_id, client["id"], request_id)
            previous = self._requests.get(key)
            if previous:
                if previous[0] != digest:
                    raise ValueError("相同请求编号对应了不同内容，未重复执行")
                if previous[1] != self.job["id"]:
                    raise ValueError("此请求已经执行过，请查看任务状态")
                return {"ok": True, "duplicate": True, "state": self.tool.snapshot()}
            if self.job["active"] or (self.thread and self.thread.is_alive()):
                raise ValueError("当前串口已有传送或执行任务，请等待完成或先停止")
            argv, args, directory, timeout = self._options(data)
            source, source_path, payload, original_name = self._source(data)
            name = self._line(data.get("filename") or original_name, "保存文件名", 180)
            if not name or name in (".", "..") or "/" in name or "\\" in name:
                raise ValueError("保存文件名不能包含目录，请单独填写板子目标目录")
            path = directory.rstrip("/") + "/" + name
            nonce = secrets.token_hex(16)
            staging = directory.rstrip("/") + "/.ats-" + nonce + ".part"
            invocation = shell_join(argv + [path] + args)
            execution = ("(printf '\\036ATS:%%s:START:0\\037\\n' '%s'; %s; __ats_rc=$?; "
                         "printf '\\036ATS:%%s:DONE:%%s\\037\\n' '%s' \"$__ats_rc\")") % (
                             nonce, invocation, nonce)
            if len(execution.encode("utf-8")) + 1 > MAX_WIRE_LINE:
                raise ValueError("解释器或参数超过串口单行长度，请缩短参数")
            self.job = {"id": nonce, "active": True, "phase": "preparing", "sessionId": self.tool._session_id,
                        "source": source, "name": name, "filePresetId": data.get("filePresetId", ""),
                        "startedBy": client["name"], "startedAt": time.time(),
                        "finishedAt": None, "totalBytes": len(payload) if payload is not None else None,
                        "uploadedBytes": 0, "exitCode": None, "remotePath": path, "timeout": timeout,
                        "copied": False, "error": ""}
            self.cancel_event.clear()
            self._interrupted, self._wire = False, b""
            self._acks = {}
            self._requests[key] = (digest, nonce)
            while len(self._requests) > 128:
                self._requests.popitem(last=False)
            self.settings = {"remoteDir": directory, "interpreter": data.get("interpreter", "sh"),
                             "overwrite": data.get("overwrite", False)}
            try:
                os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
                with open(self.settings_path + ".tmp", "w", encoding="utf-8") as stream:
                    json.dump(self.settings, stream, ensure_ascii=False)
                os.replace(self.settings_path + ".tmp", self.settings_path)
            except OSError:
                self.tool.log("warn", "传送目录设置保存失败，本次仍继续")
            self.thread = threading.Thread(target=self._run,
                                           args=(payload, source_path, directory, staging, execution,
                                                 data.get("overwrite", False), client["id"]),
                                           name="serial-transfer", daemon=True)
            self.thread.start()
            self._publish(True)
            return {"ok": True, "duplicate": False, "state": self.tool.snapshot()}

    def _check_live(self):
        if self.cancel_event.is_set():
            raise TransferCancelled()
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
            self._acks = {}
            self.tool.write_bytes(payload, client_id, "传送并执行")

    def _wait(self, label, deadline):
        with self.changed:
            while True:
                self._check_live()
                if label in self._acks:
                    return self._acks[label]
                if deadline is not None and time.monotonic() >= deadline:
                    raise TransferTimedOut()
                self.changed.wait(0.1)

    def _ack_deadline(self, command):
        baud = max(1, self.tool._session_config.get("baudrate", 115200))
        return time.monotonic() + ACK_TIMEOUT + len(command.encode("utf-8")) * 12 / baud

    def _ack_command(self, command, label, client_id):
        framed = "(%s; __ats_rc=$?; printf '\\036ATS:%%s:%s:%%s\\037\\n' '%s' \"$__ats_rc\")" % (
            command, label, self.job["id"])
        self._write(framed, client_id)
        result = self._wait(label, self._ack_deadline(framed))
        if result != "0":
            stage = {"READY": "准备目标目录或临时文件失败，请检查目录权限和同名文件",
                     "COPY": "板内复制或校验失败，请检查源文件和校验命令",
                     "COMMIT": "保存目标文件失败，请检查同名文件、目录权限和磁盘空间"}.get(
                         label, "分块写入临时文件失败")
            raise RuntimeError("%s（退出码 %s）；请查看终端，未执行脚本" % (stage, result[:80]))

    def _interrupt(self, client_id):
        with self.tool.lock:
            if self._interrupted:
                return True
            if (self.tool._port is not None and self.tool._phase == "connected" and self.tool.status == "running"
                    and not self.tool.stop_event.is_set() and self.tool._session_id == self.job["sessionId"]):
                try:
                    self.tool.write_bytes(b"\x03", client_id, "停止传送或执行")
                    return True
                except OSError:
                    pass
        return False

    def _phase(self, phase):
        with self.tool.lock:
            self.job["phase"] = phase
            self._publish(True)

    def _run(self, payload, source, directory, staging, execution, overwrite, client_id):
        phase, error, exit_code = "failed", "", None
        try:
            path, temporary, target_dir = (shell_join([p]) for p in (self.job["remotePath"], staging, directory))
            self.tool.log("info", "传送并执行：%s；需要空闲的板子 Shell" % self.job["name"])
            guard = "test ! -d %s" % path
            if not overwrite:
                guard += " && test ! -e %s && test ! -L %s" % (path, path)
            ready = "umask 077; mkdir -p %s && %s && : > %s" % (target_dir, guard, temporary)
            self._ack_command(ready, "READY", client_id)
            if payload is None:
                self._phase("copying")
                original = shell_join([source])
                command = HASH_FUNCTION + "__ats_src=%s; __ats_tmp=%s; " % (original, temporary)
                command += ('test -f "$__ats_src" && cp "$__ats_src" "$__ats_tmp" && '
                            '__ats_a=$(__ats_hash < "$__ats_src") && __ats_b=$(__ats_hash < "$__ats_tmp") && '
                            'test "$__ats_a" = "$__ats_b"')
                self._ack_command(command, "COPY", client_id)
            else:
                self._phase("uploading")
                for offset in range(0, len(payload), CHUNK_BYTES):
                    chunk = payload[offset:offset + CHUNK_BYTES]
                    encoded = "".join("\\0%03o" % byte for byte in chunk)
                    self._ack_command("printf '%%b' '%s' >> %s" % (encoded, temporary), "C%d" % offset, client_id)
                    with self.tool.lock:
                        self.job["uploadedBytes"] = offset + len(chunk)
                        self._publish()
                self._phase("verifying")
                command = "(" + HASH_FUNCTION + ("__ats_n=$(__ats_hash < %s) || __ats_n=error; "
                           "printf '\\036ATS:%%s:SUM:%%s\\037\\n' '%s' \"$__ats_n\")") % (temporary, self.job["id"])
                self._write(command, client_id)
                result = self._wait("SUM", self._ack_deadline(command)).split()
                valid = ((len(result) == 3 and result[0] == "cksum" and " ".join(result[1:]) == posix_checksum(payload)) or
                         (len(result) in (2, 3) and result[0] == "sha256" and result[1] == hashlib.sha256(payload).hexdigest()) or
                         (len(result) in (2, 3) and result[0] == "b2sum" and result[1] == hashlib.blake2b(payload).hexdigest()))
                if not valid:
                    raise RuntimeError("板子脚本完整性校验失败（需 sha256sum、cksum 或 b2sum），未替换目标文件，也未执行")
            if overwrite:
                commit = "mv -f %s %s && test -f %s && test ! -L %s && test ! -e %s" % (
                    temporary, path, path, path, temporary)
            else:
                # POSIX noclobber avoids relying on mv -n, absent on some board images.
                # Keep the verified temporary file until the final copy also passes its checksum.
                commit = HASH_FUNCTION + "__ats_src=%s; __ats_dst=%s; " % (temporary, path)
                commit += ('(umask 077; set -C; cat "$__ats_src" > "$__ats_dst") && '
                           '__ats_a=$(__ats_hash < "$__ats_src") && __ats_b=$(__ats_hash < "$__ats_dst") && '
                           'test "$__ats_a" = "$__ats_b" && rm -f "$__ats_src"')
            self._ack_command(guard + " && (" + commit + ")", "COMMIT", client_id)
            with self.tool.lock:
                self.job.update(copied=True, phase="starting")
                self._write(execution, client_id)
                self._publish(True)
            if self._wait("START", self._ack_deadline(execution)) != "0":
                raise RuntimeError("板子未确认启动，请查看共享终端")
            self._phase("running")
            timeout = self.job["timeout"]
            result = self._wait("DONE", time.monotonic() + timeout if timeout else None)
            if not re.fullmatch(r"[0-9]{1,3}", result) or int(result) > 255:
                raise RuntimeError("脚本退出码不合法，执行结果未确认")
            exit_code = int(result)
            phase = "completed" if exit_code == 0 else "failed"
            error = "" if exit_code == 0 else "脚本退出码 %d，请查看终端；副本已保留" % exit_code
        except TransferCancelled:
            sent = self._interrupt(client_id)
            phase = "cancelled"
            error = "已发送 Ctrl+C，请在终端确认程序是否结束" if sent else "后台任务已停止；板子程序状态未确认"
        except TransferTimedOut:
            sent = self._interrupt(client_id)
            phase = "timeout"
            error = "等待板子确认或运行超时，已发送 Ctrl+C；请查看终端" if sent else "任务超时；板子执行结果未确认"
        except Exception as exc:
            error = str(exc)
        finally:
            with self.tool.lock:
                self.job.update(active=False, phase=phase, finishedAt=time.time(), exitCode=exit_code, error=error)
                self._wire = b""
                self.tool.log("ok" if phase == "completed" else "warn", "传送并执行%s：%s" % (
                    "完成" if phase == "completed" else "结束", error or "退出码 0，副本已保留"))
                self._publish(True)

    def api(self, action, data):
        try:
            if action == "files/run":
                return self.start(data), 200
            if action == "files/status":
                return {"ok": True, "job": self.snapshot(), "settings": dict(self.settings)}, 200
            if action == "files/cancel":
                with self.changed:
                    self._check_owner(data)
                    if not self.job["active"] or data.get("jobId") != self.job["id"]:
                        raise ValueError("任务已经变化或结束，未发送中断")
                    self.cancel_event.set()
                    self.changed.notify_all()
                return {"ok": True, "state": self.tool.snapshot()}, 200
            return None
        except (ValueError, UnicodeError) as exc:
            return {"ok": False, "error": str(exc)}, 409
        except OSError as exc:
            return {"ok": False, "error": "Windows 脚本文件不可读取: %s" % exc}, 400
