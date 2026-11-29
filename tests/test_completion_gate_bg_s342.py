# -*- coding: utf-8 -*-
"""S342：完成闸门×后台移交——在途票据=合法移交收尾态，结构放行（仿 S194 ask_hit）。

修复的事故形态：agent bg_handoff 登记后收尾，todo 保持 pending（按设计唤醒后
才闭环）→ 完成闸门连打回 2 轮，重复吐收尾摘要。
"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import stream_prep  # noqa: E402


@pytest.fixture(autouse=True)
def _pending_todo(monkeypatch):
    import py.cli_tool as ct

    async def fake():
        return [{"id": "67", "status": "pending", "content": "D线收敛"}]

    monkeypatch.setattr(ct, "read_todo_snapshot", fake)


_ST = {"turn_used_todo": True}


def test_block_without_tickets(monkeypatch):
    from py import bg_task_ledger, engine_gate
    monkeypatch.setattr(engine_gate, "current_tree", lambda: "im:xmpp:a@b")
    monkeypatch.setattr(bg_task_ledger, "list_tickets", lambda conv=None: [])
    act, payload = asyncio.run(stream_prep._stream_gate_check(dict(_ST), ["tool"]))
    assert act == "block" and "完成闸门 1/2" in payload


def test_pass_with_inflight_ticket(monkeypatch):
    from py import bg_task_ledger, engine_gate
    monkeypatch.setattr(engine_gate, "current_tree", lambda: "im:xmpp:a@b")
    monkeypatch.setattr(bg_task_ledger, "list_tickets",
                        lambda conv=None: [{"id": "bg-x"}] if conv == "im:xmpp:a@b" else [])
    act, payload = asyncio.run(stream_prep._stream_gate_check(dict(_ST), ["tool"]))
    assert act == "pass" and payload is None


def test_no_tree_does_not_crash(monkeypatch):
    from py import bg_task_ledger, engine_gate
    monkeypatch.setattr(engine_gate, "current_tree", lambda: None)
    monkeypatch.setattr(bg_task_ledger, "list_tickets",
                        lambda conv=None: pytest.fail("无树不应查票"))
    act, payload = asyncio.run(stream_prep._stream_gate_check(dict(_ST), ["tool"]))
    assert act == "block"  # 无树=按无票常规走闸门


def test_ledger_boom_degrades_to_normal_gate(monkeypatch):
    from py import bg_task_ledger, engine_gate
    monkeypatch.setattr(engine_gate, "current_tree", lambda: "c1")

    def boom(conv=None):
        raise RuntimeError("ledger gone")

    monkeypatch.setattr(bg_task_ledger, "list_tickets", boom)
    act, payload = asyncio.run(stream_prep._stream_gate_check(dict(_ST), ["tool"]))
    assert act == "block"  # 台账异常不吞闸门职责


def test_exhaust_semantics_intact(monkeypatch):
    from py import bg_task_ledger, engine_gate
    monkeypatch.setattr(engine_gate, "current_tree", lambda: "c1")
    monkeypatch.setattr(bg_task_ledger, "list_tickets", lambda conv=None: [])
    st = {"turn_used_todo": True, "gate_retries": stream_prep.GATE_MAX}
    act, payload = asyncio.run(stream_prep._stream_gate_check(st, ["tool"]))
    assert act == "exhaust" and payload[0]["id"] == "67"
