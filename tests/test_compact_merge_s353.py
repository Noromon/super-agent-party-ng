# -*- coding: utf-8 -*-
"""S353（对齐 opencode checkpoint merge + due() 防连压）：
二次压缩不蒸发旧 checkpoint；L2 后增量不足不重摘；IM 写回任务源头保活。"""
import asyncio
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# Package-mode import of repo py/* (a third-party `py` shim can hijack `import py`).
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import context_manager as cm  # noqa: E402
from py.stream_prep import _run_context_pipeline  # noqa: E402


def _settings(window=4096, ratio=0.8):
    return {"contextManagement": {"enabled": True, "contextWindow": window,
                                  "compactRatio": ratio, "autoAgentCompact": True,
                                  "keepRecentTools": 8, "keepRecentDialog": 4,
                                  "toolOutputBudget": 120000},
            "reasoner": {"enabled": False}, "CLISettings": {}}


def _big_msgs():
    msgs = [{"role": "system", "content": "契约"}, {"role": "user", "content": "任务"}]
    for i in range(12):
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": f"t{i}", "type": "function",
                                     "function": {"name": "shell_tool_local",
                                                  "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"t{i}", "content": "w" * 4000})
    return msgs


def test_transcript_checkpoint_exempt_from_truncation():
    long_ck = cm.SUMMARY_HEADER + "\n" + ("路径与事实 " * 400) + "END_OF_CK"
    plain = "普通用户消息 " * 400
    out = cm._render_transcript([{"role": "user", "content": long_ck},
                                 {"role": "user", "content": plain}])
    assert "END_OF_CK" in out  # checkpoint 全文豁免
    assert 0 < out.count("普通用户消息") < plain.count("普通用户消息")  # 普通 user 仍截


def test_summary_prompt_has_merge_rule():
    assert "MERGE" in cm._agent_summary_prompt and "【对话摘要·已压缩】" in cm._agent_summary_prompt


def test_consecutive_compaction_suppressed(monkeypatch):
    # L2 压不回预算（tail 过大场景）：同轮后续边界不得每圈重摘
    req = SimpleNamespace(messages=_big_msgs(), conversation_id="s353")
    monkeypatch.setattr(cm, "detect_task_mode", lambda m: "agent")
    monkeypatch.setattr(cm, "prune_tool_results", lambda m, k, b: (m, 0))

    def _fc(tag, counter=None):
        async def fc(*a, **k):
            if counter is not None:
                counter["n"] += 1
            return {"messages": list(req.messages),  # 压不动（原样回）→ est 持续超预算
                    "summary": tag, "task_mode": "agent", "compacted_count": 3}
        return fc

    rs = {}
    monkeypatch.setattr(cm, "compact_messages", _fc("S1"))
    evt1 = asyncio.run(_run_context_pipeline(req, _settings(), None, "m", {}, None,
                                             None, boundary=True, round_state=rs))
    assert evt1 and "_last_l2" in rs
    # 第二次：消息无增量 → 防连压跳过
    evt2 = asyncio.run(_run_context_pipeline(req, _settings(), None, "m", {}, None,
                                             None, boundary=True, round_state=rs))
    assert evt2 is None
    # 大量新增后允许再压
    req.messages += _big_msgs()
    n = {"n": 0}
    monkeypatch.setattr(cm, "compact_messages", _fc("S2", n))
    evt3 = asyncio.run(_run_context_pipeline(req, _settings(), None, "m", {}, None,
                                             None, boundary=True, round_state=rs))
    assert evt3 and evt3["summary"] == "S2" and n["n"] == 1


def test_no_round_state_no_suppression(monkeypatch):
    # 手动/未接线通道不传 round_state → 不受防连压限（每次都按水位判）
    req = SimpleNamespace(messages=_big_msgs(), conversation_id="s353b")
    monkeypatch.setattr(cm, "detect_task_mode", lambda m: "agent")
    monkeypatch.setattr(cm, "prune_tool_results", lambda m, k, b: (m, 0))

    async def fc(*a, **k):
        return {"messages": list(req.messages), "summary": "S", "task_mode": "agent",
                "compacted_count": 3}
    monkeypatch.setattr(cm, "compact_messages", fc)
    for _ in range(2):
        evt = asyncio.run(_run_context_pipeline(req, _settings(), None, "m", {}, None,
                                                None, boundary=True))
        assert evt and evt["summary"] == "S"


def test_compact_memory_anchor_restored():
    from py.im_chain import compact_memory
    task = {"role": "user", "content": "原始任务：重构 X 并保持测试绿"}
    mem = [task] + [{"role": "assistant", "content": "z" * 8000} for _ in range(6)]
    out, _ = compact_memory(mem, "过程摘要", 1500)
    assert any(e is task or "原始任务" in str(e.get("content"))
               for e in out if not e.get("is_compact_summary"))
    # 保留尾已有真实 user → 不重复回补
    user_tail = {"role": "user", "content": "后续消息"}
    mem2 = [task] + [{"role": "assistant", "content": "z" * 8000} for _ in range(4)] + [user_tail]
    out2, _ = compact_memory(mem2, "摘要", 999999)
    assert sum(1 for e in out2 if e is task) == 1


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
