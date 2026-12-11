# -*- coding: utf-8 -*-
"""S379: webview_cookie——分区 Cookie 读写（含 httpOnly）+ 用户直连 F12 三入口。

S378 的 agent 弹面板方向作废（面板 agent 自己用不了，用户自己会点）：devtools_panel
工具与 agentDevtools 开关整体退役，渲染层 setTabDevTools 保留给用户三入口（工具栏
按钮/F12/标签右键菜单）。真能力补位=webview_cookie：document.cookie 的超集
（httpOnly/secure/sameSite/expires 全属性），走主进程 session.cookies。
双闸沿用 S378 骨架：公告闸（agentCookies 开关）+ 运行闸（复读设置）。
本文件钉：双闸、三动作参数接线、参数校验、退役全域清零、UI/IPC/菜单/快捷键源钉。
"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.cdp_tool as XC  # noqa: E402


def _patch(monkeypatch, settings, reply=None):
    calls = []

    async def fake_load():
        return settings

    async def fake_call(name, args=None, timeout=None):
        calls.append((name, args, timeout))
        return {"ok": True, "partition": "persist:agent-direct"} if reply is None else reply

    monkeypatch.setattr(XC, "load_settings", fake_load)
    monkeypatch.setattr(XC, "call_vue_method", fake_call)
    return calls


_ON = {"chromeMCPSettings": {"agentCookies": True}}


class TestGate:
    def test_switch_off_blocked(self, monkeypatch):
        calls = _patch(monkeypatch, {"chromeMCPSettings": {}})
        out = asyncio.run(XC.webview_cookie("set", url="https://a.com", name="n", value="v"))
        assert "未启用" in out and calls == []

    def test_missing_settings_blocked(self, monkeypatch):
        calls = _patch(monkeypatch, {})
        out = asyncio.run(XC.webview_cookie("list", domain="a.com"))
        assert "未启用" in out and calls == []


class TestActions:
    def test_set_wired_full_attributes(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.webview_cookie(
            "set", tab_id="7", url="https://a.com/x", name="sid", value="tok",
            domain=".a.com", path="/", secure=True, http_only=True,
            same_site="no-restriction", expires=1893456000))
        name, args, _t = calls[0]
        assert name == "tabCookieOp" and args[0] == 7
        d = args[1]
        assert d["action"] == "set" and d["url"] == "https://a.com/x"
        assert d["name"] == "sid" and d["value"] == "tok"
        assert d["domain"] == ".a.com" and d["secure"] is True
        assert d["httpOnly"] is True and d["sameSite"] == "no_restriction"
        assert d["expirationDate"] == 1893456000
        assert "分区" in out  # 共享登录态提示

    def test_set_requires_url_and_name(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.webview_cookie("set", url="https://a.com"))
        assert "url 与 name" in out and calls == []

    def test_list_requires_scope(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.webview_cookie("list"))
        assert "url 或 domain" in out and calls == []

    def test_list_by_domain_wired(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        asyncio.run(XC.webview_cookie("list", domain=".a.com"))
        assert calls[0][1][1]["domain"] == ".a.com"

    def test_delete_requires_url_and_name(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.webview_cookie("delete", name="sid"))
        assert "url 与 name" in out and calls == []

    def test_bad_action_no_call(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.webview_cookie("dump", url="https://a.com"))
        assert "set|list|delete" in out and calls == []

    def test_bad_tab_id_no_call(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.webview_cookie("list", tab_id="x", domain="a.com"))
        assert "tab_id" in out and calls == []

    def test_bad_same_site_dropped(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        asyncio.run(XC.webview_cookie("set", url="https://a.com", name="n",
                                      value="v", same_site="whatever"))
        assert "sameSite" not in calls[0][1][1]

    def test_bad_expires_omitted(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        asyncio.run(XC.webview_cookie("set", url="https://a.com", name="n",
                                      value="v", expires="soon"))
        assert "expirationDate" not in calls[0][1][1]

    def test_error_result_passthrough(self, monkeypatch):
        _patch(monkeypatch, _ON, reply={"ok": False, "err": "no-webcontents"})
        out = asyncio.run(XC.webview_cookie("set", url="https://a.com", name="n", value="v"))
        assert "no-webcontents" in out and "分区" not in out


class TestPins:
    def test_schema_separate_from_all_cdp_tools(self):
        names = {t["function"]["name"] for t in XC.all_cdp_tools}
        assert "webview_cookie" not in names
        fn = XC.COOKIE_TOOL["function"]
        assert fn["name"] == "webview_cookie"
        props = fn["parameters"]["properties"]
        assert {"action", "tab_id", "url", "name", "http_only", "same_site",
                "expires"} <= set(props)

    def test_assembly_and_server_and_hooks(self):
        src = (_ROOT / "py" / "tool_assembly.py").read_text(encoding="utf-8")
        assert "settings['chromeMCPSettings'].get('agentCookies')" in src
        assert 'tools.append(tk["cookie_tool"])' in src
        s = (_ROOT / "server.py").read_text(encoding="utf-8")
        assert '"cookie_tool": COOKIE_TOOL' in s
        h = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")
        assert '"webview_cookie": webview_cookie' in h
        assert "webview_cookie," in h  # 导入行（S255 幽灵工具教训）

    def test_s378_retired_everywhere(self):
        files = ["server.py", "py/tool_assembly.py", "py/tool_hooks.py",
                 "py/cdp_tool.py", "static/templates/page_toolkit.html",
                 "static/js/locales/zh-CN.js", "static/js/locales/en-US.js",
                 "static/js/methods/98_browser_tabs.js"]
        for rel in files:
            t = (_ROOT / rel).read_text(encoding="utf-8")
            for ghost in ("agentDevtools", "DEVTOOLS_TOOL", "devtools_panel",
                          "devtools_tool"):
                assert ghost not in t, f"{ghost} still in {rel}"

    def test_main_process_ipc(self):
        m = (_ROOT / "main.js").read_text(encoding="utf-8")
        assert "ipcMain.handle('webview-cookie'" in m
        assert "ses.cookies.set(" in m and "ses.cookies.get(" in m
        assert "ses.cookies.remove(" in m
        assert "slice(0, 50)" in m  # list 限量
        p = (_ROOT / "static/js/preload.js").read_text(encoding="utf-8")
        assert "webviewCookie" in p and "'webview-cookie'" in p

    def test_user_f12_entries(self):
        js = (_ROOT / "static/js/methods/98_browser_tabs.js").read_text(encoding="utf-8")
        for pat in ("setTabDevTools", "toggleTabDevToolsUI", "tabCookieOp",
                    "devtools-opened", "devtools-closed", "isDevToolsOpened()"):
            assert pat in js
        sc = (_ROOT / "static/js/methods/58_shortcuts_input.js").read_text(encoding="utf-8")
        assert "F12" in sc and "toggleTabDevToolsUI" in sc
        r = (_ROOT / "static/js/renderer.js").read_text(encoding="utf-8")
        assert "devtools" in r  # browser-tab-action 分支
        m = (_ROOT / "main.js").read_text(encoding="utf-8")
        assert m.count("tabDevtools") >= 3  # zh + en + 菜单项
        assert "act('devtools')" in m
        for tpl in ("static/index.html", "static/templates/page_chat_bar.html"):
            h = (_ROOT / tpl).read_text(encoding="utf-8")
            assert "toggleTabDevToolsUI" in h and "browserDevtools" in h

    def test_locales(self):
        for loc in ("zh-CN", "en-US"):
            s = (_ROOT / "static" / "js" / "locales" / f"{loc}.js")\
                .read_text(encoding="utf-8")
            for k in ("'chromeMCPAgentCookies'", "'chromeMCPAgentCookiesHint'",
                      "'browserDevtools'", "'browserDevtoolsNoPage'"):
                assert k in s, f"{k} missing in {loc}"
