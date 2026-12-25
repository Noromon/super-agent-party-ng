# -*- coding: utf-8 -*-
"""S428：收尾强制过目后台任务。

核心不变量：
- 本会话启动过后台进程（launch 时刻记账，**孤儿/进程已消失也算**）却无在途移交票据
  → 收尾时拦下，逼模型登记 bg_handoff 或显式 disown。
- 判定发生在 `if not tools_now` 短路之前：**无工具收尾轮（force_no_tools）不再静默漏过**
  （S428 事故根因 L2），无工具轮改为通知主人并放行。
- 开关 systemSettings.bgHandoffGuardHard：关=A（提醒一次后放行+通知），开=B（坚持收尾仍拦，
  必须登记/disown，受 GATE_MAX 兜底）。
"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import bg_task_ledger, engine_gate  # noqa: E402
from py import bg_task_tools as bt  # noqa: E402
from py import get_setting as pg  # noqa: E402
from py import stream_prep as sp  # noqa: E402

_TOOLS = [{"function": {"name": "shell_tool_local"}}]  # 任意非空=本轮绑定了工具
notified = []


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    engine_gate.bind_tree(None)
    bg_task_ledger._TICKETS.clear()
    bg_task_ledger._BG_LAUNCHED.clear()
    bg_task_ledger._RECENT_CLOSED.clear()
    monkeypatch.setattr(bg_task_ledger, "_save", lambda: None)
    monkeypatch.setattr(bg_task_ledger, "_emit", lambda *a, **k: None)
    notified.clear()
    monkeypatch.setattr(bg_task_ledger, "_notify_owner", lambda desc: notified.append(desc))
    yield
    engine_gate.bind_tree(None)
    bg_task_ledger._TICKETS.clear()
    bg_task_ledger._BG_LAUNCHED.clear()


def _settings(hard):
    async def _ls():
        return {"systemSettings": {"bgHandoffGuardHard": bool(hard)}}
    return _ls


def _guard(_st, tools_now):
    return asyncio.run(bg_task_ledger.review_before_close(_st, tools_now))


def _launch(conv="cX", pid=111):
    engine_gate.bind_tree(conv)
    bg_task_ledger.record_bg_launch(conv, pid)


# ---------------- 无后台启动 / 已被票据覆盖：不拦 ----------------

def test_no_launch_returns_none():
    engine_gate.bind_tree("cX")
    assert _guard({}, _TOOLS) is None


def test_ticket_covered_launch_not_blocked():
    _launch("cX", 111)
    asyncio.run(bg_task_ledger.create_ticket("xmpp", "peer", "cX", "评测", os_pids=[111]))
    assert bg_task_ledger.pending_unhandled_launches("cX") == []
    assert _guard({}, _TOOLS) is None


# ---------------- A 档（关=提醒一次后放行+通知） ----------------

def test_a_blocks_once_then_pass_and_notifies(monkeypatch):
    monkeypatch.setattr(pg, "load_settings", _settings(False))
    _launch("cX", 111)
    st = {}
    r1 = _guard(st, _TOOLS)
    assert r1[0] == "block" and "disown" in r1[1] and "bg_handoff" in r1[1]
    assert notified == []
    r2 = _guard(st, _TOOLS)
    assert r2 == ("pass", None)
    assert len(notified) == 1


# ---------------- B 档（开=坚持收尾仍拦，受 GATE_MAX 兜底） ----------------

def test_b_hard_blocks_until_exhaust_then_notifies(monkeypatch):
    monkeypatch.setattr(pg, "load_settings", _settings(True))
    _launch("cX", 111)
    st = {}
    acts = [_guard(st, _TOOLS)[0] for _ in range(bg_task_ledger._BG_GUARD_MAX)]
    assert acts == ["block"] * bg_task_ledger._BG_GUARD_MAX
    assert notified == []
    last = _guard(st, _TOOLS)
    assert last == ("pass", None)          # 第 GATE_MAX+1 次兜底放行
    assert len(notified) == 1


# ---------------- 显式 disown 放行 ----------------

def test_disown_clears_launch_then_no_block():
    _launch("cX", 111)
    out = asyncio.run(bt.bg_task_close_tool_local(task_id="disown"))
    assert "放行" in out
    assert bg_task_ledger.pending_unhandled_launches("cX") == []
    assert _guard({}, _TOOLS) is None


# ---------------- 孤儿进程（进程已不在 ProcessManager）仍拦（堵 L1） ----------------

def test_orphan_launch_still_blocks(monkeypatch):
    monkeypatch.setattr(pg, "load_settings", _settings(False))
    # 只记一笔启动，ProcessManager 里根本没有这个 pid —— 仍应拦下（不依赖存活探测）
    _launch("cX", 987654)
    assert _guard({}, _TOOLS)[0] == "block"


# ---------------- 堵 L2：无工具收尾轮不再静默漏过（经 _stream_gate_check 验证执行顺序） ----------------

def test_force_no_tools_round_notifies_owner_not_silent(monkeypatch):
    monkeypatch.setattr(pg, "load_settings", _settings(False))
    _launch("cX", 111)
    # tools_now=[]：旧逻辑会在第一行 `if not tools_now` 直接 return pass（静默）；
    # S428 后守卫先跑 → 通知主人并放行。
    act, payload = asyncio.run(sp._stream_gate_check({}, []))
    assert act == "pass" and payload is None
    assert len(notified) == 1


# ---------------- 空 task_id 仍走 close_ticket 返回「未找到」（不误触发 disown） ----------------

def test_empty_task_id_not_treated_as_disown():
    _launch("cX", 111)
    msg = asyncio.run(bt.bg_task_close_tool_local(task_id=""))
    assert "未找到" in msg
    # 启动记录未被清除（只有显式 disown 才清）
    assert bg_task_ledger.pending_unhandled_launches("cX") == [111]
