# -*- coding: utf-8 -*-
"""S345：日记触发守卫 + 完成闸门进程-票据核查。

事故侧写：马拉松会话刚收尾，日记轮即携 550 条历史惯性触发并被夺舍。
防线：①触发前要求会话空闲满 idleDelayMinutes（agent_activity 时间戳）；
②收尾时存在存活后台进程且无在途移交票据 → 打回一次，坚持则放行+通知卡。
"""
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s345g"))

from py import agent_activity  # noqa: E402
from py import engine_gate as _eg  # noqa: E402
from py.stream_prep import _stream_gate_check  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


# ---------------- 空闲时间戳 ----------------

def test_last_activity_ts_tracks_begin_end():
    t0 = agent_activity.last_activity_ts()
    assert t0 > 0
    agent_activity.begin()
    assert agent_activity.last_activity_ts() >= t0
    agent_activity.end()
    assert agent_activity.in_flight() == 0


def test_diary_idle_delay_wired():
    de = _read("py", "diary_engine.py")
    assert "idleDelayMinutes" in de
    assert "last_activity_ts()" in de
    assert "from py.agent_activity import is_agent_busy, last_activity_ts" in de


# ---------------- 闸门进程-票据核查 ----------------

def _run_gate(monkeypatch, live, tickets, st):
    import py.bg_task_ledger as _bl
    import py.cli_tool as _cli
    import py.notification_center as _nc
    emitted = []
    monkeypatch.setattr("py.stream_prep._gate_live_processes", lambda: live)
    monkeypatch.setattr(_eg, "current_tree", lambda: "conv-x")
    monkeypatch.setattr(_bl, "list_tickets", lambda conv=None: list(tickets))
    monkeypatch.setattr(_nc, "emit",
                        lambda *a, **k: emitted.append((a, k)) or {"id": "n1"})

    async def _empty_todo():
        return []

    monkeypatch.setattr(_cli, "read_todo_snapshot", _empty_todo)
    verdict, payload = asyncio.run(_stream_gate_check(st, [{"type": "function"}]))
    return verdict, payload, emitted


def test_gate_blocks_once_then_passes_with_notice(monkeypatch):
    live = [(4321, "python crawler.py")]
    st = {}
    v1, p1, e1 = _run_gate(monkeypatch, live, [], st)
    assert v1 == "block" and "crawler.py" in p1 and st.get("proc_gate_hit")
    assert not e1
    v2, p2, e2 = _run_gate(monkeypatch, live, [], st)
    assert v2 == "pass" and len(e2) == 1
    assert e2[0][0][0] == "system" and "crawler.py" in e2[0][0][1]
    assert e2[0][1].get("level") == "warn"


def test_gate_passes_with_ticket(monkeypatch):
    st = {}
    v, p, e = _run_gate(monkeypatch, [(1, "svc")], [{"id": "bg-1"}], st)
    # 有票据=合法移交态：不打回也不发通知
    assert v == "pass" and not e and "proc_gate_hit" not in st


def test_gate_no_processes_skips_check(monkeypatch):
    st = {}
    v, p, e = _run_gate(monkeypatch, [], [], st)
    assert v == "pass" and not e and "proc_gate_hit" not in st
