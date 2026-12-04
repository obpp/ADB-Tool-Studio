"""Independent UART channels behind the shared serial HTTP API."""
import json
import os
import re
import secrets
import threading
from collections import OrderedDict

import apppaths
import connection
from tools.serial_monitor import SerialMonitorTool


class SerialChannel(SerialMonitorTool):
    def __init__(self, app_dir, channel_id, name, factory=None, lister=None, macros=None, presets=None, log_dir=None, file_presets=None):
        self.channel_id, self.channel_name = channel_id, name
        super().__init__(app_dir, factory, lister,
                         os.path.join(log_dir or os.path.join(apppaths.logs_dir(), "serial"), channel_id))
        if macros is not None:
            self.macros = macros
        if presets is not None:
            self.presets = presets
        if file_presets is not None:
            self.file_presets = file_presets

    def config_path(self):
        if self.channel_id == "default":
            return super().config_path()
        return os.path.join(self.app_dir, "config", "serial_channels", self.channel_id + ".json")

    def extra(self):
        return {**super().extra(), "channelId": self.channel_id, "channelName": self.channel_name}


class SerialMonitorManager:
    id, name, page, icon = "serial_monitor", "串口监控", "serial-monitor", "⌁"
    desc = "多个串口标签页独立连接，快捷宏和 AI 共享会话"
    body_limit = staticmethod(SerialMonitorTool.body_limit)

    def __init__(self, app_dir, port_factory=None, port_lister=None, log_dir=None):
        self.app_dir = app_dir
        self.lock = threading.RLock()
        self._factory, self._lister = port_factory, port_lister
        self._log_dir = log_dir
        self._channels = OrderedDict()
        self._manifest = os.path.join(app_dir, "config", "serial_monitor.channels.json")
        records = []
        try:
            with open(self._manifest, encoding="utf-8") as stream:
                saved = json.load(stream)
            if isinstance(saved, list):
                records = [item for item in saved if isinstance(item, dict) and
                           re.fullmatch(r"default|[a-f0-9]{16}", str(item.get("id", "")))]
        except (OSError, ValueError):
            pass
        for item in (records[:32] or [{"id": "default", "name": "串口 1"}]):
            if item["id"] not in self._channels:
                self._channels[item["id"]] = self._new(item["id"], self._name(item.get("name")))

    @staticmethod
    def _name(value):
        return re.sub(r"[\x00-\x1f\x7f]", "", str(value or "串口"))[:40] or "串口"

    def _new(self, channel_id, name):
        common = next(iter(self._channels.values()), None)
        return SerialChannel(self.app_dir, channel_id, name, self._factory, self._lister,
                             common.macros if common else None, common.presets if common else None,
                             self._log_dir, common.file_presets if common else None)

    def _values(self):
        with self.lock:
            return list(self._channels.values())

    def _persist(self, channels):
        os.makedirs(os.path.dirname(self._manifest), exist_ok=True)
        temporary = self._manifest + ".tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump([{"id": key, "name": value.channel_name} for key, value in channels.items()],
                      stream, ensure_ascii=False, indent=2)
        os.replace(temporary, self._manifest)

    def resolve_channel(self, channel_id=None, client_id=None):
        values = self._values()
        if channel_id:
            for channel in values:
                if channel.channel_id == channel_id:
                    return channel
            raise ValueError("串口标签已关闭，请刷新标签列表")
        if client_id:
            for channel in values:
                with channel.lock:
                    if client_id in channel._clients:
                        return channel
            raise ValueError("串口参与者已失效，请重新选择标签并加入")
        return values[0]

    def channels(self):
        result = []
        for channel in self._values():
            state = channel.snapshot()
            extra = state["extra"]
            config = extra.get("connection") or state["config"]
            result.append({"channelId": channel.channel_id, "name": channel.channel_name,
                           "port": config["port"], "baudrate": config["baudrate"],
                           "connected": extra["connected"], "phase": extra["phase"],
                           "status": state["status"], "error": extra["error"],
                           "rxBytes": state["stats"]["rxBytes"], "txBytes": state["stats"]["txBytes"]})
        return {"ok": True, "channels": result}

    def api(self, action, raw, data, query):
        try:
            if action == "channels/list":
                return self.channels(), 200
            if action == "channels/create":
                with self.lock:
                    if len(self._channels) >= 32:
                        return {"ok": False, "error": "最多同时保留 32 个串口标签，请先关闭不用的标签"}, 409
                    channel_id = secrets.token_hex(8)
                    name = self._name(data.get("name") or "串口 %d" % (len(self._channels) + 1))
                    channel = self._new(channel_id, name)
                    planned = OrderedDict(self._channels)
                    planned[channel_id] = channel
                    self._persist(planned)
                    self._channels = planned
                return {"ok": True, "channelId": channel_id, **self.channels()}, 200
            if action == "channels/close":
                with self.lock:
                    channel = self.resolve_channel(data.get("channelId"), data.get("clientId"))
                    with channel.lock:
                        if not channel._client(data):
                            return {"ok": False, "error": "请先加入要关闭的串口标签"}, 401
                        if data.get("sessionId") != channel.extra()["sessionId"]:
                            return {"ok": False, "error": "串口会话已变化，请重新观察后关闭"}, 409
                        if channel.is_alive():
                            return {"ok": False, "error": "请先取得控制权并断开当前串口，再关闭标签"}, 409
                    if self._channels.get(channel.channel_id) is not channel:
                        raise ValueError("标签已关闭")
                    planned = OrderedDict((key, value) for key, value in self._channels.items() if value is not channel)
                    if not planned:
                        replacement = secrets.token_hex(8)
                        planned[replacement] = self._new(replacement, "串口 1")
                    self._persist(planned)
                    self._channels = planned
                channel.cleanup()
                return {"ok": True, **self.channels()}, 200
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, 404
        except OSError:
            return {"ok": False, "error": "串口标签保存失败，请检查数据目录"}, 500
        return None

    @staticmethod
    def _port_key(value):
        value = value.strip()
        if os.name == "nt":
            return value.removeprefix("\\\\.\\").casefold()
        return os.path.realpath(value)

    def start(self, options=None):
        options = options or {}
        with self.lock:
            channel = self.resolve_channel(options.get("channelId"), options.get("clientId"))
            config = dict(channel.config)
            if not isinstance(options.get("config", {}), dict):
                return False, "连接参数格式错误"
            config.update(options.get("config", {}))
            port = config.get("port")
            if isinstance(port, str) and port.strip():
                for other in self._channels.values():
                    if other is not channel and other.is_alive():
                        active = other._session_config or other.config
                        if self._port_key(active["port"]) == self._port_key(port):
                            return False, "%s 已在另一个标签中打开，请切到该标签共享会话" % port
            return channel.start(options)

    @property
    def status(self):
        return "running" if self.is_alive() else "idle"

    def is_alive(self):
        return any(channel.is_alive() for channel in self._values())

    def brief(self):
        channels = self.channels()["channels"]
        ports = [item["port"] for item in channels if item["connected"]]
        return "%d 个标签 · %d 个已连接%s" % (len(channels), len(ports), " · " + ", ".join(ports) if ports else "")

    def extra(self):
        channels = self.channels()["channels"]
        return {"connected": any(item["connected"] for item in channels),
                "channels": channels, "error": "", "phase": self.status}

    def summary(self):
        channels = self.channels()["channels"]
        return {"id": self.id, "name": self.name, "page": self.page, "icon": self.icon,
                "desc": self.desc, "status": self.status, "startedAt": None, "uptime": 0,
                "brief": self.brief(), "stats": {"rxBytes": sum(item["rxBytes"] for item in channels),
                                                   "txBytes": sum(item["txBytes"] for item in channels)},
                "extra": self.extra(), "connection": connection.current(self.app_dir).info()}

    def stop(self):
        stopped = False
        for channel in self._values():
            if channel.is_alive():
                channel.stop()
                stopped = True
        return stopped, "已请求停止全部串口"

    def cleanup(self):
        for channel in self._values():
            channel.cleanup()

    def stop_device_watch(self):
        pass

    def reset_devices(self):
        pass
