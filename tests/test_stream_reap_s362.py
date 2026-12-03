# -*- coding: utf-8 -*-
"""S362：流清道夫活性制 + 收割留收尾。

事故背景（通宵任务"没"）：旧 _stream_ttl_sweep 按 created_at 龄
> 21600s 一律强杀，把正在生成 10,574 tok 的活流当 stale cancel 且全程静默
（无收尾/无通知/无遗留交代）。本批：判据改"硬龄+持续静默"，工具执行期间
（tool_exec>0，含审批等待）一律豁免；收割必留收尾四件套（围栏/收尾帧/
通知中心/回收告警表→下一条消息模型主动交代）。
"""
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # site-packages py.py 遮蔽本地 py 包（S361a 同法）

from py import stream_relay as SR  # noqa: E402


@pytest.fixture
def arena(monkeypatch):
    streams, alerts = {}, {}
    monkeypatch.setattr(SR, "_active_streams", streams)
    monkeypatch.setattr(SR, "_REAP_ALERTS", alerts)
    emitted = []
    import py.notification_center as nc
    monkeypatch.setattr(nc, "emit",
                        lambda cat, msg, extra=None, level="info":
                        emitted.append({"cat": cat, "msg": msg, "extra": extra}) or {})
    yield streams, alerts, emitted


def _entry(age, last_act=None, done=False, cancelled=False, tool_exec=0,
           conv="conv-1", now=None, task=None):
    now = time.time() if now is None else now
    e = {"buffer": [], "done": done, "cancelled": cancelled, "error": None,
         "created_at": now - age, "consumer_count": 0, "task": task,
         "tool_exec": tool_exec, "_conv336": conv, "id": "sid"}
    if last_act is not None:
        e["last_activity"] = now - last_act
    return e


class TestSweepCriteria:
    def test_hard_age_but_active_survives(self, arena):
        streams, alerts, emitted = arena
        now = time.time()
        streams["s"] = _entry(30 * 3600, last_act=60, now=now)
        assert SR._stream_ttl_sweep(now=now) == []
        assert "s" in streams and not alerts and not emitted

    def test_hard_age_and_idle_reaped_with_finalize(self, arena):
        streams, alerts, emitted = arena
        now = time.time()
        e = _entry(6 * 3600 + 100, last_act=3600, now=now)
        streams["s"] = e
        assert SR._stream_ttl_sweep(now=now) == ["s"]
        assert "s" not in streams
        assert e["cancelled"] is True and e["done"] is True
        assert e["error"] == "idle-timeout-reaped"
        blob = "".join(e["buffer"])
        assert "回收" in blob and "data: [DONE]" in blob
        assert alerts["conv-1"]["reason"] == "idle-timeout-reaped"
        assert emitted and emitted[0]["cat"] == "error"

    def test_tool_exec_exempts_even_deeply_idle(self, arena):
        streams, alerts, emitted = arena
        now = time.time()
        streams["s"] = _entry(8 * 3600, last_act=2 * 3600, tool_exec=1, now=now)
        assert SR._stream_ttl_sweep(now=now) == []
        assert "s" in streams and not alerts

    def test_done_branch_unchanged_and_silent(self, arena):
        streams, alerts, emitted = arena
        now = time.time()
        e = _entry(1900, done=True, now=now)
        streams["s"] = e
        assert SR._stream_ttl_sweep(now=now) == ["s"]
        assert not e["buffer"] and not alerts and not emitted

    def test_user_cancelled_stream_no_final_note(self, arena):
        streams, alerts, emitted = arena
        now = time.time()
        e = _entry(7 * 3600, last_act=3600, cancelled=True, now=now)
        streams["s"] = e
        assert SR._stream_ttl_sweep(now=now) == ["s"]
        assert not e["buffer"] and not alerts

    def test_legacy_entry_without_fields_reaped(self, arena):
        streams, alerts, emitted = arena
        now = time.time()
        e = _entry(30 * 3600, now=now)
        e.pop("last_activity", None)
        e.pop("tool_exec")
        streams["s"] = e
        assert SR._stream_ttl_sweep(now=now) == ["s"]

    def test_task_cancelled_on_reap(self, arena):
        streams, alerts, emitted = arena

        class T:
            cancelled_flag = False

            def done(self):
                return False

            def cancel(self):
                self.cancelled_flag = True
        t = T()
        now = time.time()
        streams["s"] = _entry(30 * 3600, last_act=3600, now=now, task=t)
        assert SR._stream_ttl_sweep(now=now) == ["s"]
        assert t.cancelled_flag


