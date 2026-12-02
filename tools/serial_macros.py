# -*- coding: utf-8 -*-
"""Saved literal terminal input. Macros do not create or execute script files."""
import json
import os
import re
import secrets
import threading

ENDINGS = {"none": "", "cr": "\r", "lf": "\n", "crlf": "\r\n"}


class SerialMacros:
    def __init__(self, app_dir, max_input):
        self.path = os.path.join(app_dir, "config", "serial_monitor.macros.json")
        self.max_input = max_input
        self.lock = threading.RLock()
        self.revision = 0
        self.items = []
        self.load_error = ""
        try:
            with open(self.path, encoding="utf-8-sig") as stream:
                saved = json.load(stream)
            if not isinstance(saved, list):
                raise ValueError("宏配置必须是列表")
            items = [self._record(item, existing=True) for item in saved]
            if len({item["id"] for item in items}) != len(items):
                raise ValueError("宏编号重复")
            self.items = items
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, UnicodeError):
            self.load_error = "宏配置读取失败，请检查 config/serial_monitor.macros.json；原文件已保留"

    def _record(self, data, existing=False):
        if not isinstance(data, dict):
            raise ValueError("宏格式不合法")
        content = data.get("content")
        ending = data.get("ending", "none")
        if not isinstance(content, str) or not content:
            raise ValueError("请填写要发送的指令或文字")
        if not isinstance(ending, str) or ending not in ENDINGS:
            raise ValueError("末尾换行设置不合法")
        if len((content + ENDINGS[ending]).encode("utf-8")) > self.max_input:
            raise ValueError("单个宏含末尾换行最多 %d 字节，请拆成多个宏" % self.max_input)
        name = data.get("name", "")
        if not isinstance(name, str) or len(name) > 40 or any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise ValueError("按钮名称须为不超过 40 字的单行文字")
        name = name.strip() or (content.splitlines()[0].strip()[:40] if content.splitlines() else "") or "宏"
        name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip() or "宏"
        sid = data.get("id", "")
        if not isinstance(sid, str) or (sid and not re.fullmatch(r"[a-f0-9]{32}", sid)):
            raise ValueError("宏编号不合法")
        if existing and not sid:
            raise ValueError("已保存的宏缺少编号")
        return {"id": sid or secrets.token_hex(16), "name": name, "content": content, "ending": ending}

    def listing(self):
        with self.lock:
            if self.load_error:
                raise OSError(self.load_error)
            return {"ok": True, "macros": [dict(item) for item in self.items], "revision": self.revision}

    def _commit(self, items):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(items, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, self.path)
        self.items = items
        self.revision += 1

    def api(self, action, data):
        with self.lock:
            try:
                if self.load_error:
                    raise OSError(self.load_error)
                if action == "macros/list":
                    return self.listing(), 200
                if action == "macros/save":
                    record = self._record(data)
                    items = [dict(item) for item in self.items]
                    index = next((i for i, item in enumerate(items) if item["id"] == record["id"]), None)
                    if data.get("id") and index is None:
                        raise ValueError("这个宏已被删除，请新建后保存")
                    if index is None:
                        items.append(record)
                    else:
                        items[index] = record
                    self._commit(items)
                    return {**self.listing(), "macro": dict(record)}, 200
                if action == "macros/delete":
                    sid = data.get("id")
                    if not any(item["id"] == sid for item in self.items):
                        raise ValueError("这个宏不存在，请刷新列表")
                    self._commit([item for item in self.items if item["id"] != sid])
                    return self.listing(), 200
                return None
            except (ValueError, TypeError, UnicodeError) as exc:
                return {"ok": False, "error": str(exc)}, 400
            except OSError:
                return {"ok": False, "error": self.load_error or "宏保存失败，请检查配置目录是否可写；原配置仍保留"}, 500
