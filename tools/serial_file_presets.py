"""Shared file execution presets; paths remain references and imported scripts stay in the data directory."""
import base64
import json
import ntpath
import os
import re
import secrets
import threading
import time

from tools.script_runner import MAX_SCRIPT_BYTES
from tools.serial_scripts import script_bytes
from tools.serial_transfer import SerialTransfer

OPTION_KEYS = ("remoteDir", "filename", "interpreter", "args", "timeout", "overwrite")


class SerialFilePresets:
    def __init__(self, app_dir):
        self.path = os.path.join(app_dir, "config", "serial_monitor.file-presets.json")
        self.directory = os.path.join(app_dir, "files", "serial-presets")
        self.lock = threading.RLock()
        self.items, self.revision, self.load_error = [], 0, ""
        try:
            with open(self.path, encoding="utf-8-sig") as stream:
                saved = json.load(stream)
            if not isinstance(saved, list):
                raise ValueError("脚本预设格式错误")
            for record in saved:
                self.items.append(self._record(record, existing=True))
            if len({item["id"] for item in self.items}) != len(self.items):
                raise ValueError("脚本预设编号重复")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, UnicodeError):
            self.items = []
            self.load_error = "脚本预设读取失败，请检查 config/serial_monitor.file-presets.json；原文件已保留"

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
            raise ValueError("脚本预设编号不合法")
        return value

    def _file(self, key):
        return os.path.join(self.directory, self._id(key) + ".sh")

    def _record(self, data, existing=False):
        if not isinstance(data, dict):
            raise ValueError("脚本预设格式错误")
        source = data.get("source")
        if source not in ("windows", "board", "stored"):
            raise ValueError("脚本来源不合法")
        argv, args, directory, timeout = SerialTransfer._options(data)
        filename = SerialTransfer._line(data.get("filename", ""), "保存文件名", 180)
        if filename in (".", "..") or "/" in filename or "\\" in filename:
            raise ValueError("保存文件名不能包含目录")
        record = {"source": source, "remoteDir": directory, "filename": filename,
                  "interpreter": data.get("interpreter", "sh"), "args": data.get("args", ""),
                  "timeout": timeout, "overwrite": data.get("overwrite", False)}
        if source == "stored":
            record["fileKey"] = self._id(data.get("fileKey"))
            original = SerialTransfer._line(data.get("originalName"), "文件名", 180)
            if not original or original in (".", "..") or "/" in original or "\\" in original:
                raise ValueError("导入文件名不合法")
            record["originalName"] = original
        else:
            path = SerialTransfer._line(data.get("path"), "脚本路径", 1000).strip()
            if len(path) >= 2 and path[0] == path[-1] and path[0] in "\"'":
                path = path[1:-1]
            if (source == "windows" and not os.path.isabs(path)) or (source == "board" and not path.startswith("/")):
                raise ValueError("脚本路径必须是绝对路径")
            if path.endswith(("/", "\\")):
                raise ValueError("请填写脚本文件路径")
            record["path"] = path
            original = ntpath.basename(path) if source == "windows" else path.rsplit("/", 1)[-1]
        name = SerialTransfer._line(data.get("name", ""), "预设名称", 240).strip()
        if len(name) > 40:
            raise ValueError("预设名称不能超过 40 个字")
        record["name"] = name or original[:40]
        record["id"] = self._id(data["id"]) if data.get("id") else secrets.token_hex(16)
        if existing and not data.get("id"):
            raise ValueError("已保存的预设缺少编号")
        record["updatedAt"] = data.get("updatedAt", time.time())
        return record

    def _ensure_loaded(self):
        if self.load_error:
            raise OSError(self.load_error)

    def listing(self):
        with self.lock:
            self._ensure_loaded()
            # Internal blob keys are not needed by callers; edits resolve the old copy by preset ID.
            return {"ok": True, "presets": [{key: value for key, value in item.items() if key != "fileKey"}
                                             for item in self.items], "revision": self.revision}

    def _commit(self, items):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + ".tmp", "w", encoding="utf-8") as stream:
            json.dump(items, stream, ensure_ascii=False, indent=2)
        os.replace(self.path + ".tmp", self.path)
        self.items = items
        self.revision += 1

    def _discard(self, key):
        if key and not any(item.get("fileKey") == key for item in self.items):
            try:
                os.remove(self._file(key))
            except OSError:
                pass

    def save(self, data):
        with self.lock:
            self._ensure_loaded()
            previous = next((item for item in self.items if item["id"] == data.get("id")), None)
            if data.get("id") and previous is None:
                raise ValueError("这个脚本预设已删除，请刷新后新建")
            record_data, payload, new_key = dict(data), None, None
            if data.get("source") == "upload":
                encoded = data.get("data")
                if not isinstance(encoded, str) or len(encoded) > (MAX_SCRIPT_BYTES + 2) // 3 * 4:
                    raise ValueError("导入的脚本超过 2 MB 或编码不正确")
                raw = base64.b64decode(encoded, validate=True)
                if len(raw) > MAX_SCRIPT_BYTES:
                    raise ValueError("导入的脚本超过 2 MB")
                try:
                    payload = script_bytes(raw.decode("utf-8-sig"))
                except UnicodeDecodeError:
                    raise ValueError("导入文件须为 UTF-8 文本脚本") from None
                new_key = secrets.token_hex(16)
                record_data.update(source="stored", fileKey=new_key, originalName=data.get("originalName"))
            elif data.get("source") == "stored":
                if previous is None or previous["source"] != "stored":
                    raise ValueError("请重新选择要导入的脚本文件")
                record_data.update(fileKey=previous["fileKey"], originalName=previous["originalName"])
            record = self._record(record_data)
            try:
                if payload is not None:
                    os.makedirs(self.directory, exist_ok=True)
                    with open(self._file(new_key), "xb") as stream:
                        stream.write(payload)
                items = [record if item["id"] == record["id"] else dict(item) for item in self.items]
                if previous is None:
                    items.append(record)
                self._commit(items)
            except OSError:
                self._discard(new_key)
                raise
            if previous:
                self._discard(previous.get("fileKey"))
            return self.listing()

    def execution(self, preset_id):
        with self.lock:
            self._ensure_loaded()
            item = next((item for item in self.items if item["id"] == preset_id), None)
            if item is None:
                raise ValueError("脚本预设已删除，请刷新列表")
            body = {key: item[key] for key in OPTION_KEYS}
            body["filePresetId"] = item["id"]
            if item["source"] == "stored":
                with open(self._file(item["fileKey"]), "rb") as stream:
                    payload = stream.read(MAX_SCRIPT_BYTES + 1)
                if len(payload) > MAX_SCRIPT_BYTES:
                    raise ValueError("预设文件超过 2 MB，请重新导入")
                body.update(source="upload", name=item["originalName"], data=base64.b64encode(payload).decode())
            else:
                body.update(source=item["source"], path=item["path"])
            return body

    def api(self, action, data):
        with self.lock:
            try:
                self._ensure_loaded()
                if action == "file-presets/list":
                    return self.listing(), 200
                if action == "file-presets/save":
                    return self.save(data), 200
                if action == "file-presets/delete":
                    previous = next((item for item in self.items if item["id"] == data.get("id")), None)
                    if previous is None:
                        raise ValueError("这个脚本预设已删除")
                    self._commit([item for item in self.items if item["id"] != previous["id"]])
                    self._discard(previous.get("fileKey"))
                    return self.listing(), 200
                return None
            except (ValueError, TypeError, UnicodeError) as exc:
                return {"ok": False, "error": str(exc)}, 400
            except OSError:
                return {"ok": False, "error": self.load_error or "脚本预设保存失败，请检查数据目录权限；原配置仍保留"}, 500
