# -*- coding: utf-8 -*-
"""S358a：动态信息块移尾（system 静态前缀稳定化，prefix-cache 友好）。

content_append('system') 全部拼进 messages[0]——好感度数值/待办清单/
cowork 任务进度每轮变化 ⇒ 整个 system 字节漂移 ⇒ provider 前缀缓存全灭。
修复=dynamicTail（默认开）把这些动态信息块并入会话尾 runtime_note 单条
user 消息（插最后一条 user 之前），格式硬规则留 system；L1233 无脑
+= 空格改幂等。
"""
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s358ag"))

from py import prompt_builders as pb  # noqa: E402


def _req(*msgs):
    base = [{"role": "system", "content": "STATIC-PERSONA"}]
    base.extend({"role": r, "content": c} for r, c in msgs)
    return SimpleNamespace(messages=base, is_app_bot=False, is_sub_agent=False)


def _note(request):
    for m in request.messages:
        if m.get("name") == "runtime_note":
            return m
    return None


def _tail(monkeypatch, value=True):
    monkeypatch.setattr(pb, "_srv_settings", lambda: {"systemSettings": {"dynamicTail": value}})


# ---------------- helper 语义 ----------------

def test_note_inserted_before_last_user():
    request = _req(("user", "旧问"), ("assistant", "旧答"), ("user", "当前问题"))
    pb.append_runtime_note(request, "DATA-A")
    msgs = request.messages
    note = _note(request)
    assert note is not None
    assert msgs.index(note) == len(msgs) - 2
    assert msgs[-1]["content"] == "当前问题"


def test_note_single_entry_merged():
    request = _req(("user", "q"),)
    pb.append_runtime_note(request, "A")
    pb.append_runtime_note(request, "B")
    notes = [m for m in request.messages if m.get("name") == "runtime_note"]
    assert len(notes) == 1
    assert notes[0]["content"] == "AB"


def test_note_appended_when_no_user():
    request = SimpleNamespace(messages=[{"role": "system", "content": "s"}])
    pb.append_runtime_note(request, "X")
    assert request.messages[-1]["name"] == "runtime_note"


def test_dynamic_block_switch_routes(monkeypatch):
    request = _req(("user", "q"))
    _tail(monkeypatch, True)
    pb.append_dynamic_block(request, "BLK")
    assert "BLK" not in request.messages[0]["content"]
    assert "BLK" in _note(request)["content"]

    request2 = _req(("user", "q"))
    _tail(monkeypatch, False)
    pb.append_dynamic_block(request2, "BLK2")
    assert "BLK2" in request2.messages[0]["content"]
    assert _note(request2) is None


def test_switch_default_on_and_error_on(monkeypatch):
    monkeypatch.setattr(pb, "_srv_settings", lambda: {"systemSettings": {}})
    assert pb.dynamic_tail_enabled() is True
    monkeypatch.setattr(pb, "_srv_settings",
                        lambda: {"systemSettings": {"dynamicTail": False}})
    assert pb.dynamic_tail_enabled() is False

    def _boom():
        raise RuntimeError("no srv")

    monkeypatch.setattr(pb, "_srv_settings", _boom)
    assert pb.dynamic_tail_enabled() is True


# ---------------- todos 迁移 ----------------

def test_todos_rule_stays_list_goes_tail(monkeypatch):
    _tail(monkeypatch, True)
    items = [{"id": "t1", "priority": "high", "status": "pending",
              "content": "写报告", "created_at": "1"}]
    monkeypatch.setattr(pb, "read_todos_local", _af(items))
    request = _req(("user", "继续"))
    asyncio.run(pb._append_todos_context(request, "cwd"))
    # S420a：_todo_rule 去具名（pre-bind 无 engine，local 引擎真名是 _local 变体）→ 用能力措辞
    assert "待办工具" in request.messages[0]["content"]
    assert "todo_write_tool" not in request.messages[0]["content"]
    assert "当前项目待办事项" not in request.messages[0]["content"]
    note = _note(request)
    assert note is not None and "写报告" in note["content"]
    assert "当前项目待办事项" in note["content"]


def test_todos_switch_off_legacy(monkeypatch):
    _tail(monkeypatch, False)
    items = [{"id": "t1", "priority": "high", "status": "pending",
              "content": "写报告", "created_at": "1"}]
    monkeypatch.setattr(pb, "read_todos_local", _af(items))
    request = _req(("user", "继续"))
    asyncio.run(pb._append_todos_context(request, "cwd"))
    assert "当前项目待办事项" in request.messages[0]["content"]
    assert _note(request) is None


def _af(result):
    async def _f(*a, **k):
        return result
    return _f


# ---------------- affection 迁移 ----------------

def _affection_settings():
    return {"loveSettings": {"enabled": True, "dimensions": ["love"]},
            "memorySettings": {"userName": "阿明"}}


def test_affection_numbers_go_tail_rules_stay(monkeypatch):
    _tail(monkeypatch, True)
    import py.affection_system as aff
    monkeypatch.setattr(aff, "load_affection_data",
                        _af({"阿明": {"love": 88}}))
    request = _req(("user", "阿明说：今天怎么样"))
    asyncio.run(pb._append_affection_prompt(request, _affection_settings()))
    sysc = request.messages[0]["content"]
    assert "角色羁绊与数值系统" in sysc
    assert "【动态识别发言者】" in sysc
    assert "love: 88" not in sysc  # 数值离开 system
    note = _note(request)
    assert note is not None and "love: 88" in note["content"]


def test_affection_switch_off_legacy(monkeypatch):
    _tail(monkeypatch, False)
    import py.affection_system as aff
    monkeypatch.setattr(aff, "load_affection_data",
                        _af({"阿明": {"love": 88}}))
    request = _req(("user", "阿明说：今天怎么样"))
    asyncio.run(pb._append_affection_prompt(request, _affection_settings()))
    assert "love: 88" in request.messages[0]["content"]
    assert _note(request) is None


def test_affection_no_numbers_no_note(monkeypatch):
    # 无任何相关用户数据：不产生尾块（system 与旧行为一致）
    _tail(monkeypatch, True)
    import py.affection_system as aff
    monkeypatch.setattr(aff, "load_affection_data", _af({}))
    request = _req(("user", "随便聊聊"))
    asyncio.run(pb._append_affection_prompt(request, _affection_settings()))
    assert _note(request) is None


# ---------------- 装配面钉 ----------------

def test_server_space_idempotent():
    with open(os.path.join(_ROOT, "server.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert 'endswith((" ", "\\n"))' in src
    assert "basic_message" not in src


def test_cowork_wired_to_dynamic_block():
    with open(os.path.join(_ROOT, "server.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "append_dynamic_block(request, sub_task_context)" in src
