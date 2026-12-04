# -*- coding: utf-8 -*-
"""A single serial connection, shared receive stream, and explicit writer ownership."""

import base64
import codecs
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from logging.handlers import RotatingFileHandler

import apppaths
from toolbase import Tool, STATUS_RUNNING
from tools.serial_presets import SerialPresets
from tools.serial_macros import SerialMacros
from tools.serial_transfer import SerialTransfer
from tools.serial_file_presets import SerialFilePresets


MAX_BUFFER = 256 * 1024
MAX_FRAMES = 2048
MAX_INPUT = 16 * 1024
CLIENT_TTL = 120
CONFIG_KEYS = ("port", "baudrate", "bytesize", "parity", "stopbits", "flow", "dtr", "rts", "saveLog")


def serial_factory(config):
    try:
        import serial
    except ImportError:
        raise RuntimeError("缺少 pySerial，请重新运行 dev.bat / build.bat 安装依赖")
    port = serial.Serial(port=None, baudrate=config["baudrate"], bytesize=config["bytesize"],
                         parity=config["parity"], stopbits=config["stopbits"], timeout=0.1,
                         write_timeout=2, xonxoff=config["flow"] == "xonxoff",
                         rtscts=config["flow"] == "rtscts", dsrdtr=config["flow"] == "dsrdtr")
    try:
        port.port = config["port"]
        port.dtr = config["dtr"]
        port.rts = config["rts"]
        port.open()
        return port
    except Exception:
        port.close()
        raise


def discover_ports():
    try:
        from serial.tools import list_ports
        ports = [{"port": p.device, "description": p.description or p.device,
                  "hwid": p.hwid or ""} for p in list_ports.comports()]
        return {"ports": ports, "available": True, "message": ""}
    except ImportError:
        ports = []
        if os.name == "nt":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                    r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                    i = 0
                    while True:
                        try:
                            name, value, _ = winreg.EnumValue(key, i)
                        except OSError:
                            break
                        ports.append({"port": value, "description": name, "hwid": ""})
                        i += 1
            except OSError:
                pass
        return {"ports": ports, "available": False,
                "message": "缺少 pySerial，请运行 dev.bat / build.bat 安装依赖"}


