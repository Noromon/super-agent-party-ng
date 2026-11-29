# -*- coding: utf-8 -*-
"""S347：L2 压缩成果不蒸发 + /ctx 实时上下文查询。

事故：xmpp 轮 L2 压缩成功 → 提问卡挂起走早退分支跳过
_apply_compact_writeback → 下一轮 261k 全量重放再压一遍（白工循环）；
空回复早退同理。修复后挂起/空回复分支在持久化前落写回（compact_memory
保尾，半链条目在保留尾内）。/ctx 用与压缩管线同一把尺
（estimate_tokens_calibrated）实时报告重放预估/预算占用/L2 状态/在途流。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import interject, shortcut_commands  # noqa: E402
from py.im_chain import COMPACT_SUMMARY_PREFIX, compact_memory, finalize_entry  # noqa: E402
from py.shortcut_commands import parse_im_action, render_ctx_text  # noqa: E402


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), encoding="utf-8-sig") as f:
        return f.read()


_CS = {"enabled": True, "context_window": 10000, "compact_ratio": 0.5}  # budget 5000


# ---------------- A：早退分支写回（事故钉） ----------------

def test_early_exit_branches_apply_writeback():
    src = _read("py", "xmpp_client.py")
    # 挂起分支与空回复分支各一处：先落写回再持久化（早退不蒸发 L2 成果）
    assert src.count("S347：挂起早退不得蒸发本轮 L2 成果") == 1
    assert src.count("_had_evt = bool((res.get(\"compact_evt\") or {}).get(\"summary\"))") == 2
    assert src.count("await self._apply_compact_writeback(chat_jid, res)") >= 4  # 正常+挂起+空回复+resume


def test_compact_memory_keeps_fresh_tail_pair():
    # 挂起分支写回的正确性前提：刚落的半链条目必须在保留尾内
    big = [{"role": "user", "content": "旧话题" * 3000} for _ in range(6)]
    fresh = finalize_entry([{"role": "assistant", "content": "x",
                             "tool_calls": [{"id": "t1", "type": "function",
                                             "function": {"name": "f", "arguments": "{}"}}]},
                            {"role": "tool", "tool_call_id": "t1", "content": "ok"}], "")
    mem = big + [{"role": "user", "content": "新指令"}, fresh]
    out, dropped = compact_memory(mem, "早前摘要内容。", 1000)
    assert dropped > 0
    assert out[0].get("is_compact_summary") is True
    assert COMPACT_SUMMARY_PREFIX in out[0]["content"]
    assert out[-1] is fresh          # 半链条目原样保留在尾
    assert {"role": "user", "content": "新指令"} in out


# ---------------- B：/ctx 解析与渲染 ----------------

def test_parse_ctx_aliases():
    assert parse_im_action("/ctx") == "ctx"
    assert parse_im_action("/上下文") == "ctx"
    assert parse_im_action("/ctx 现在多大") == "ctx"


def test_render_over_budget():
    flat = [{"role": "user", "content": "哈" * 30000}, {"role": "tool", "content": "T" * 20000}]
    entries = [{"role": "user", "content": "u"},
               {"role": "assistant", "content": "a", "backend_content": [{"role": "tool"}]}]
    out = render_ctx_text(entries, flat, _CS,
                          running={"stream_id": "abcd1234ef", "queued": 2, "held": 1},
                          lang="zh", platform="xmpp", peer="k@l")
    assert "超预算" in out and "占用" in out
    assert "自动修剪(L1)+摘要压缩(L2)" in out
    assert "工具链 1" in out and "摘要头: 无" in out
    assert "abcd1234" in out and "排队插话 2" in out and "审批挂起消息: 1" in out


def test_render_headroom_and_disabled():
    out = render_ctx_text([], [{"role": "user", "content": "hi"}], _CS, lang="zh")
    assert "余量充足" in out and "在途" not in out
    off = render_ctx_text([], [], dict(_CS, enabled=False), lang="en")
    assert "disabled" in off


def test_render_summary_head_shown():
    entries = [{"role": "user", "content": "【对话摘要·已压缩】x", "is_compact_summary": True}]
    out = render_ctx_text(entries, [{"role": "user", "content": "x"}], _CS)
    assert "摘要头: 有" in out


def test_render_en_variant():
    flat = [{"role": "user", "content": "x" * 40000}]
    out = render_ctx_text([], flat, _CS, lang="en", platform="xmpp", peer="k@l")
    assert "over budget" in out and "Replay estimate" in out


# ---------------- interject.ctx_state ----------------

def test_ctx_state_live_and_stale():
    interject._IM_TARGETS[("xmpp", "p1")] = "sid-x"
    from py import stream_relay
    entry = {"done": False, "cancelled": False, "task": None,
             "_interjections": ["a", "b"]}
    stream_relay._active_streams["sid-x"] = entry
    st = interject.ctx_state("xmpp", "p1")
    assert st["stream_id"] == "sid-x" and st["queued"] == 2
    entry["done"] = True  # 尸体流
    st2 = interject.ctx_state("xmpp", "p1")
    assert st2["stream_id"] == "" and ("xmpp", "p1") not in interject._IM_TARGETS
    stream_relay._active_streams.pop("sid-x", None)


# ---------------- 接线钉 ----------------

def test_wiring():
    xm = _read("py", "xmpp_client.py")
    assert 'elif _act == "ctx"' in xm
    assert "build_im_ctx_text" in xm
    ids = {s["id"] for s in shortcut_commands.COMMAND_SPECS}
    assert "ctx" in ids
    assert "/ctx" in shortcut_commands.build_help_text("zh")
