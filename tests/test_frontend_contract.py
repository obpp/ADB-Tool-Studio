import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fp:
        return fp.read()


class SettingsConnectionCardTest(unittest.TestCase):
    def test_card_ids_present(self):
        html = read("static/settings.html")
        for dom_id in ("conn-card", "conn-mode-adb", "conn-mode-ssh",
                       "conn-panel-adb", "conn-panel-ssh", "conn-host",
                       "conn-port", "conn-user", "conn-key", "btn-conn-key",
                       "conn-policy", "conn-timeout", "conn-remount",
                       "conn-status", "btn-conn-test", "btn-conn-save",
                       "conn-running"):
            self.assertIn('id="%s"' % dom_id, html)

    def test_connection_js_loaded(self):
        self.assertIn("/static/connection.js", read("static/settings.html"))


class SidebarConnectionTest(unittest.TestCase):
    def test_sidebar_has_connection_row(self):
        js = read("static/shell.js")
        self.assertIn("'连接'", js)
        self.assertIn("connectionInfo", js)
        self.assertIn("connection-text", js)
        self.assertIn("/settings#conn-card", js)

    def test_ssh_device_branch(self):
        js = read("static/shell.js")
        self.assertIn("SSH 在线", js)
        self.assertIn("连不上", js)

    def test_sidebar_quick_toggle(self):
        js = read("static/shell.js")
        self.assertIn("/api/connection", js)
        self.assertIn("toggleConnection", js)

    def test_toggle_opens_choice_menu(self):
        js = read("static/shell.js")
        # 点击连接行弹菜单让用户选，而不是直接切到另一种模式
        self.assertIn("openToggleMenu", js)
        self.assertIn("'role', 'menu'", js)
        self.assertIn("menuitemradio", js)
        self.assertIn("aria-expanded", js)
        self.assertIn("aria-checked", js)
        self.assertIn("ArrowDown", js)
        self.assertIn("Escape", js)
        self.assertIn("conn-menu", js)
        css = read("static/style.css")
        self.assertIn(".conn-menu", css)


class SerialModeTest(unittest.TestCase):
    def test_settings_card_has_serial_tab(self):
        html = read("static/settings.html")
        self.assertIn('id="conn-mode-serial"', html)
        self.assertIn('id="conn-panel-serial"', html)
        self.assertIn("串口参数在串口页选择", html)

    def test_connection_js_handles_serial(self):
        js = read("static/connection.js")
        self.assertIn("'adb', 'ssh', 'serial'", js)
        self.assertIn("#conn-mode-", js)
        self.assertIn("#conn-panel-", js)

    def test_sidebar_has_serial_menu_item(self):
        js = read("static/shell.js")
        self.assertIn("switchTo('serial')", js)
        self.assertIn("addItem('串口'", js)

    def test_serial_page_shows_connection_row(self):
        js = read("static/shell.js")
        self.assertNotIn("connRow.hidden = activeId === 'serial_monitor'", js)


class SerialMonitorLayoutTest(unittest.TestCase):
    def test_session_presets_and_expanded_params(self):
        html = read("static/serial-monitor.html")
        for dom_id in ("serial-preset-list", "btn-preset-save",
                       "btn-preset-new", "btn-preset-delete",
                       "serial-preset-dialog", "serial-preset-name",
                       "cfg-bits", "cfg-parity", "cfg-stops", "cfg-flow"):
            self.assertIn('id="%s"' % dom_id, html)
        self.assertIn("serial-advanced-inline", html)
        self.assertNotIn('id="serial-advanced"', html)

    def test_compact_terminal_toolbar_and_telemetry(self):
        html = read("static/serial-monitor.html")
        for dom_id in ("serial-command-bar", "serial-telemetry", "meta-rx",
                       "meta-tx", "meta-viewers", "buffer-status",
                       "btn-macro-toggle"):
            self.assertIn(dom_id, html)
        self.assertNotIn("serial-clipboard-tools", html)

    def test_js_wires_presets_and_connect(self):
        js = read("static/serial-monitor.js")
        for needle in ("presets/list", "presets/save", "presets/delete",
                       "connectSerial", "fillPreset", "btn-macro-toggle"):
            self.assertIn(needle, js)

    def test_single_control_button_and_selection_color(self):
        html = read("static/serial-monitor.html")
        self.assertIn('id="btn-control"', html)
        self.assertNotIn("btn-acquire", html)
        self.assertNotIn("btn-release", html)
        js = read("static/serial-monitor.js")
        self.assertIn("control/acquire", js)
        self.assertIn("control/release", js)
        self.assertIn("selectionBackground", js)


class HttpTunnelPageTest(unittest.TestCase):
    def test_page_present(self):
        html = read("static/http-tunnel.html")
        for dom_id in ("cmd-preview", "cfg-host", "cfg-user", "cfg-sshport",
                       "cfg-remoteport", "http-target", "btn-start",
                       "btn-stop", "log"):
            self.assertIn('id="%s"' % dom_id, html)
        self.assertIn("/static/http-tunnel.js", html)

    def test_js_targets_local_http(self):
        js = read("static/http-tunnel.js")
        self.assertIn("http_tunnel", js)
        self.assertIn("127.0.0.1:", js)
        self.assertIn("18765", js)

    def test_help_has_tunnel_entry(self):
        self.assertIn("http_tunnel:", read("static/help.js"))


class HiddenAttributeTest(unittest.TestCase):
    def test_hidden_beats_component_display(self):
        # .field { display:flex } 会盖掉浏览器对 [hidden] 的默认 display:none，
        # 结果 SSH 模式下「adb 路径」还露着、ADB 模式下「SSH 目标」也一直显示。
        css = read("static/style.css")
        self.assertIn("[hidden] { display: none !important; }", css)


class ToolPagesTest(unittest.TestCase):
    def test_pages_have_mode_blocks(self):
        for page in ("scripts.html", "replace-image.html", "push-file.html"):
            html = read("static/" + page)
            self.assertIn('id="adb-path-field"', html)
            self.assertIn('id="device-field"', html)
            self.assertIn('id="ssh-target-field"', html)
            self.assertIn("/static/connection.js", html)

    def test_tool_js_skips_serial_in_ssh(self):
        for js in ("scripts.js", "replace-image.js", "push-file.js"):
            text = read("static/" + js)
            self.assertIn("CONNECTION", text)
            self.assertIn("isSsh", text)


class TunnelPageTest(unittest.TestCase):
    def test_title_and_targets(self):
        html = read("static/ssh-tunnel.html")
        self.assertIn("<h1>反向隧道</h1>", html)
        js = read("static/ssh-tunnel.js")
        self.assertIn("targets", js)
        self.assertIn("CONNECTION", js)


class AlwaysAdbAndHelpTest(unittest.TestCase):
    def test_notice_and_guard(self):
        html = read("static/always-adb.html")
        self.assertIn('id="adb-only-notice"', html)
        self.assertIn("本功能仅支持 ADB", html)
        js = read("static/always-adb.js")
        self.assertIn("CONNECTION", js)
        self.assertIn("adbOnly", js)

    def test_help_has_ssh_section(self):
        html = read("static/help.html")
        self.assertIn('id="ssh"', html)
        self.assertIn("BatchMode", html)
        self.assertIn("loopback", html)
