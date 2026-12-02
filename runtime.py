# -*- coding: utf-8 -*-
"""进程内运行时信息：不落盘、不属于配置，只描述当前这个实例。

目前只有 HTTP 服务端口：桌面版由系统随机分配，工具（比如 HTTP 隧道）需要
知道实际值，但又不能反向 import server（server 会 import tools，形成循环）。
"""

app_port = 0
