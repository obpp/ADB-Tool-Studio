# -*- coding: utf-8 -*-
"""Legacy script storage retained only for existing-data migration."""
import json
import os
import re
import secrets
import threading
import time

from tools.script_runner import MAX_SCRIPT_BYTES, safe_filename

CHUNK_BYTES = 256
MAX_WIRE_LINE = 3000
ACK_TIMEOUT = 15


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