class TestPopReapAlert:
    def test_consume_once(self, arena):
        streams, alerts, emitted = arena
        alerts["c1"] = {"reason": "r", "ts": 1.0, "sid": "x"}
        assert SR.pop_reap_alert("c1") == {"reason": "r", "ts": 1.0, "sid": "x"}
        assert SR.pop_reap_alert("c1") is None
        assert SR.pop_reap_alert("nope") is None


class TestToolExecExempt:
    def test_st_entry_counted_and_released(self):
        e = {"tool_exec": 0, "last_activity": 0.0}
        t0 = time.time()
        with SR.tool_exec_exempt({"_entry": e}):
            assert e["tool_exec"] == 1 and e["last_activity"] >= t0
        assert e["tool_exec"] == 0

    def test_exception_releases_count(self):
        e = {"tool_exec": 0}
        with pytest.raises(ValueError):
            with SR.tool_exec_exempt({"_entry": e}):
                raise ValueError("boom")
        assert e["tool_exec"] == 0

    def test_contextvar_fallback(self):
        e = {"tool_exec": 0}
        tok = SR._current_stream_entry.set(e)
        try:
            with SR.tool_exec_exempt(None):
                assert e["tool_exec"] == 1
        finally:
            SR._current_stream_entry.reset(tok)
        assert e["tool_exec"] == 0

    def test_no_entry_passthrough(self):
        tok = SR._current_stream_entry.set(None)
        try:
            with SR.tool_exec_exempt({}):
                pass
        finally:
            SR._current_stream_entry.reset(tok)

    def test_nested_counts(self):
        e = {"tool_exec": 0}
        with SR.tool_exec_exempt({"_entry": e}):
            with SR.tool_exec_exempt({"_entry": e}):
                assert e["tool_exec"] == 2
            assert e["tool_exec"] == 1
        assert e["tool_exec"] == 0


class TestReapAlertInjection:
    def _req(self):
        return SimpleNamespace(conversation_id="conv-9",
                               messages=[{"role": "system", "content": "s"},
                                         {"role": "user", "content": "继续"}])

    def test_injects_once(self, arena):
        from py.chat_endpoint_helpers import note_reap_alert
        streams, alerts, emitted = arena
        req = self._req()
        n0 = len(req.messages)
        note_reap_alert(req)
        assert len(req.messages) == n0  # 无告警=不注入
        SR._REAP_ALERTS["conv-9"] = {"reason": "idle-timeout-reaped",
                                     "ts": time.time(), "sid": "x"}
        note_reap_alert(req)
        assert len(req.messages) > n0
        blob = "\n".join(str(m.get("content") or "") for m in req.messages)
        assert "任务中断" in blob and "todo" in blob
        note_reap_alert(req)  # 消耗式：第二次不再注入

    def test_wrong_conv_untouched(self, arena):
        from py.chat_endpoint_helpers import note_reap_alert
        streams, alerts, emitted = arena
        req = self._req()
        SR._REAP_ALERTS["other-conv"] = {"reason": "r", "ts": 1.0, "sid": "x"}
        n0 = len(req.messages)
        note_reap_alert(req)
        assert len(req.messages) == n0
        assert "other-conv" in SR._REAP_ALERTS


class TestWiringPins:
    def test_entry_fields_created(self):
        src = open(_ROOT / "py/stream_response.py", encoding="utf-8-sig").read()
        assert '"last_activity": time.time()' in src
        assert '"tool_exec": 0' in src

    def test_producer_marks_activity_on_append(self):
        src = open(_ROOT / "py/stream_relay.py", encoding="utf-8-sig").read()
        assert 'entry["buffer"].append(sse_chunk)' in src
        assert 'entry["last_activity"] = time.time()  # S362' in src

    def test_tool_round_wrapped(self):
        src = open(_ROOT / "py/stream_engine.py", encoding="utf-8-sig").read()
        assert "with _tool_exec_exempt(_st):" in src

    def test_server_wired(self):
        src = open(_ROOT / "server.py", encoding="utf-8-sig").read()
        assert "_ceh.note_reap_alert(request)" in src
