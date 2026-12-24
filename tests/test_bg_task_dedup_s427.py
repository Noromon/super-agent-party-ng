# -*- coding: utf-8 -*-
"""S427：后台移交台账——按被监视 pid 去重 + pid 级唤醒抑制（多任务安全）。

核心不变量：
- 去重键=同 conv + 被监视 pid 集合**相等**（交集≠合并，避免误合不同任务）；无 pid 票不去重。
- 唤醒抑制只按 pid 集合判定，**绝不按会话**：同会话多个不同任务各自唤醒，互不吞。
"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import bg_task_ledger as ledger  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    ledger._TICKETS.clear()
    ledger._pm_exit_queue.clear()
    ledger._RECENT_CLOSED.clear()
    monkeypatch.setattr(ledger, "_save", lambda: None)
    monkeypatch.setattr(ledger, "_emit", lambda kind, t, msg: None)

    async def _hb0():
        return 0

    monkeypatch.setattr(ledger, "_heartbeat_minutes", _hb0)
    yield
    ledger._TICKETS.clear()
    ledger._RECENT_CLOSED.clear()
    ledger._WAKE_HANDLERS.pop("testplat", None)


def _mk(conv="cX", **kw):
    kw.setdefault("platform", "testplat")
    kw.setdefault("peer_id", "peerX")
    kw.setdefault("conv", conv)
    kw.setdefault("label", "任务")
    kw.setdefault("wake_after_seconds", 7200)
    r = asyncio.run(ledger.create_ticket(**kw))
    return r  # (ticket|None, msg)


# ---------------- 去重（pid 集合相等） ----------------

def test_same_pid_rehandoff_merges_reusing_id():
    t1, _ = _mk(conv="m1", label="评测 975/1200", os_pids=[111])
    assert t1 is not None
    t2, msg = _mk(conv="m1", label="评测 1144/1200", os_pids=[111])
    assert t2["id"] == t1["id"]              # 复用原票
    assert "并入" in msg
    assert len(ledger.list_tickets(conv="m1")) == 1   # 未新建
    assert t1["label"] == "评测 1144/1200"            # 字段已刷新


def test_pid_order_insensitive_merge():
    t1, _ = _mk(conv="m2", os_pids=[111, 222])
    t2, _ = _mk(conv="m2", os_pids=[222, 111])
    assert t1["id"] == t2["id"]
    assert len(ledger.list_tickets(conv="m2")) == 1


def test_intersection_not_equal_does_not_merge():
    t1, _ = _mk(conv="m3", label="A", os_pids=[111])
    t2, _ = _mk(conv="m3", label="B", os_pids=[111, 222])
    assert t1["id"] != t2["id"]
    assert len(ledger.list_tickets(conv="m3")) == 2    # 不同任务不误合


def test_different_pid_not_merged_same_conv():
    _mk(conv="m4", os_pids=[111])
    _mk(conv="m4", os_pids=[222])
    assert len(ledger.list_tickets(conv="m4")) == 2


def test_no_pid_tickets_not_deduped():
    _mk(conv="m5", label="心跳A", repeat_wake_minutes=5)
    _mk(conv="m5", label="心跳B", repeat_wake_minutes=5)
    assert len(ledger.list_tickets(conv="m5")) == 2    # 无 pid 票各自保留


def test_other_conv_same_pid_not_merged():
    _mk(conv="cA", os_pids=[111])
    t_b, _ = _mk(conv="cB", os_pids=[111])
    assert len(ledger.list_tickets(conv="cA")) == 1
    assert len(ledger.list_tickets(conv="cB")) == 1    # 跨会话同 pid 各自保留


# ---------------- 多任务安全：不同 pid 各自唤醒（绝不按会话合并） ----------------

def test_two_distinct_pids_both_wake(monkeypatch):
    fired = []

    async def handler(tick, wake_text):
        fired.append(tick["id"])
        return True

    ledger.register_wake_handler("testplat", handler)
    monkeypatch.setattr(ledger, "_pid_alive", lambda p: False)
    monkeypatch.setattr(ledger, "_pm_find", lambda p: {"status": "exited(0)"})
    monkeypatch.setattr(ledger, "_tail_log", lambda ent, n=30: "")
    t1, _ = _mk(conv="multi", label="任务A", os_pids=[111])
    t2, _ = _mk(conv="multi", label="任务B", os_pids=[222])
    asyncio.run(ledger._tick())
    assert set(fired) == {t1["id"], t2["id"]}          # 两个不同任务都醒，不被会话级吞掉


# ---------------- pid 级唤醒抑制（wake-after-close），只抑同进程 ----------------

def test_close_suppresses_auto_wake_for_same_pid():
    fired = []

    async def handler(tick, wake_text):
        fired.append(tick["id"])
        return True

    ledger.register_wake_handler("testplat", handler)
    t, _ = _mk(conv="sup", label="评测", os_pids=[111])
    ledger.close_ticket(t["id"])                       # agent 主动关闭→记近期关闭
    # 模拟竞态：框架仍持旧票 dict 尝试自动唤醒同进程 → 应被抑制
    out = asyncio.run(ledger._fire_wake(t, "进程退出", manual=False))
    assert "跳过" in out and fired == []
    # 手动唤醒绕过抑制
    asyncio.run(ledger._fire_wake(t, "手动唤醒", manual=True))
    assert fired == [t["id"]]


def test_rehandoff_clears_suppression_then_auto_wake_fires():
    fired = []

    async def handler(tick, wake_text):
        fired.append(tick["id"])
        return True

    ledger.register_wake_handler("testplat", handler)
    t1, _ = _mk(conv="sup2", os_pids=[111])
    ledger.close_ticket(t1["id"])                      # 记抑制
    t2, _ = _mk(conv="sup2", os_pids=[111])            # 重新登记同 pid → 清抑制、新建
    assert t1["id"] != t2["id"]
    asyncio.run(ledger._fire_wake(t2, "进程退出", manual=False))
    assert fired == [t2["id"]]                          # 新票退出唤醒不被旧抑制误杀


def test_suppression_is_pid_scoped_other_task_unaffected():
    fired = []

    async def handler(tick, wake_text):
        fired.append(tick["id"])
        return True

    ledger.register_wake_handler("testplat", handler)
    ta, _ = _mk(conv="mix", label="A", os_pids=[111])
    tb, _ = _mk(conv="mix", label="B", os_pids=[222])
    ledger.close_ticket(ta["id"])                      # 只关 A
    asyncio.run(ledger._fire_wake(ta, "进程退出", manual=False))   # A 被抑
    asyncio.run(ledger._fire_wake(tb, "进程退出", manual=False))   # B 不受影响
    assert fired == [tb["id"]]