class SerialMonitorTool(Tool):
    id = "serial_monitor"
    name = "串口监控"
    page = "serial-monitor"
    icon = "⌁"
    desc = "快捷宏一键输入常用命令，多窗口共享串口终端与控制权"
    history_limit = 160

    def __init__(self, app_dir, port_factory=None, port_lister=None, log_dir=None):
        self._port_factory = port_factory or serial_factory
        self._port_lister = port_lister or discover_ports
        self._log_dir = log_dir or os.path.join(apppaths.logs_dir(), "serial")
        self._port = None
        self._session_id = ""
        self._phase = "disconnected"
        self._last_error = ""
        self._clients = {}
        self._controller = None
        self._frames = deque()
        self._frame_bytes = 0
        self._rx_seq = 0
        self._trimmed = False
        self._writes = OrderedDict()
        self._session_config = None
        self._log_path = ""
        self.macros = None
        self.presets = None
        self.transfer = None
        self.file_presets = None
        super().__init__(app_dir)
        self.macros = SerialMacros(app_dir, MAX_INPUT)
        self.presets = SerialPresets(app_dir)
        self.transfer = SerialTransfer(self)
        self.file_presets = SerialFilePresets(app_dir)


    def default_config(self):
        return {"port": "", "baudrate": 115200, "bytesize": 8, "parity": "N",
                "stopbits": 1, "flow": "none", "dtr": False, "rts": False, "saveLog": True}

    def default_stats(self):
        return {"rxBytes": 0, "txBytes": 0, "txCount": 0, "failures": 0, "consecutiveFailures": 0}

    def sanitize_config(self, raw, base=None):
        result = dict(base) if isinstance(base, dict) else self.default_config()
        if isinstance(raw, dict):
            for key in CONFIG_KEYS:
                if key in raw:
                    result[key] = raw[key]
        result = {key: result[key] for key in CONFIG_KEYS}
        try:
            self.validate_config(result, require_port=False)
        except (ValueError, TypeError):
            return self.default_config()
        return result

    @staticmethod
    def validate_config(config, require_port=True):
        port = config.get("port")
        if not isinstance(port, str) or len(port) > 200 or any(c in port for c in "\r\n\x00"):
            raise ValueError("串口路径不合法")
        if require_port and not port.strip():
            raise ValueError("请选择或填写串口")
        baud = config.get("baudrate")
        if isinstance(baud, bool) or not isinstance(baud, int) or not 50 <= baud <= 4000000:
            raise ValueError("波特率必须是 50 到 4000000 之间的整数")
        if type(config.get("bytesize")) is not int or config.get("bytesize") not in (5, 6, 7, 8):
            raise ValueError("数据位不合法")
        if config.get("parity") not in ("N", "E", "O", "M", "S"):
            raise ValueError("校验方式不合法")
        if isinstance(config.get("stopbits"), bool) or config.get("stopbits") not in (1, 1.5, 2):
            raise ValueError("停止位不合法")
        if config.get("flow") not in ("none", "rtscts", "xonxoff", "dsrdtr"):
            raise ValueError("流控方式不合法")
        for key in ("dtr", "rts", "saveLog"):
            if not isinstance(config.get(key), bool):
                raise ValueError("%s 必须是布尔值" % key)

    def _prune_clients(self):
        now = time.time()
        for cid, client in list(self._clients.items()):
            if cid != self._controller and now - client["seen"] > CLIENT_TTL:
                self._clients.pop(cid, None)

    def _client(self, data):
        cid, token = data.get("clientId"), data.get("token")
        if not isinstance(cid, str) or not isinstance(token, str):
            return None
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", token):
            return None
        client = self._clients.get(cid)
        if not client or not hmac.compare_digest(client["token"], token):
            return None
        client["seen"] = time.time()
        return client

    def _public_client(self, cid):
        client = self._clients.get(cid)
        if not client:
            return None
        return {"clientId": cid, "name": client["name"],
                "stale": time.time() - client["seen"] > 30}

    def extra(self):
        with self.lock:
            self._prune_clients()
            return {"sessionId": self._session_id, "phase": self._phase,
                    "connected": self._port is not None and self._phase == "connected",
                    "error": self._last_error, "controller": self._public_client(self._controller),
                    "viewers": sum(time.time() - c["seen"] <= CLIENT_TTL for c in self._clients.values()),
                    "firstSeq": self._frames[0]["seq"] if self._frames else self._rx_seq + 1,
                    "lastSeq": self._rx_seq, "trimmed": self._trimmed,
                    "bufferBytes": self._frame_bytes, "bufferLimit": MAX_BUFFER,
                    "logPath": self._log_path, "connection": self._session_config,
                    "macroRevision": self.macros.revision if self.macros else 0,
                    "transferJob": self.transfer.snapshot() if self.transfer else {},
                    "transferSettings": dict(self.transfer.settings) if self.transfer else {},
                    "filePresetRevision": self.file_presets.revision if self.file_presets else 0}

    def snapshot(self, include_history=False):
        with self.lock:
            snap = super().snapshot(include_history)
            if include_history:
                snap["serialHistory"] = list(self._frames)
            return snap

    def brief(self):
        with self.lock:
            if not self._session_config:
                return "尚未连接串口"
            cfg = self._session_config
            return "%s · %d · %s" % (cfg["port"], cfg["baudrate"],
                                        "已连接" if self._port else "已断开")

    def authorize_api(self, action, data):
        """Also guard generic start/stop/config routes, not just custom actions."""
        if action in ("clients/join", "ports"):
            return None
        with self.lock:
            client = self._client(data)
            if not client:
                return {"ok": False, "needsJoin": True, "error": "会话凭证无效，请刷新页面重新加入"}, 401
            if action == "config":
                return {"ok": False, "error": "请在断开后修改参数，并通过连接按钮应用"}, 409
            if action == "stop" and self._controller != client["id"]:
                return {"ok": False, "error": "请先取得控制权再断开串口"}, 409
        return None

    def request_stop(self, data):
        # Recheck ownership and generation under the same lock as input/takeover.
        with self.lock:
            client = self._client(data)
            if not client or self._controller != client["id"]:
                return False, "请先取得控制权再断开串口"
            if data.get("sessionId") != self._session_id:
                return False, "会话已变化，已拒绝旧窗口的断开请求"
            return super().stop()

    def start(self, options=None):
        options = options if isinstance(options, dict) else {}
        with self.lock:
            client = self._client(options)
            if not client:
                return False, "请先加入共享会话"
            if self.is_alive():
                return False, "串口已经连接或正在连接，请直接查看共享终端"
            cfg = dict(self.config)
            incoming = options.get("config", {})
            if not isinstance(incoming, dict):
                return False, "连接参数格式错误"
            cfg.update({key: incoming[key] for key in CONFIG_KEYS if key in incoming})
            try:
                self.validate_config(cfg)
            except (ValueError, TypeError) as exc:
                return False, str(exc)
            cfg["port"] = cfg["port"].strip()
            self.config = cfg
            self._session_config = dict(cfg)
            self._session_id = secrets.token_hex(16)
            self._phase, self._last_error = "opening", ""
            self._controller = client["id"]
            self._frames.clear()
            self._frame_bytes = self._rx_seq = 0
            self._trimmed = False
            self._writes.clear()
            self._log_path = ""
            self.stats = self.default_stats()
            try:
                self.save_config()
            except OSError:
                self.log("warn", "连接参数保存失败，本次仍可连接")
            return super().start({})

    def on_stop(self):
        if self.transfer:
            self.transfer.abort_connection()
        with self.lock:
            port = self._port
        if port is not None:
            cancel = getattr(port, "cancel_read", None)
            if cancel:
                try:
                    cancel()
                except OSError:
                    pass

    def cleanup(self):
        if self.is_alive():
            self.stop_event.set()
            self.on_stop()
            self.thread.join(timeout=3)
        if self.transfer:
            self.transfer.cleanup()

    def _record(self, data, sid):
        with self.lock:
            if sid != self._session_id:
                return
            if self.transfer:
                self.transfer.feed(data, sid)
            self._rx_seq += 1
            frame = {"sessionId": sid, "seq": self._rx_seq, "ts": time.time(),
                     "data": base64.b64encode(data).decode("ascii"), "size": len(data)}
            self._frames.append(frame)
            self._frame_bytes += len(data)
            while self._frame_bytes > MAX_BUFFER or len(self._frames) > MAX_FRAMES:
                self._frame_bytes -= self._frames.popleft()["size"]
                self._trimmed = True
            self.stats["rxBytes"] += len(data)
            self._broadcast("serial", frame)

    def write_bytes(self, payload, client_id, name):
        """Caller holds the channel lock while writing terminal input."""
        try:
            count = self._port.write(payload)
            if count != len(payload):
                raise OSError("只写入了部分数据；请确认板子状态，不要自动重发")
        except Exception as exc:
            self._last_error = "串口写入失败: %s；结果未确认，请勿自动重发" % exc
            self._phase = "error"
            self.stats["failures"] += 1
            self.stats["consecutiveFailures"] = 1
            self.stop_event.set()
            self.on_stop()
            self.log("err", self._last_error)
            self.publish_state()
            raise OSError(self._last_error) from None
        self.stats["txBytes"] += count
        self.stats["txCount"] += 1
        self._broadcast("serial_tx", {"sessionId": self._session_id, "clientId": client_id,
                                      "name": name, "bytes": count, "ts": time.time()})
        return count

    def run_loop(self):
        cfg, sid = dict(self._session_config), self._session_id
        port, handler = None, None
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            port = self._port_factory(cfg)
            if self.stop_event.is_set():
                return
            if cfg["saveLog"]:
                try:
                    os.makedirs(self._log_dir, exist_ok=True)
                    path = os.path.join(self._log_dir, "serial-monitor.log")
                    handler = RotatingFileHandler(path, maxBytes=4 * 1024 * 1024,
                                                  backupCount=2, encoding="utf-8")
                    handler.terminator = ""
                    handler.emit(logging.makeLogRecord({"msg": "\n--- %s %s @ %d ---\n" %
                                                       (time.strftime("%Y-%m-%d %H:%M:%S"),
                                                        cfg["port"], cfg["baudrate"])}))
                    with self.lock:
                        self._log_path = path
                except OSError as exc:
                    self.log("warn", "接收日志文件不可写: %s" % exc)
            with self.lock:
                self._port = port
                self._phase = "connected"
            self.log("ok", "已连接 %s @ %d；多个窗口共享同一连接" % (cfg["port"], cfg["baudrate"]))
            self.publish_state()
            last_publish = time.monotonic()
            while not self.stop_event.is_set():
                data = port.read(min(max(port.in_waiting, 1), 4096))
                if data:
                    self._record(data, sid)
                    if handler:
                        text = decoder.decode(data)
                        if text:
                            handler.emit(logging.makeLogRecord({"msg": text}))
                if time.monotonic() - last_publish >= 1:
                    self.publish_state()
                    last_publish = time.monotonic()
        except Exception as exc:
            if not self.stop_event.is_set():
                message = str(exc)
                if isinstance(exc, PermissionError) or "access" in message.lower() or "拒绝访问" in message:
                    message = "串口被占用或权限不足，请在其他串口软件中断开该端口：" + message
                with self.lock:
                    self._last_error, self._phase = message, "error"
                    self.stats["failures"] += 1
                    self.stats["consecutiveFailures"] = 1
                self.log("err", message)
        finally:
            if self.transfer:
                self.transfer.abort_connection()
            if handler:
                tail = decoder.decode(b"", final=True)
                if tail:
                    handler.emit(logging.makeLogRecord({"msg": tail}))
                handler.close()
            if port:
                try:
                    port.close()
                except OSError:
                    pass
            with self.lock:
                self._port = None
                self._controller = None
                if self._phase != "error":
                    self._phase = "disconnected"

    def _state_reply(self, ok=True, error="", **fields):
        return {"ok": ok, "error": error, "state": self.snapshot(), **fields}

    @staticmethod
    def body_limit(action):
        return 3 * 1024 * 1024 if action in ("files/run", "file-presets/save") else 2 * 1024 * 1024

    def api(self, action, raw, data, query):
        if action == "ports":
            try:
                return {"ok": True, **self._port_lister()}, 200
            except Exception as exc:
                return {"ok": False, "error": "无法枚举串口: %s" % exc}, 500
        if action == "clients/join":
            with self.lock:
                self._prune_clients()
                if len(self._clients) >= 64:
                    return {"ok": False, "error": "观察窗口过多，请稍后重试"}, 429
                cid, token = secrets.token_hex(16), secrets.token_urlsafe(32)
                name = re.sub(r"[\x00-\x1f\x7f]", " ", str(data.get("name") or "观察窗口"))[:40].strip()
                self._clients[cid] = {"id": cid, "token": token, "name": name or "观察窗口", "seen": time.time()}
                reply = self._state_reply(clientId=cid, token=token, name=self._clients[cid]["name"])
            self.publish_state()
            return reply, 200
        guarded = self.authorize_api(action, data)
        if guarded:
            return guarded
        if action.startswith("macros/"):
            result = self.macros.api(action, data)
            if result and result[0].get("ok") and action != "macros/list":
                self.publish_state()
            return result
        if action.startswith("presets/"):
            return self.presets.api(action, data)
        if action == "file-presets/run":
            try:
                with self.lock:
                    self.transfer._check_owner(data)
                    preset = self.file_presets.execution(data.get("id"))
                    return self.transfer.api("files/run", {**data, **preset})
            except (ValueError, TypeError, UnicodeError) as exc:
                return {"ok": False, "error": str(exc)}, 409
            except OSError:
                return {"ok": False, "error": "预设脚本副本不可读取，请编辑预设重新选择文件"}, 400
        if action.startswith("file-presets/"):
            result = self.file_presets.api(action, data)
            if result and result[0].get("ok") and action != "file-presets/list":
                self.publish_state()
            return result
        if action.startswith("files/"):
            return self.transfer.api(action, data)
        if action.startswith("scripts/"):
            return {"ok": False, "error": "串口 Shell 脚本功能已移除，请使用快捷宏或终端输入"}, 410
        with self.lock:
            client = self._client(data)
            cid = client["id"]
            if action == "clients/heartbeat":
                return self._state_reply(), 200
            if action == "clients/rename":
                name = re.sub(r"[\x00-\x1f\x7f]", " ", str(data.get("name") or ""))[:40].strip()
                if not name:
                    return {"ok": False, "error": "窗口名称不能为空"}, 400
                client["name"] = name
                self.publish_state()
                return self._state_reply(), 200
            if action == "clients/leave":
                if cid == self._controller:
                    client["seen"] = 0
                else:
                    self._clients.pop(cid, None)
                self.publish_state()
                return {"ok": True}, 200
            if action == "output":
                if data.get("sessionId") != self._session_id:
                    return self._state_reply(False, "会话已变化，请重新同步终端"), 409
                try:
                    after = int(data.get("after", 0))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "日志序号不合法"}, 400
                first = self._frames[0]["seq"] if self._frames else self._rx_seq + 1
                return {"ok": True, "sessionId": self._session_id,
                        "frames": [f for f in self._frames if f["seq"] > after],
                        "firstSeq": first, "lastSeq": self._rx_seq,
                        "gap": after < first - 1, "trimmed": self._trimmed}, 200
            if action not in ("control/acquire", "control/release", "input"):
                return None
            if data.get("sessionId") != self._session_id:
                return self._state_reply(False, "会话已变化，已拒绝旧窗口的操作"), 409
            if not self.is_alive() or self._phase not in ("opening", "connected") or self.status != STATUS_RUNNING:
                return self._state_reply(False, "串口尚未连接或正在断开"), 409
            if action == "control/acquire":
                if self._controller not in (None, cid) and data.get("force") is not True:
                    return self._state_reply(False, "其他窗口持有控制权；确认终端状态后可显式接管"), 409
                self._controller = cid
                self.log("info", "%s 取得写入控制权（未发送板子命令）" % client["name"])
                self.publish_state()
                return self._state_reply(), 200
            if self._controller != cid:
                return self._state_reply(False, "当前为观察模式，请先取得控制权"), 409
            if action == "control/release":
                self._controller = None
                self.log("info", "%s 交还控制权；板子当前程序继续运行" % client["name"])
                self.publish_state()
                return self._state_reply(), 200
            if self._port is None or self._phase != "connected":
                return self._state_reply(False, "请等待串口连接完成后再输入"), 409
            try:
                encoded = data.get("data")
                if not isinstance(encoded, str) or len(encoded) > MAX_INPUT * 2:
                    raise ValueError("输入数据不合法")
                payload = base64.b64decode(encoded, validate=True)
                if not 1 <= len(payload) <= MAX_INPUT:
                    raise ValueError("单次输入必须是 1 到 16384 字节")
                write_id = data.get("writeId")
                if not isinstance(write_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", write_id):
                    raise ValueError("缺少有效的输入请求编号")
            except (ValueError, TypeError) as exc:
                return {"ok": False, "error": str(exc)}, 400
            key = (self._session_id, cid, write_id)
            digest = hashlib.sha256(payload).digest()
            previous = self._writes.get(key)
            if previous:
                if previous[0] != digest:
                    return {"ok": False, "error": "输入请求编号重复但内容不同"}, 409
                return {"ok": True, "bytesSent": previous[1], "duplicate": True}, 200
            if payload != b"\x03" and not self.transfer.input_allowed():
                return self._state_reply(False, "正在传送脚本，请等待复制完成后再输入；可使用停止或 Ctrl+C"), 409
            try:
                count = self.write_bytes(payload, cid, client["name"])
            except OSError:
                return self._state_reply(False, self._last_error), 500
            if payload == b"\x03":
                self.transfer.manual_interrupt()
            self._writes[key] = (digest, count)
            while len(self._writes) > 256:
                self._writes.popitem(last=False)
            return {"ok": True, "bytesSent": count, "duplicate": False}, 200
