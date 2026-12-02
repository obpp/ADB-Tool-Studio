# -*- coding: utf-8 -*-
"""HTTP 隧道：把本软件自己的 HTTP 服务端口反向映射到远程主机。

等价于：

    ssh -R 18765:127.0.0.1:<本机 HTTP 端口> -N user@remote

远程主机上打开 http://127.0.0.1:18765/ 就能访问串口页面和 HTTP 接口。
和 ADB 反向隧道共用 ssh 运行/重连/日志逻辑，只是本地目标换成了本软件自己。
"""

import runtime
from sshkit import resolve_ssh
from tools.ssh_tunnel import HOST_KEY_POLICIES, SshTunnelTool, UP_HINT_DELAY
from toolbase import as_bool, as_enum, as_int, as_num, as_str, shell_join

DEFAULT_REMOTE_PORT = 18765


class HttpTunnelTool(SshTunnelTool):

    id = "http_tunnel"
    name = "HTTP 隧道"
    page = "http-tunnel"
    icon = "⇄"

    def __init__(self, app_dir, app_port=None):
        self._app_port = app_port
        SshTunnelTool.__init__(self, app_dir)

    @property
    def desc(self):
        return "把本软件的本机 HTTP 服务端口反向映射到远程主机，远程可直接打开串口页面"

    # ---------------- 配置 ----------------

    def default_config(self):
        return {
            "sshPath": resolve_ssh(),
            "host": "",
            "user": "",
            "sshPort": 22,
            "identityFile": "",
            "hostKeyPolicy": "accept-new",
            "keepAlive": True,
            "batchMode": True,
            "remotePort": DEFAULT_REMOTE_PORT,
            "gatewayPorts": False,
            "autoReconnect": True,
            "reconnectInterval": 3.0,
        }

    def sanitize_config(self, raw, base=None):
        base = dict(base) if isinstance(base, dict) else self.default_config()
        raw = raw if isinstance(raw, dict) else {}
        return {
            "sshPath": as_str(raw, "sshPath", base["sshPath"]) or resolve_ssh(),
            "host": as_str(raw, "host", base["host"]).strip(),
            "user": as_str(raw, "user", base["user"]).strip(),
            "sshPort": as_int(raw, "sshPort", base["sshPort"], 1, 65535),
            "identityFile": as_str(raw, "identityFile",
                                   base["identityFile"]).strip(),
            "hostKeyPolicy": as_enum(raw, "hostKeyPolicy",
                                     base["hostKeyPolicy"], HOST_KEY_POLICIES),
            "keepAlive": as_bool(raw, "keepAlive", base["keepAlive"]),
            "batchMode": as_bool(raw, "batchMode", base["batchMode"]),
            "remotePort": as_int(raw, "remotePort", base["remotePort"], 1, 65535),
            "gatewayPorts": as_bool(raw, "gatewayPorts", base["gatewayPorts"]),
            "autoReconnect": as_bool(raw, "autoReconnect", base["autoReconnect"]),
            "reconnectInterval": as_num(raw, "reconnectInterval",
                                        base["reconnectInterval"], 0.5, 3600),
        }

    # ---------------- 目标 ----------------

    def resolve_app_port(self):
        """本软件当前监听的 HTTP 端口；测试或独立实例可以直接注入。"""
        if self._app_port:
            return int(self._app_port)
        return int(getattr(runtime, "app_port", 0) or 0)

    def active_target(self, cfg=None):
        cfg = cfg if isinstance(cfg, dict) else self.config
        return {"remotePort": cfg["remotePort"],
                "localHost": "127.0.0.1",
                "localPort": self.resolve_app_port()}

    def extra(self):
        cfg = self.config
        return {
            "remoteSpec": self.remote_spec(cfg),
            "localSpec": self.local_spec(cfg),
            "target": ("%s@%s" % (cfg["user"], cfg["host"])) if cfg["user"] else cfg["host"],
            "connected": self.connected(),
            "command": shell_join(self.display_command(cfg)),
            "blockedPort": self._blocked_port,
            "appPort": self.resolve_app_port(),
        }

    # ---------------- 运行 ----------------

    def run_loop(self):
        if not self.resolve_app_port():
            self.log("err", "还拿不到本机 HTTP 服务端口，无法建立隧道")
            return
        SshTunnelTool.run_loop(self)

    def connected_hint(self, cfg, target, ssh_mode):
        host = cfg["host"] or "远程主机"
        self.log("info", "在 %s 上访问 http://127.0.0.1:%d/ 即可打开本软件"
                 % (host, target["remotePort"]))

    def _hint_when_up(self, proc, target, ssh_mode):
        if self.stop_event.wait(UP_HINT_DELAY):
            return
        if self.stop_event.is_set() or proc.poll() is not None:
            return
        with self.lock:
            if self.process is not proc:
                return
            port = target["remotePort"]
            self._blocked_port = None
        self.publish_state()
        self.log("ok", "隧道已建立：远程主机上访问 http://127.0.0.1:%d/ 打开本软件" % port)
        self.log("warn", "本服务没有鉴权，能访问这个端口的人就能操作串口；只在可信网络和服务器上开")
