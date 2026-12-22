# -*- coding: utf-8 -*-
"""S368 pins: [ToolCall] 后端日志——归因紧凑版恢复 INFO + toolCallLogFull 全量开关。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # site-packages py.py shim 让位给仓库包

from py.stream_gen_helpers import toolcall_log_preview  # noqa: E402


def _read(*p):
    return (_ROOT.joinpath(*p)).read_text(encoding="utf-8")


class TestPreview:
    def test_truncated_by_default(self):
        assert toolcall_log_preview("x" * 500, False) == "x" * 200

    def test_full_when_on(self):
        assert toolcall_log_preview("y" * 500, True) == "y" * 500

    def test_none_and_empty(self):
        assert toolcall_log_preview(None, False) == ""
        assert toolcall_log_preview("", True) == ""


class TestWiringPins:
    def test_both_engines_same_format(self):
        se = _read("py", "stream_engine.py")
        ce = _read("py", "complete_engine.py")
        for s in (se, ce):
            assert '"[ToolCall] #%d %s args=%s"' in s
            assert "toolcall_log_preview(" in s
            assert 'settings.get("toolCallLogFull")' in s
        # S345 的 debug 帧 dump 必须已消失
        assert "str(response_content)[:2000]" not in se

    def test_settings_key_three_places(self):
        assert '"toolCallLogFull": false' in _read("config", "settings_template.json")
        assert "toolCallLogFull: false" in _read("static", "js", "settings_schema.js")
        page = _read("static", "templates", "page_toolkit.html")
        assert "settings.toolCallLogFull" in page and "autoSaveSettings" in page

    def test_i18n_keys(self):
        for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
            s = _read(*loc.split("/"))
            for k in ("toolCallLogTitle", "toolCallLogFull", "toolCallLogFullHint"):
                assert "'%s'" % k in s, (loc, k)

    def test_ratchet_headroom(self):
        for rel, budget in (("py/stream_engine.py", 1818), ("py/complete_engine.py", 1095)):  # S390: 桌面截图入注入管道 +2 随 m3；S398: 单点绑定 helper + web 搜索恒追加（1010→1030）；S399: 非流式 drain helper（1030→1040）；S403: 循环内空响应/泄漏加固 helper（1040→1070）；S405: cowork 两引擎对齐 helper（1070→1095）；S419b: 图像魔数注记按声明集门控 CDP 具名（1799→1803）；S422c: 审批预检外移 helper 解析活动标签实时 URL（1803→1818）
            actual = len((_ROOT / rel).read_text(encoding="utf-8-sig").splitlines())
            assert actual <= budget, (rel, actual, budget)
