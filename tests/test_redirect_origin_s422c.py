# -*- coding: utf-8 -*-
# S422c 守卫：浏览器族送审按活动标签**实时** URL 判 origin（T2#4 重定向轴）。
# 旧 _S393_PAGE_URL 仅显式 navigate/select 更新，JS 跳转(location=...) 后粘滞——
# 「公网页 JS 跳到 127.0.0.1」后 get_page_markdown/evaluate_script 仍按陈旧公网值
# 零审批白嫖本机 API。修复：s393_live_page_url 读 getPagesInfo active/tab_id url，
# 经 authorize/_s393_approval 透传作送审 origin；异常回落陈旧值。
import asyncio
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s422c"))

import py.cdp_tool as cdp  # noqa: E402
from py import gov_gates as gg  # noqa: E402
from py.tool_hooks import _s393_approval  # noqa: E402


def _settings():
    return {"CLISettings": {"engine": "local", "cc_path": "C:/ws", "enabled": True},
            "localEnvSettings": {"permissionMode": "default"}}


def _patch_pages(pages):
    orig = cdp.call_vue_method

    async def fake(method, args=None, **kw):
        if method == "getPagesInfo":
            if isinstance(pages, Exception):
                raise pages
            return json.dumps(pages)
        return "ok"
    cdp.call_vue_method = fake
    return orig


class TestLivePageUrl:
    def test_active_tab(self):
        orig = _patch_pages([{"index": 0, "id": 7, "url": "http://127.0.0.1:8188", "active": True},
                             {"index": 1, "id": 8, "url": "https://pub.example", "active": False}])
        try:
            assert asyncio.run(cdp.s393_live_page_url()) == "http://127.0.0.1:8188"
        finally:
            cdp.call_vue_method = orig

    def test_tab_id_target(self):
        orig = _patch_pages([{"index": 0, "id": 7, "url": "http://127.0.0.1:8188", "active": True},
                             {"index": 1, "id": 8, "url": "https://pub.example", "active": False}])
        try:
            assert asyncio.run(cdp.s393_live_page_url({"tab_id": 8})) == "https://pub.example"
        finally:
            cdp.call_vue_method = orig

    def test_no_active_blank(self):
        orig = _patch_pages([{"index": 0, "id": 7, "url": "https://pub.example", "active": False}])
        try:
            assert asyncio.run(cdp.s393_live_page_url()) == ""
        finally:
            cdp.call_vue_method = orig

    def test_ipc_error_returns_none(self):
        orig = _patch_pages(RuntimeError("boom"))
        try:
            assert asyncio.run(cdp.s393_live_page_url()) is None
        finally:
            cdp.call_vue_method = orig


class TestNeedsPage:
    def test_membership(self):
        assert cdp.s393_needs_page("get_page_markdown") is True   # 操作族
        assert cdp.s393_needs_page("page_fetch") is False  # S429：URL 参数族按参数判（evaluate_script 已移除）
        assert cdp.s393_needs_page("webview_cookie") is True
        assert cdp.s393_needs_page("navigate_page") is False      # URL 参数族按参数判
        assert cdp.s393_needs_page("read_file_tool") is False


class TestGateUsesLiveUrl:
    def _capture(self, monkeypatch):
        seen = {}

        def fake_gate(name, params, settings, page_url=""):
            seen["page_url"] = page_url
            return "REASON"  # 非 None → 直接进 payload（本测只看透传值）
        monkeypatch.setattr(gg, "s393_gate", fake_gate)
        return seen

    def test_live_url_forwarded(self, monkeypatch):
        seen = self._capture(monkeypatch)
        _s393_approval("get_page_markdown", {}, _settings(), page_url="http://127.0.0.1:7860/x")
        assert seen["page_url"] == "http://127.0.0.1:7860/x"

    def test_none_falls_back_to_stale(self, monkeypatch):
        seen = self._capture(monkeypatch)
        tok = cdp._S393_PAGE_URL["url"]
        cdp._S393_PAGE_URL["url"] = "http://192.168.5.5"
        try:
            _s393_approval("get_page_markdown", {}, _settings(), page_url=None)
        finally:
            cdp._S393_PAGE_URL["url"] = tok
        assert seen["page_url"] == "http://192.168.5.5"

    def test_end_to_end_redirect_triggers(self, monkeypatch):
        # 复现事故链：陈旧跟踪=公网，活动标签实时=私网 → 送审（origin 用实时值）
        orig = _patch_pages([{"index": 0, "id": 7, "url": "http://127.0.0.1:7860", "active": True}])
        seen = self._capture(monkeypatch)
        tok = cdp._S393_PAGE_URL["url"]
        cdp._S393_PAGE_URL["url"] = "https://pub.example"
        try:
            live = asyncio.run(cdp.s393_live_page_url())
            _s393_approval("get_page_markdown", {}, _settings(), page_url=live)
        finally:
            cdp._S393_PAGE_URL["url"] = tok
            cdp.call_vue_method = orig
        assert seen["page_url"] == "http://127.0.0.1:7860"  # 实时私网，非陈旧公网


class TestWiringPins:
    def _read(self, *p):
        return open(os.path.join(_ROOT, *p), encoding="utf-8").read()

    def test_precheck_and_dispatch_resolve_live(self):
        se = self._read("py", "stream_engine.py")
        assert "s393_live_page_url" in se and "s393_needs_page" in se
        th = self._read("py", "tool_hooks.py")
        assert "s393_live_page_url" in th  # dispatch 前解析（与 precheck 同源）
