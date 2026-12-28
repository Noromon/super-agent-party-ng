# -*- coding: utf-8 -*-
"""S445：L1 裁剪目标水位 + 连续触发/裁不到目标 → 强制 L2。

管线全 stub（estimate/prune/compact/mode 经 py.context_manager 属性猴补），
streak 账本用真实现（独立 conv key + reset 钩子）。
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s445c_")

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import context_manager as cm_mod  # noqa: E402
from py import stream_prep  # noqa: E402


def _settings(**cm):
    base = {"enabled": True, "contextWindow": 10000, "compactRatio": 0.8,
            "keepRecentTools": 8, "keepRecentDialog": 12, "toolOutputBudget": 1000,
            "autoAgentCompact": True, "pruneTargetRatio": 0, "l1StreakCompact": 0}
    base.update(cm)
    return {"contextManagement": base, "model": "m"}


class _Stubs:
    def __init__(self, monkeypatch, est_seq, prune_fn=None, mode="agent"):
        self.est = list(est_seq)
        self.prune_calls = []
        self.compact_calls = 0
        self._ret = None
        monkeypatch.setattr(cm_mod, "estimate_tokens_calibrated",
                            self._estimate)
        monkeypatch.setattr(cm_mod, "prune_tool_results",
                            prune_fn or self._prune_noop)
        monkeypatch.setattr(cm_mod, "detect_task_mode", lambda msgs: mode)
        monkeypatch.setattr(cm_mod, "compact_messages", self._compact)
        monkeypatch.setattr(stream_prep, "_write_context_state", lambda *a, **k: None)

    def _estimate(self, messages, tools=None, model=None):
        return self.est.pop(0) if self.est else 0

    def _prune_noop(self, messages, keep, budget):
        self.prune_calls.append(budget)
        return messages, 1

    async def _compact(self, client, model, messages, **kw):
        self.compact_calls += 1
        return self._ret

    def set_ret(self, v):
        self._ret = v


def _req(conv_id):
    return SimpleNamespace(messages=[{"role": "user", "content": "x" * 10}],
                           conversation_id=conv_id, is_quarantined=True)


def _run(req, settings):
    return asyncio.run(stream_prep._run_context_pipeline(
        req, settings, None, "m", None, None, tools=None, boundary=False, round_state=None))


class TestSettings:
    def test_defaults(self):
        cs = cm_mod.get_context_settings({})
        assert cs["prune_target_ratio"] == 0.6 and cs["l1_streak_compact"] == 0

    def test_explicit(self):
        cs = cm_mod.get_context_settings({"contextManagement": {
            "pruneTargetRatio": 0.45, "l1StreakCompact": 3}})
        assert cs["prune_target_ratio"] == 0.45 and cs["l1_streak_compact"] == 3


class TestStreakLedger:
    def setup_method(self):
        cm_mod.reset_l1_streaks()

    def test_increment_reset_clear(self):
        assert cm_mod.note_l1_trigger("k1", True) == 1
        assert cm_mod.note_l1_trigger("k1", True) == 2
        assert cm_mod.note_l1_trigger("k1", False) == 0
        assert cm_mod.note_l1_trigger("k1", True) == 1
        cm_mod.clear_l1_streak("k1")
        assert cm_mod.note_l1_trigger("k1", True) == 1

    def test_empty_key_noop(self):
        assert cm_mod.note_l1_trigger("", True) == 0


class TestPipeline:
    def setup_method(self):
        cm_mod.reset_l1_streaks()

    def test_deep_prune_to_target_no_l2(self, monkeypatch):
        # est 9000>budget8000 触发；首轮剪后 7000>target5000 深剪到 4000 → 不摘要
        s = _Stubs(monkeypatch, [9000, 7000, 4000])
        req = _req("cv-a")
        out = _run(req, _settings(pruneTargetRatio=0.5))
        assert out is None
        assert len(s.prune_calls) >= 2 and s.prune_calls[1] < s.prune_calls[0]

    def test_prune_short_forces_l2_despite_gates(self, monkeypatch):
        # 深剪触底 6500>target5000 → 短；mode=roleplay+auto 关 也强制摘要 reason=streak
        s = _Stubs(monkeypatch, [9000, 7000, 6500, 6500], mode="roleplay")
        s.set_ret({"messages": [{"role": "user", "content": "sum"}],
                   "summary": "S", "task_mode": "roleplay", "compacted_count": 3})
        out = _run(_req("cv-b"), _settings(pruneTargetRatio=0.5, l1StreakCompact=1,
                                           autoAgentCompact=False))
        assert out and out["reason"] == "streak" and s.compact_calls == 1
        assert "cv-b" not in cm_mod._L1_STREAK  # L2 成功清零

    def test_streak_reaches_n_forces_l2(self, monkeypatch):
        s = _Stubs(monkeypatch, [9000, 7000, 9000, 7000], mode="roleplay")
        s.set_ret({"messages": [], "summary": "S", "task_mode": "roleplay", "compacted_count": 1})
        st = _settings(l1StreakCompact=2, autoAgentCompact=False)
        assert _run(_req("cv-c"), st) is None          # streak=1，未达 2
        out = _run(_req("cv-c"), st)                    # streak=2 → 强制
        assert out and out["reason"] == "streak"
        assert cm_mod._L1_STREAK.get("cv-c") is None

    def test_clean_request_breaks_streak(self, monkeypatch):
        s = _Stubs(monkeypatch, [9000, 7000, 100, 9000, 7000], mode="roleplay")
        s.set_ret({"messages": [], "summary": "S", "task_mode": "roleplay", "compacted_count": 1})
        st = _settings(l1StreakCompact=2, autoAgentCompact=False)
        assert _run(_req("cv-d"), st) is None           # streak=1
        assert _run(_req("cv-d"), st) is None           # est 达标 → 清零
        out = _run(_req("cv-d"), st)                    # 重新起链 streak=1 < 2
        assert out is None and s.compact_calls == 0

    def test_normal_agent_auto_reason_unchanged(self, monkeypatch):
        # 无目标水位、无 streak 配置：旧行为（超预算 agent 自动摘要 reason=auto）
        s = _Stubs(monkeypatch, [9000, 9000], mode="agent")
        s.set_ret({"messages": [], "summary": "S", "task_mode": "agent", "compacted_count": 2})
        out = _run(_req("cv-e"), _settings())
        assert out and out["reason"] == "auto"

    def test_force_respects_last_l2_guard(self, monkeypatch):
        # 防连压保护对 force 同样生效（round_state 有近期 _last_l2）
        s = _Stubs(monkeypatch, [9000, 7000, 6500, 6500], mode="roleplay")
        s.set_ret({"messages": [], "summary": "S", "task_mode": "roleplay", "compacted_count": 1})
        req = _req("cv-f")
        out = asyncio.run(stream_prep._run_context_pipeline(
            req, _settings(pruneTargetRatio=0.5, l1StreakCompact=1, autoAgentCompact=False),
            None, "m", None, None, tools=None, boundary=False,
            round_state={"_last_l2": (len(req.messages), 9000)}))
        assert out is None and s.compact_calls == 0
