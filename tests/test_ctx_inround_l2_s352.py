# -*- coding: utf-8 -*-
"""S352（对齐 opencode 逐请求 compaction）：轮内工具循环每圈过完整 L1→L2 管线。

事故实证：入口 L2 压缩 437 条后同轮继续膨胀，
旧 S192 仅 L1 复查（可剪 0 条）→ est 229k→262k 无防线 → 护栏把
max_tokens 挤到 512 → 残次输出死循环刷屏，直至用户手动取消。
"""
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


def _pair(i, size=4000):
    return [{"role": "assistant", "content": "",
             "tool_calls": [{"id": f"t{i}", "type": "function",
                             "function": {"name": "shell_tool_local",
                                          "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"t{i}", "content": "q" * size}]


def _req(n_pairs):
    msgs = [{"role": "system", "content": "契约"}, {"role": "user", "content": "长跑任务开始"}]
    for i in range(n_pairs):
        msgs += _pair(i)
    return SimpleNamespace(messages=msgs, conversation_id="s352")


class _FakeLLM:
    """记录 transcript、按序返回摘要文本的假 client。"""

    def __init__(self, summaries):
        self._summaries = list(summaries)
        self.transcripts = []

    async def create(self, **kw):
        self.transcripts.append(kw["messages"][1]["content"])
        text = self._summaries.pop(0)
        msg = SimpleNamespace(content=text)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    @property
    def chat(self):
        return SimpleNamespace(completions=SimpleNamespace(create=self.create))


def test_inround_boundary_triggers_l2(monkeypatch):
    # 越预算+L1 剪不动 → 轮内边界也必须触发 L2（旧行为：只剪不摘，返回 0）
    req = _req(10)
    monkeypatch.setattr(cm, "detect_task_mode", lambda m: "agent")
    monkeypatch.setattr(cm, "prune_tool_results", lambda m, k, b: (m, 0))
    fake = _FakeLLM(["轮内摘要"])
    evt = asyncio.run(_run_context_pipeline(req, _settings(), fake, "m", {}, None,
                                            None, boundary=True))
    assert evt and evt["type"] == "context_compact" and evt["summary"] == "轮内摘要"


def test_second_l2_in_same_task_covers_prev_summary(monkeypatch):
    # 用户核心问题：同一次长任务 L2 一次后再次触线，还能正确压缩——
    # 第二次 L2 的 transcript 必须包含第一次摘要（旧内容不丢）
    req = _req(12)
    monkeypatch.setattr(cm, "detect_task_mode", lambda m: "agent")
    monkeypatch.setattr(cm, "prune_tool_results", lambda m, k, b: (m, 0))
    fake = _FakeLLM(["第一摘要S1TEXT", "第二摘要S2TEXT"])
    evt1 = asyncio.run(_run_context_pipeline(req, _settings(), fake, "m", {}, None,
                                             None, boundary=True))
    assert evt1 and "第一摘要S1TEXT" in evt1["summary"]
    # 压缩后消息=system+摘要头+尾；再膨胀（新增工具对）→ 第二次仍触发
    req.messages += _pair(900) * 6
    evt2 = asyncio.run(_run_context_pipeline(req, _settings(), fake, "m", {}, None,
                                             None, boundary=True))
    assert evt2 and evt2["summary"] == "第二摘要S2TEXT"
    assert "第一摘要S1TEXT" in fake.transcripts[1]  # 旧摘要进入第二次转写
    # 配对完整：结果中 orphan tool / 悬空 tool_calls 均为 0
    msgs = req.messages
    ids_have = {m.get("tool_call_id") for m in msgs if m.get("role") == "tool"}
    calls = [tc.get("id") for m in msgs for tc in (m.get("tool_calls") or [])]
    assert all(c in ids_have for c in calls)


def test_boundary_near_budget_visible_log(monkeypatch, caplog):
    # 消静默盲区：未越线但逼近（≥85%）也留 INFO（旧 recheck 剪 0 条全静默）
    import logging
    msgs = [{"role": "system", "content": "s"}, {"role": "user",
                                                "content": "x" * 20000}]  # est 介于 0.85b 与 b
    req = SimpleNamespace(messages=msgs, conversation_id="s352")
    est = cm.estimate_tokens_calibrated(msgs)
    b = int(4096 * 0.8)
    assert 0.85 * b <= est <= b, f"fixture est={est} not in [{0.85 * b:.0f},{b}]"
    with caplog.at_level(logging.INFO, logger="app"):
        evt = asyncio.run(_run_context_pipeline(req, _settings(), None, "m", {}, None,
                                                None, boundary=True))
    assert evt is None
    assert any("逼近预算" in r.message for r in caplog.records)


def test_compact_memory_replaces_prev_head():
    # S352 收紧：轮内多次写回不得双摘要头重放
    from py.im_chain import compact_memory
    mem = [{"role": "user", "is_compact_summary": True, "content": "旧摘要"}]
    mem += [{"role": "user", "content": "y" * 8000} for _ in range(5)]
    out, dropped = compact_memory(mem, "新摘要", 1000)
    heads = [e for e in out if e.get("is_compact_summary")]
    assert len(heads) == 1 and "新摘要" in heads[0]["content"]
    assert dropped >= 1
    # 仅旧头无尾+空摘要：不得丢头
    only_head = [{"role": "user", "is_compact_summary": True, "content": "唯一摘要"}]
    out2, d2 = compact_memory(only_head, "  ", 1)
    assert out2 == only_head and d2 == 0


class TestWiringPins:
    def _src(self, rel):
        return open(os.path.join(ROOT, rel), encoding="utf-8-sig").read()

    def test_all_agent_loops_run_pipeline_inround(self):
        # 流式与非流式轮内边界都必须有 boundary=True 的管线调用
        assert "boundary=True)" in self._src("py/stream_response.py")
        assert "boundary=True)" in self._src("py/complete_engine.py")

    def test_im_collector_takes_last_event(self):
        # IM 嗅探=覆盖式赋值：轮内多事件取最后（后摘要范围覆盖前摘要）
        s = self._src("py/xmpp_client.py")
        assert 'compact_evt = {"summary"' in s and "append" not in s.split("context_compact")[1][:200]

    def test_web_rebuild_is_wholesale(self):
        # 前端落账=整体重建（非追加）：同轮多事件按最新替换，天然幂等
        s = self._src("static/js/methods/12_context_todos.js")
        seg = s[s.find("applyContextCompact"):][:1400]
        assert "this.messages = rebuilt" in seg
