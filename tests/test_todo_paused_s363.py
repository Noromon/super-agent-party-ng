# -*- coding: utf-8 -*-
"""S363：todo paused 状态——用户叫停后的合法收尾态。

事故形态：用户说"暂停"后模型无合法表达（状态机只有 pending/done），完成闸门
与全套高压文案逼它继续干 → 拮抗/偷写未声明状态=未知行为。本批：pause/resume
动作正式化；闸门拦截面刻意不含 paused（_todo_open_items 只认 pending/
in_progress）；schema/回显/digest/前端图标全链路对齐三分口径。
"""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

import py.cli_tool as ct  # noqa: E402


@pytest.fixture
def ws(monkeypatch, tmp_path):
    async def fake_cwd():
        return str(tmp_path)
    monkeypatch.setattr(ct, "_get_current_cwd", fake_cwd)
    return tmp_path


def _run(coro):
    return asyncio.run(coro)


def _todos(ws):
    f = ws / ".agent" / "ai_todos.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


class TestPauseResumeMachine:
    def test_pause_sets_fields_and_note(self, ws):
        _run(ct.todo_write_tool_local("create", content="步骤A"))
        out = _run(ct.todo_write_tool_local("pause", id="1", note="用户叫停等我确认"))
        assert "paused" in out and "do NOT block" in out
        t = _todos(ws)[0]
        assert t["status"] == "paused" and t.get("pause_note") == "用户叫停等我确认"
        assert t.get("paused_at") and t.get("completed_at") is None

    def test_pause_idempotent(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        _run(ct.todo_write_tool_local("pause", id="1"))
        out = _run(ct.todo_write_tool_local("pause", id="1"))
        assert "already paused" in out
        assert _todos(ws)[0]["status"] == "paused"

    def test_pause_done_item_allowed_self_heal(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        _run(ct.todo_write_tool_local("complete", id="1"))
        _run(ct.todo_write_tool_local("pause", id="1"))
        t = _todos(ws)[0]
        assert t["status"] == "paused" and t.get("completed_at") is None

    def test_resume_back_to_pending_and_clears(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        _run(ct.todo_write_tool_local("pause", id="1", note="n"))
        out = _run(ct.todo_write_tool_local("resume", id="1"))
        assert "resumed as pending" in out
        t = _todos(ws)[0]
        assert t["status"] == "pending" and "paused_at" not in t and "pause_note" not in t

    def test_resume_non_paused_noop(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        out = _run(ct.todo_write_tool_local("resume", id="1"))
        assert "not paused" in out and _todos(ws)[0]["status"] == "pending"

    def test_toggle_on_paused_resumes(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        _run(ct.todo_write_tool_local("pause", id="1", note="n"))
        out = _run(ct.todo_write_tool_local("toggle", id="1"))
        assert "resumed as pending (was paused)" in out
        t = _todos(ws)[0]
        assert t["status"] == "pending" and "paused_at" not in t

    def test_update_status_paused(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        _run(ct.todo_write_tool_local("update", id="1", status="paused", note="x"))
        assert _todos(ws)[0]["status"] == "paused"
        _run(ct.todo_write_tool_local("update", id="1", status="pending"))
        t = _todos(ws)[0]
        assert t["status"] == "pending" and "paused_at" not in t

    def test_errors_and_unknown_action_hint(self, ws):
        assert "requires 'id'" in _run(ct.todo_write_tool_local("pause"))
        assert "does not exist" in _run(ct.todo_write_tool_local("pause", id="42"))
        assert "does not exist" in _run(ct.todo_write_tool_local("resume", id="42"))
        assert "pause, resume" in _run(ct.todo_write_tool_local("frobnicate", id="1"))


class TestListThreeWay:
    def _seed(self, ws):
        _run(ct.todo_write_tool_local("create", content="A"))
        _run(ct.todo_write_tool_local("create", content="B"))
        _run(ct.todo_write_tool_local("create", content="C"))
        _run(ct.todo_write_tool_local("complete", id="3"))

    def test_mixed_head_counts(self, ws):
        self._seed(ws)
        _run(ct.todo_write_tool_local("pause", id="2"))
        out = _run(ct.todo_write_tool_local("list"))
        assert "1 open / 1 paused / 1 done" in out
        assert "work the first open item NOW" in out
        assert "⏸️" in out and "PAUSED" in out

    def test_all_paused_invites_clean_wrapup(self, ws):
        self._seed(ws)
        _run(ct.todo_write_tool_local("pause", id="1"))
        _run(ct.todo_write_tool_local("pause", id="2"))
        out = _run(ct.todo_write_tool_local("list"))
        assert "2 paused / 1 done" in out
        assert "wrap up" in out and "resume" in out

    def test_snapshot_line_shows_paused(self, ws):
        self._seed(ws)
        _run(ct.todo_write_tool_local("pause", id="2"))
        line = ct.format_todo_snapshot_line(_todos(ws))
        assert "#2[paused]" in line


class TestGateExemption:
    @pytest.fixture(autouse=True)
    def _no_live_procs(self, monkeypatch):
        from py import stream_prep
        monkeypatch.setattr(stream_prep, "_gate_live_processes", lambda: [])

    def _gate(self, todos, st=None):
        from py import stream_prep
        import py.cli_tool as _ct

        async def fake():
            return todos
        monkeypatch_mod = _ct
        orig = getattr(monkeypatch_mod, "read_todo_snapshot")
        monkeypatch_mod.read_todo_snapshot = fake
        try:
            return _run(stream_prep._stream_gate_check(
                st or {"turn_used_todo": True}, ["tool"]))
        finally:
            monkeypatch_mod.read_todo_snapshot = orig

    def test_open_items_excludes_paused(self):
        from py.stream_prep import _todo_open_items
        todos = [{"id": "1", "status": "pending"}, {"id": "2", "status": "paused"},
                 {"id": "3", "status": "in_progress"}, {"id": "4", "status": "done"},
                 "junk"]
        assert [t["id"] for t in _todo_open_items(todos)] == ["1", "3"]

    def test_all_paused_passes(self):
        act, payload = self._gate([{"id": "1", "status": "paused"},
                                   {"id": "2", "status": "done"}])
        assert act == "pass" and payload is None

    def test_mixed_blocks_listing_only_pending(self):
        act, payload = self._gate([{"id": "1", "status": "pending"},
                                   {"id": "2", "status": "paused"}])
        assert act == "block"
        assert "#1[pending]" in payload and "#2" not in payload
        assert "pause" in payload  # S363 出口句

    def test_gate_note_contains_pause_exit(self):
        from py.stream_prep import _gate_note_text
        txt = _gate_note_text([{"id": "1", "status": "pending"}], 1)
        assert "pause" in txt and "paused 不阻塞收尾" in txt


class TestDigestInjection:
    def test_paused_icon_count_and_tail(self, monkeypatch):
        from py import prompt_builders as pb

        async def fake_todos(cwd):
            return [{"id": "1", "content": "A", "status": "paused",
                     "priority": "medium", "created_at": "2026-01-01"},
                    {"id": "2", "content": "B", "status": "done",
                     "priority": "low", "created_at": "2026-01-02"}]
        monkeypatch.setattr(pb, "read_todos_local", fake_todos)
        req = SimpleNamespace(messages=[{"role": "system", "content": "s"}])
        _run(pb._append_todos_context(req, "cwd"))
        blob = "\n".join(str(m.get("content") or "") for m in req.messages)
        assert "⏸️" in blob
        assert "不阻塞收尾" in blob  # 全 paused 尾行
        assert "共有 1 个未完成" not in blob  # paused 不计入未完成

    def test_mixed_counts_only_open(self, monkeypatch):
        from py import prompt_builders as pb

        async def fake_todos(cwd):
            return [{"id": "1", "content": "A", "status": "pending",
                     "priority": "medium", "created_at": "2026-01-01"},
                    {"id": "2", "content": "B", "status": "paused",
                     "priority": "medium", "created_at": "2026-01-02"}]
        monkeypatch.setattr(pb, "read_todos_local", fake_todos)
        req = SimpleNamespace(messages=[{"role": "system", "content": "s"}])
        _run(pb._append_todos_context(req, "cwd"))
        blob = "\n".join(str(m.get("content") or "") for m in req.messages)
        assert "共有 1 个未完成任务" in blob


class TestSchemaAndWiringPins:
    def test_both_registries_declared(self):
        for reg, key in ((ct.TOOLS_REGISTRY, "todo_write"),
                         (ct.LOCAL_TOOLS_REGISTRY, "todo_write_local")):
            props = reg[key]["function"]["parameters"]["properties"]
            assert "pause" in props["action"]["enum"], key
            assert "resume" in props["action"]["enum"], key
            assert "paused" in props["status"]["enum"], key
            assert "note" in props, key
            assert "pause" in reg[key]["function"]["description"], key

    def test_wsl_alias_follows(self):
        assert (ct.WSL_TOOLS_REGISTRY["todo_write_wsl"]
                is ct.LOCAL_TOOLS_REGISTRY["todo_write_local"])

    def test_agent_prompt_contracts(self):
        src = (_ROOT / "py" / "agent_prompt.py").read_text(encoding="utf-8")
        assert "paused only on the user's explicit pause instruction" in src
        assert "mark affected todo items paused" in src

    def test_frontend_icon(self):
        src = (_ROOT / "static" / "templates" / "page_home.html").read_text(
            encoding="utf-8")
        assert src.count("item.status === 'paused' ? '⏸️' : '⏳'") == 2
