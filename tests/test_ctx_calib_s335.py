# -*- coding: utf-8 -*-
"""S335: usage 实测回灌校准——预算闸门不再被 ~12% 低估锁死。

事故：agent 长任务引擎实测 prompt=262031/窗口262144（余113 token），
框架 est=233469 仍判"预算内"（低估12.2%），L2 自动摘要永不触发，
completion 被物理窗口挤死，任务静默断。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import context_manager as cm_mod  # noqa: E402
from py.stream_prep import _apply_ctx_guardrail, _run_context_pipeline  # noqa: E402


@pytest.fixture(autouse=True)
def _iso_calib():
    cm_mod._reset_token_calibration()
    yield
    cm_mod._reset_token_calibration()


class TestCalibrationCore:
    def test_fallback_factor_without_samples(self):
        assert cm_mod.effective_token_factor() == pytest.approx(1.15)

    def test_ewm_converges_to_measured_ratio(self):
        k = 1.0
        for _ in range(12):
            k = cm_mod.update_token_calibration(1000, 1120)
        assert k == pytest.approx(1.12, abs=0.01)

    def test_only_upward_clamp_and_bounds(self):
        k = cm_mod.update_token_calibration(1000, 500)  # 低估了也不下修
        assert k >= 1.0
        k = cm_mod.update_token_calibration(1000, 99999)
        assert k <= 1.6
        assert cm_mod.update_token_calibration(0, 500) == k
        assert cm_mod.update_token_calibration(1000, None) == k

    def test_estimates(self):
        msgs = [{"role": "user", "content": "x" * 4000}]
        raw = cm_mod.estimate_tokens(msgs)
        assert cm_mod.estimate_tokens_calibrated(msgs) == int(raw * 1.15)
        cm_mod.update_token_calibration(raw, int(raw * 1.3))
        assert cm_mod.estimate_tokens_calibrated(msgs) == int(raw * cm_mod.effective_token_factor())


def _settings(window=262144, ratio=0.9):
    return {"contextManagement": {"enabled": True, "contextWindow": window,
                                  "compactRatio": ratio, "autoAgentCompact": True,
                                  "keepRecentTools": 8, "keepRecentDialog": 12,
                                  "toolOutputBudget": 120000},
            "reasoner": {"enabled": False}}


def _big_msgs(est_raw_target):
    """构造含大量旧 tool 结果（总量超 L1 预算可剪）+ 大块文本的消息史。"""
    msgs = [{"role": "user", "content": "开始任务"}]
    filler = "abcdefgh " * 100  # 900 chars ≈ 225 raw tok
    for i in range(60):
        msgs.append({"role": "assistant", "content": filler,
                     "tool_calls": [{"id": f"t{i}", "type": "function",
                                     "function": {"name": "shell_tool_local", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"t{i}", "content": filler * 11})
    need = est_raw_target - cm_mod.estimate_tokens(msgs)
    if need > 0:
        msgs.append({"role": "assistant", "content": "x" * (need * 4 + 100)})
    return msgs


class TestBudgetGatesCalibrated:
    def test_boundary_recheck_fires_in_calibration_blind_zone(self):
        # raw est ≤ budget 但 calibrated 超 → 校准后必须触发修剪（旧实现漏判）
        # S352：复查=_run_context_pipeline(boundary=True)（旧 _boundary_l1_recheck 并入）
        import asyncio
        msgs = _big_msgs(220000)
        assert cm_mod.estimate_tokens(msgs) < 235929
        req = SimpleNamespace(messages=msgs, conversation_id="s335")
        evt = asyncio.run(_run_context_pipeline(req, _settings(), None, "m", {}, None,
                                                None, boundary=True))
        assert evt is None  # L1 剪回预算，不到 L2
        # 兜底 1.15 下修剪后 calibrated est 回落
        assert cm_mod.estimate_tokens_calibrated(req.messages) <= 235929

    def test_guardrail_caps_with_calibrated_est(self):
        msgs = _big_msgs(220000)
        extra = {"max_tokens": 32768}
        out = _apply_ctx_guardrail(extra, msgs, _settings())
        est_cal = cm_mod.estimate_tokens_calibrated(msgs)
        assert out["max_tokens"] == max(512, 262144 - est_cal - 512)
        assert out["max_tokens"] < 32768

    def test_pipeline_l2_triggers_in_blind_zone(self, monkeypatch):
        # 核心：raw est ≤ budget 但 calibrated 超 → L1 后仍超 → agent → L2 摘要
        msgs = _big_msgs(230000)
        assert cm_mod.estimate_tokens(msgs) <= 235929
        req = SimpleNamespace(messages=msgs, conversation_id="s335")
        called = {}

        async def fake_compact(*a, **k):
            called["yes"] = True
            return {"messages": [{"role": "user", "content": "摘要"}],
                    "summary": "任务进展摘要", "compacted_count": 12, "task_mode": "agent"}

        monkeypatch.setattr(cm_mod, "compact_messages", fake_compact)
        monkeypatch.setattr(cm_mod, "detect_task_mode", lambda m: "agent")
        monkeypatch.setattr(cm_mod, "prune_tool_results",
                            lambda m, k, b: (m, 3))  # L1 压不回预算 → 必达 L2
        evt = asyncio.run(__import__("py.stream_prep", fromlist=["_run_context_pipeline"])
                          ._run_context_pipeline(req, _settings(), None, "m", {}, None, None))
        assert called.get("yes")
        assert evt and evt["type"] == "context_compact" and evt["reason"] == "auto"


class TestWiringPins:
    def _src(self, rel):
        return (_ROOT / rel).read_text(encoding="utf-8-sig")

    def test_usage_feedback_present(self):
        s = self._src("py/stream_engine.py")
        assert "update_token_calibration" in s and "calib_factor" in s

    def test_all_gates_use_calibrated(self):
        s = self._src("py/stream_prep.py")
        assert s.count("estimate_tokens_calibrated") >= 5
        assert "estimate_tokens_calibrated" in self._src("py/group_memory.py")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
