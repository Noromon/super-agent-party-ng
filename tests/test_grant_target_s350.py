# -*- coding: utf-8 -*-
"""S350：one-shot grant 靶子绑定 + 执行后收回。

审计实锤：旧 grant 键=(peer, 工具名) 90s 窗不限次数不看参数——
一次批复删除 A 后，模型窗内连删 5 个不同文件全部静默放行（trash 为证）。
本钉：严格参数匹配（审批卡那一个靶子）、换靶必审、执行后收回一次、
S330 无参旧语义回归、approval_im/dispatch 接线源钉。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import approval_store as ST  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate():
    ST._GRANTS.clear()
    ST._CUR_IM_CTX.set(None)
    ST._GRANT_USED.set(None)
    yield
    ST._GRANTS.clear()


class TestTargetBinding:
    def test_same_target_passes_other_target_blocked(self, tmp_path):
        cwd = str(tmp_path)
        a = os.path.join(cwd, "a.txt")
        ST.set_current_im_ctx("xmpp", "p@x")
        ST.grant_oneshot("xmpp", "p@x", "delete_file_tool_local", {"path": a}, cwd)
        assert ST.grant_active("delete_file_tool_local", {"path": a}, cwd)
        ST._GRANTS.clear()  # 收回标记干扰，单测匹配语义
        ST.grant_oneshot("xmpp", "p@x", "delete_file_tool_local", {"path": a}, cwd)
        assert not ST.grant_active("delete_file_tool_local",
                                   {"path": os.path.join(cwd, "b.txt")}, cwd)

    def test_relative_and_absolute_same_target_match(self, tmp_path):
        cwd = str(tmp_path)
        ST.set_current_im_ctx("xmpp", "p@x")
        ST.grant_oneshot("xmpp", "p@x", "delete_file_tool_local", {"path": "sub/a.txt"}, cwd)
        assert ST.grant_active("delete_file_tool_local",
                               {"path": os.path.join(cwd, "sub", "a.txt")}, cwd)

    def test_path_outside_approved_root_still_bound_exactly(self, tmp_path):
        # 批准区外单文件：同目录另一文件必须重新送审（父目录粒度被否决的钉）
        cwd = str(tmp_path)
        ST.set_current_im_ctx("xmpp", "p@x")
        ST.grant_oneshot("xmpp", "p@x", "delete_file_tool_local",
                         {"path": r"C:\elsewhere\a.txt"}, cwd)
        assert not ST.grant_active("delete_file_tool_local",
                                   {"path": r"C:\elsewhere\b.txt"}, cwd)

    def test_non_path_tool_params_must_match(self):
        ST.set_current_im_ctx("xmpp", "p@x")
        ST.grant_oneshot("xmpp", "p@x", "shell_tool_local",
                         {"command": "del a.txt"}, "")
        assert ST.grant_active("shell_tool_local", {"command": "del a.txt"}, "")
        ST._GRANTS.clear()
        ST.grant_oneshot("xmpp", "p@x", "shell_tool_local",
                         {"command": "del a.txt"}, "")
        assert not ST.grant_active("shell_tool_local", {"command": "del b.txt"}, "")


class TestConsumeAfterExecution:
    def test_mark_and_consume_once(self, tmp_path):
        cwd = str(tmp_path)
        a = os.path.join(cwd, "a.txt")
        ST.set_current_im_ctx("xmpp", "p@x")
        ST.grant_oneshot("xmpp", "p@x", "delete_file_tool_local", {"path": a}, cwd)
        assert ST.grant_active("delete_file_tool_local", {"path": a}, cwd)
        ST.grant_consume_if_marked()          # dispatch 返回处收账
        assert not ST.grant_active("delete_file_tool_local", {"path": a}, cwd)  # 仅放行一次

    def test_consume_without_mark_noop(self):
        ST.grant_consume_if_marked()  # 无标记不炸不改

    def test_expired_grant_purged(self):
        ST.set_current_im_ctx("xmpp", "p@x")
        ST.grant_oneshot("xmpp", "p@x", "t", {"path": "x"}, "", ttl=-1)
        assert not ST.grant_active("t", {"path": "x"}, "")
        assert not ST._GRANTS  # 过期即清（GC 兜底职责）


class TestS330LegacyCompat:
    def test_paramless_callers_still_work(self):
        ST.set_current_im_ctx("xmpp", "peerA")
        assert not ST.grant_active("t_s350")
        ST.grant_oneshot("xmpp", "peerA", "t_s350")
        assert ST.grant_active("t_s350")      # peek 双门语义保持
        assert ST.grant_active("t_s350")


class TestWiringPins:
    def test_approval_im_arms_with_target(self):
        src = open(os.path.join(ROOT, "py", "approval_im.py"), encoding="utf-8").read()
        pat = ('approval_store.grant_oneshot(record.get("platform"),\n'
               '                                         record.get("peer_id"), tool,\n'
               '                                         record.get("tool_params") or {},\n'
               '                                         record.get("cwd") or "")')
        assert src.count(pat) == 2  # IM resolve 与 Web 面板 resolve 两处

    def test_hooks_gate_and_wrapper(self):
        src = open(os.path.join(ROOT, "py", "tool_hooks.py"), encoding="utf-8").read()
        assert 'if grant_active(tool_name, tool_params, cwd or ""):' in src
        assert "grant_consume_if_marked()" in src
        assert "await _dispatch_tool_impl(" in src
        # 对外入口名保持（stream_engine/complete_engine 引用）
        assert "async def dispatch_tool(" in src
