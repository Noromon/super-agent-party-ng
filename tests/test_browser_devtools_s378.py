# -*- coding: utf-8 -*-
"""S378: devtools_panel——agent 访问 AI 浏览器 DevTools(F12) 的开关闸工具。

双闸设计：公告闸（tool_assembly 仅 agentDevtools=True 时 append DEVTOOLS_TOOL）+
运行闸（devtools_panel 复读设置——会话中途关开关后旧公告失效）。范围仅网页
标签 guest（用户裁决），宿主窗口 DevTools 不开放。本文件钉：关闸回指引、三动作
接线、tab_id 强转/mode 兜底、降级警示尾行、schema 独立于 all_cdp_tools、
公告/派发/渲染层/设置 UI/i18n 源钉。
"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.cdp_tool as XC  # noqa: E402


def _patch(monkeypatch, settings, reply="DevTools opened on tab 7 [detach]"):
    calls = []

    async def fake_load():
        return settings

    async def fake_call(name, args=None, timeout=None):
        calls.append((name, args, timeout))
        return reply

    monkeypatch.setattr(XC, "load_settings", fake_load)
    monkeypatch.setattr(XC, "call_vue_method", fake_call)
    return calls


_ON = {"chromeMCPSettings": {"agentDevtools": True}}


class TestGate:
    def test_switch_off_blocked(self, monkeypatch):
        calls = _patch(monkeypatch, {"chromeMCPSettings": {}})
        out = asyncio.run(XC.devtools_panel("open", 7))
        assert "未启用" in out and calls == []

    def test_missing_settings_blocked(self, monkeypatch):
        calls = _patch(monkeypatch, {})
        out = asyncio.run(XC.devtools_panel("open"))
        assert "未启用" in out and calls == []


class TestActions:
    def test_open_wired_with_warning(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.devtools_panel("open", 7))
        assert calls[0][0] == "setTabDevTools" and calls[0][1] == [7, "open", "detach"]
        assert "受信输入降级" in out and "close" in out

    def test_already_open_no_note(self, monkeypatch):
        _patch(monkeypatch, _ON, reply="DevTools already open on tab 7")
        out = asyncio.run(XC.devtools_panel("open", 7))
        assert "提示" not in out

    def test_close_tab_id_string_coerced(self, monkeypatch):
        calls = _patch(monkeypatch, _ON, reply="DevTools closed on tab 7")
        asyncio.run(XC.devtools_panel("close", tab_id="7"))
        assert calls[0][1] == [7, "close", "detach"]

    def test_status_active_tab_none_id(self, monkeypatch):
        calls = _patch(monkeypatch, _ON, reply="[]")
        asyncio.run(XC.devtools_panel("status"))
        assert calls[0][1] == [None, "status", "detach"]

    def test_bad_action_no_call(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.devtools_panel("inspect", 7))
        assert "open|close|status" in out and calls == []

    def test_bad_mode_falls_back_detach(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        asyncio.run(XC.devtools_panel("open", 7, mode="sideways"))
        assert calls[0][1] == [7, "open", "detach"]

    def test_bad_tab_id_no_call(self, monkeypatch):
        calls = _patch(monkeypatch, _ON)
        out = asyncio.run(XC.devtools_panel("open", "abc"))
        assert "tab_id" in out and calls == []


class TestPins:
    def test_schema_separate_from_all_cdp_tools(self):
        names = {t["function"]["name"] for t in XC.all_cdp_tools}
        assert "devtools_panel" not in names
        fn = XC.DEVTOOLS_TOOL["function"]
        assert fn["name"] == "devtools_panel"
        assert {"action", "tab_id", "mode"} <= set(fn["parameters"]["properties"])

    def test_assembly_gate(self):
        src = (_ROOT / "py" / "tool_assembly.py").read_text(encoding="utf-8")
        assert "settings['chromeMCPSettings'].get('agentDevtools')" in src
        assert 'tools.append(tk["devtools_tool"])' in src

    def test_server_export_and_hooks_dispatch(self):
        s = (_ROOT / "server.py").read_text(encoding="utf-8")
        assert '"devtools_tool": DEVTOOLS_TOOL' in s
        h = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")
        assert '"devtools_panel": devtools_panel' in h
        assert "devtools_panel," in h  # 导入行（S255 幽灵工具教训）

    def test_renderer_method(self):
        js = (_ROOT / "static" / "js" / "methods" / "98_browser_tabs.js")\
            .read_text(encoding="utf-8")
        for pat in ("setTabDevTools", "openDevTools({", "closeDevTools()",
                    "isDevToolsOpened()", "call select_page first"):
            assert pat in js

    def test_settings_switch_ui(self):
        h = (_ROOT / "static" / "templates" / "page_toolkit.html")\
            .read_text(encoding="utf-8")
        assert "chromeMCPSettings.agentDevtools === true" in h
        assert "chromeMCPAgentDevtoolsHint" in h

    def test_locales_both_languages(self):
        for loc in ("zh-CN", "en-US"):
            s = (_ROOT / "static" / "js" / "locales" / f"{loc}.js")\
                .read_text(encoding="utf-8")
            assert "'chromeMCPAgentDevtools'" in s and "'chromeMCPAgentDevtoolsHint'" in s
