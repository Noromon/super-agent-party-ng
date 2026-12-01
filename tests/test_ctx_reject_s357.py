# -*- coding: utf-8 -*-
"""S357（对齐 opencode）：reject 硬停 + 跨窗三档阶梯 + 恢复链刹车。

a) denied_text：无留言=任务级硬停文案（不得换工具绕行）；有留言=按批语调整。
b) engine_gate.tail_trim_overflow：L2 压缩失败后的第二档硬裁（保 system、
   丢最旧非 system、上限 35%）；stream_engine 接线 _ctx336_stage 两级阶梯。
c) 跨轮瞬断恢复累计 ≥3 次弃链（_st["_lr_rec"]，首轮+工具轮两 catch 点）。
"""
import asyncio  # noqa: F401  (留作扩展位)
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import engine_gate as eg  # noqa: E402
from py.approval_im import denied_text  # noqa: E402

SE_SRC = (_ROOT / "py" / "stream_engine.py").read_text(encoding="utf-8")
JS_SRC = (_ROOT / "static" / "js" / "methods" / "10_chat_stream.js").read_text(encoding="utf-8")


def _settings(win=45000, ratio=0.8):
    return {"contextManagement": {"enabled": True, "contextWindow": win,
                                  "compactRatio": ratio, "keepRecentDialog": 12}}


def _dialog(n, chars=4000):
    return [{"role": "user" if i % 2 == 0 else "assistant",
             "content": f"m{i} " + "x" * chars} for i in range(n)]


class TestDenyHardStop:
    def test_no_note_hard_stop(self):
        t = denied_text("shell_tool_local")
        assert "已停止" in t and "不要重试" in t and "绕行" in t

    def test_note_follows_guidance(self):
        t = denied_text("edit_file_tool_local", "先备份再动 config")
        assert "先备份再动 config" in t and "不要原样重试" in t
        assert "已停止" not in t  # 有留言=继续态，不是任务终止

    def test_web_deny_text_is_hard_stop(self):
        assert "当前任务视为已停止" in JS_SRC


class TestTailTrim:
    def test_trims_to_waterline_and_keeps_system(self):
        msgs = [{"role": "system", "content": "core rules"}] + _dialog(60)
        out = eg.tail_trim_overflow(msgs, _settings())
        assert out and out[0]["role"] == "system"
        assert len(out) < len(msgs)
        # 保留的是尾部（最后一条必须还在）
        assert out[-1] is msgs[-1]

    def test_too_few_no_trim(self):
        msgs = _dialog(4)
        assert eg.tail_trim_overflow(msgs, _settings()) is None

    def test_cap_35_percent(self):
        msgs = _dialog(100)  # 全裁意图下也最多丢 35%
        out = eg.tail_trim_overflow(msgs, _settings(win=1000, ratio=0.5))
        assert out is not None and len(out) >= 100 - 35


class TestLadderWiring:
    def test_stage_ladder_first_round(self):
        assert "_ctx336_stage" in SE_SRC
        assert "tail_trim_overflow(msg, settings)" in SE_SRC
        # 旧一次性 flag 不再作为门槛（升级成计数）
        assert 'not _st.get("_ctx336")' not in SE_SRC

    def test_recovery_brake_both_catches(self):
        assert SE_SRC.count('_st["_lr_rec"] = _rec336 + 1') == 2
        assert SE_SRC.count("_rec336 >= 3") == 4  # 每 catch 点 or 判定 + 弃链日志各一
