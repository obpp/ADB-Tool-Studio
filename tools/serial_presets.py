# -*- coding: utf-8 -*-
"""串口会话预设：名称 + 一组连接参数，存 config/serial_monitor.presets.json。

和脚本库一样是本地文件，不碰串口；预设只是把参数记下来，双击时由页面
把这些值填回表单再发起连接。
"""

import json
import os
import re
import secrets
import threading
import time

FLOWS = ("none", "rtscts", "xonxoff", "dsrdtr")
PARITIES = ("N", "E", "O", "M", "S")
BYTESIZES = (5, 6, 7, 8)
STOPBITS = (1, 1.5, 2)
MAX_NAME = 60


def _as_int(value, label, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("%s必须是整数" % label)
    if number < low or number > high:
        raise ValueError("%s必须在 %d-%d 之间" % (label, low, high))
    return number


def _as_stopbits(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("停止位不合法")
    if number not in STOPBITS:
        raise ValueError("停止位只能是 1、1.5 或 2")
    return int(number) if number == int(number) else number


def _clean_name(value, fallback):
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    return text[:MAX_NAME] or fallback


class SerialPresets(object):
    def __init__(self, app_dir):
        self.path = os.path.join(app_dir, "config", "serial_monitor.presets.json")
        self.lock = threading.RLock()
        self.items = self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as stream:
                records = json.load(stream)
        except (OSError, ValueError):
            return []
        if not isinstance(records, list):
            return []
        return [item for item in records if isinstance(item, dict)
                and re.fullmatch(r"[a-f0-9]{32}", str(item.get("id", "")))]

    def _persist(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(self.items, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, self.path)

    def listing(self):
        with self.lock:
            return [dict(item) for item in self.items]

    def _validate(self, data):
        port = str(data.get("port") or "").strip()
        if not port:
            raise ValueError("预设必须填写串口")
        if len(port.encode("utf-8")) > 300:
            raise ValueError("串口名称过长")
        baudrate = _as_int(data.get("baudrate"), "波特率", 50, 4000000)
        bytesize = _as_int(data.get("bytesize", 8), "数据位", 5, 8)
        if bytesize not in BYTESIZES:
            raise ValueError("数据位只能是 5、6、7 或 8")
        parity = str(data.get("parity") or "N").upper()
        if parity not in PARITIES:
            raise ValueError("校验位不合法")
        stopbits = _as_stopbits(data.get("stopbits", 1))
        flow = str(data.get("flow") or "none")
        if flow not in FLOWS:
            raise ValueError("流控方式不合法")
        save_log = data.get("saveLog", True)
        if isinstance(save_log, str):
            save_log = save_log.lower() in ("1", "true", "yes", "on")
        return {
            "port": port,
            "baudrate": baudrate,
            "bytesize": bytesize,
            "parity": parity,
            "stopbits": stopbits,
            "flow": flow,
            "saveLog": bool(save_log),
        }

    def save(self, preset_id, data):
        values = self._validate(data or {})
        fallback = "%s @ %d" % (values["port"], values["baudrate"])
        name = _clean_name((data or {}).get("name"), fallback)
        with self.lock:
            preset_id = preset_id or ""
            if preset_id and not any(item["id"] == preset_id for item in self.items):
                raise ValueError("预设不存在，请刷新后重试")
            preset_id = preset_id or secrets.token_hex(16)
            record = {"id": preset_id, "name": name, "updatedAt": time.time()}
            record.update(values)
            index = next((i for i, item in enumerate(self.items)
                          if item["id"] == preset_id), None)
            if index is None:
                self.items.append(record)
            else:
                self.items[index] = record
            self._persist()
            return dict(record)

    def delete(self, preset_id):
        if not isinstance(preset_id, str) or not re.fullmatch(r"[a-f0-9]{32}", preset_id):
            raise ValueError("预设编号不合法")
        with self.lock:
            remaining = [item for item in self.items if item["id"] != preset_id]
            if len(remaining) == len(self.items):
                raise ValueError("预设不存在")
            previous, self.items = self.items, remaining
            try:
                self._persist()
            except OSError:
                self.items = previous
                raise

    def api(self, action, data):
        try:
            if action == "presets/list":
                return {"ok": True, "presets": self.listing()}, 200
            if action == "presets/save":
                record = self.save(data.get("id", ""), data)
                return {"ok": True, "preset": record,
                        "presets": self.listing()}, 200
            if action == "presets/delete":
                self.delete(data.get("id"))
                return {"ok": True, "presets": self.listing()}, 200
            return None
        except (ValueError, UnicodeError) as exc:
            return {"ok": False, "error": str(exc)}, 400
        except OSError as exc:
            return {"ok": False, "error": "本地预设库不可读写: %s" % exc}, 500
