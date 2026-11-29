# -*- coding: utf-8 -*-
"""S338：IM 统一查询命令——/todo 待办进度 + 帮助表收录；10 入口接线钉。

只读命令零副作用；快照来源 py.cli_tool.read_todo_snapshot（本文件全 fake）。
"""
import asyncio
import io
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import shortcut_commands as sc  # noqa: E402


# ---------------- parse ----------------

def test_parse_todo_aliases():
    assert sc.parse_im_action("/todo") == "todo"
    assert sc.parse_im_action("/TODO 看下") == "todo"
    assert sc.parse_im_action("/待办") == "todo"
    assert sc.parse_im_action("todo") is None  # 无斜杠不算指令


# ---------------- build_im_todo_text ----------------

def _fake_snapshot(monkeypatch, todos):
    import py.cli_tool as ct

    async def fake():
        return todos

    monkeypatch.setattr(ct, "read_todo_snapshot", fake)


def test_todo_text_progress_and_outstanding(monkeypatch):
    _fake_snapshot(monkeypatch, [
        {"id": "001", "status": "done", "content": "拉取A线"},
        {"id": "002", "status": "in_progress", "content": "D线收敛" * 40},
        {"id": "003", "status": "pending", "content": "汇总报告"},
    ])
    txt = asyncio.run(sc.build_im_todo_text("zh"))
    assert "1/3" in txt
    assert "#001[done]" in txt and "#002[in_progress]" in txt
    assert "D线收敛" in txt and "汇总报告" in txt
    assert len(txt) < 1200  # 长内容截断生效


def test_todo_text_empty_and_done(monkeypatch):
    _fake_snapshot(monkeypatch, [])
    assert "没有待办" in asyncio.run(sc.build_im_todo_text("zh"))
    assert "No todo list" in asyncio.run(sc.build_im_todo_text("en"))
    _fake_snapshot(monkeypatch, [{"id": "001", "status": "done", "content": "x"}])
    assert "全部完成" in asyncio.run(sc.build_im_todo_text("zh"))


def test_todo_text_snapshot_failure_silent(monkeypatch):
    import py.cli_tool as ct

    async def boom():
        raise RuntimeError("workspace gone")

    monkeypatch.setattr(ct, "read_todo_snapshot", boom)
    assert "没有待办" in asyncio.run(sc.build_im_todo_text("zh"))


# ---------------- help 收录 ----------------

def test_help_lists_todo():
    zh = sc.build_help_text("zh")
    assert "/todo" in zh and "待办" in zh
    assert "/help" in zh  # IM 帮助本身即 build_help_text（scope 过滤后）
    en = sc.build_help_text("en")
    assert "/todo" in en and "workspace todo list" in en


# ---------------- 10 入口接线钉（S338 与 /stop 同构覆盖） ----------------

def test_todo_wired_all_im_entries():
    managers = [
        "py/dingtalk_bot_manager.py", "py/discord_bot_manager.py", "py/feishu_bot_manager.py",
        "py/qq_bot_manager.py", "py/slack_bot_manager.py", "py/telegram_client.py",
        "py/wechat_bot_manager.py", "py/wecom_bot_manager.py", "py/xmpp_client.py",
    ]
    total = 0
    for m in managers:
        s = io.open(_ROOT / m, encoding="utf-8-sig").read()
        n = s.count('_act == "todo"')
        assert n >= 1, m
        assert "build_im_todo_text" in s, m
        total += n
    assert total == 10  # 9 平台 + qq 双入口（C2C + 群），与 parse_im_action 接线数一致
