# -*- coding: utf-8 -*-
"""S354（对齐 opencode）：finish_reason=length 连续截断熔断 + 校准按模型分桶持久化。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# Package-mode import of repo py/* (a third-party `py` shim can hijack `import py`).
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import context_manager as cm  # noqa: E402
from py.stream_prep import length_streak_guard  # noqa: E402


@pytest.fixture(autouse=True)
def _iso_calib():
    cm._reset_token_calibration()
    yield
    cm._reset_token_calibration()


class TestLengthGuard:
    def test_hint_then_break_then_reset(self):
        st = {}
        assert length_streak_guard(st, "stop") == ""
        assert length_streak_guard(st, "length") == "hint"
        assert length_streak_guard(st, "length") == "break"
        assert st["_len_streak"] == 0  # break 后归零
        assert length_streak_guard(st, "length") == "hint"
        assert length_streak_guard(st, "tool_calls") == ""

    def test_wiring_pins(self):
        eng = open(os.path.join(ROOT, "py/stream_engine.py"), encoding="utf-8-sig").read()
        assert eng.count('_st["_round_fr"]') >= 2  # first/loop pass 均捕获
        sr = open(os.path.join(ROOT, "py/stream_response.py"), encoding="utf-8-sig").read()
        assert sr.count("length_streak_guard(_st") >= 2  # 首轮+轮内消费
        ce = open(os.path.join(ROOT, "py/complete_engine.py"), encoding="utf-8-sig").read()
        assert "length_streak_guard(ns_ctx" in ce  # _ns_length_guard helper 内


class TestCalibBuckets:
    def test_buckets_isolated(self):
        for _ in range(8):
            cm.update_token_calibration(1000, 1120, model="ModelA")
            cm.update_token_calibration(1000, 1400, model="ModelB")
        ka = cm.effective_token_factor("ModelA")
        kb = cm.effective_token_factor("ModelB")
        assert ka == pytest.approx(1.12, abs=0.02)
        assert kb == pytest.approx(1.4, abs=0.03)
        assert abs(ka - kb) > 0.2  # 互不污染
        # 无模型上下文 → 全局 EWM（介于两者之间的混合，仍非任一桶）
        kg = cm.effective_token_factor()
        assert min(ka, kb) - 0.05 <= kg <= max(ka, kb) + 0.05

    def test_persistence_reload(self):
        cm.update_token_calibration(1000, 1200, model="PersistMe")
        k_before = cm.effective_token_factor("PersistMe")
        # 模拟进程重启：清内存态 + 强制回读磁盘
        cm._CALIB["k"], cm._CALIB["samples"] = 1.0, 0
        cm._CALIB_BUCKETS.clear()
        cm._CALIB_LOADED = False
        assert cm.effective_token_factor("PersistMe") == k_before
        assert os.path.exists(cm._calib_file())

    def test_main_model_key(self):
        s = {"selectedProvider": "p2",
             "modelProviders": [{"id": "p1", "model": "x"}, {"id": "p2", "model": "deepseek-ocr"}]}
        assert cm.main_model_key(s) == "deepseek-ocr"
        assert cm.main_model_key({}) == ""
        assert cm.main_model_key(None) == ""

    def test_estimated_uses_bucket(self):
        cm.update_token_calibration(100, 160, model="Big")  # raw clamp 1.6
        msgs = [{"role": "user", "content": "x" * 4000}]
        raw = cm.estimate_tokens(msgs)
        assert cm.estimate_tokens_calibrated(msgs, model="Big") == int(raw * cm.effective_token_factor("Big"))
        assert cm.estimate_tokens_calibrated(msgs, model="Other") == int(raw * cm.effective_token_factor())
