# -*- coding: utf-8 -*-
"""S361a: 能力分级(r/w/d/x) × 时间档(turn/session/ttl) 时效授权。

设计（.opencode/plans/S361-cap-tier-grants.md）：授权项=(动作,对象,档)成对；
turn=生成任务延续窗（末用户消息哈希锚），session=peer 键（压缩继承），
ttl=可配分钟；永续档= config v2 {path,caps}（agent.py）。
"""
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import cap_grants as CG  # noqa: E402
from py import path_scope as PS  # noqa: E402
from py import tool_hooks as TH  # noqa: E402
from py.approval_store import set_current_im_ctx  # noqa: E402
from py.tool_taxonomy import perm_cap  # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    set_current_im_ctx("xmpp", "peerA")
    CG.clear_all()
    yield
    CG.clear_all()
    set_current_im_ctx(None, None)


@pytest.fixture
def dirs(tmp_path):
    ws = tmp_path / "ws"
    ext = tmp_path / "ext"
    for d in (ws, ext):
        d.mkdir()
    return str(ws), str(ext)


def _settings(mode="default", cwd=""):
    return {"CLISettings": {"engine": "local", "cc_path": cwd},
            "localEnvSettings": {"permissionMode": mode},
            "systemSettings": {}}


# ==================== perm_cap 能力域 ====================

class TestPermCap:
    @pytest.mark.parametrize("name,cap", [
        ("list_files_tool_local", "r"), ("read_file_tool_local", "r"),
        ("search_files_tool_local", "r"), ("glob_files_tool_local", "r"),
        ("tail_file_tool_local", "r"), ("get_image_content", "r"),
        ("edit_file_tool_local", "w"), ("edit_file_patch_tool_local", "w"),
        ("delete_file_tool_local", "d"),
        ("shell_tool_local", "x"), ("docker_sandbox", "x"),
        ("kill_process_tool", "x"), ("acpx_agent", "x"),
        ("update_workspace_settings", "x"),
        ("mouse_click", "x"),
        ("todo_write_tool_local", None), ("query_diary", None), ("", None),
    ])
    def test_caps(self, name, cap):
        assert perm_cap(name) == cap


# ==================== 登记与 dir 查询 ====================

class TestDirGrants:
    def test_session_dir_hit_and_prefix_coverage(self, dirs):
        ws, ext = dirs
        made = CG.register_cap_grant("list_files_tool_local",
                                     {"path": ext}, ws, "session")
        assert made and CG.dir_cap_active(PS.path_norm(ext), "r")
        assert CG.dir_cap_active(PS.path_norm(ext + "\\app\\src"), "r")

    def test_cap_dimension_isolated(self, dirs):
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        assert not CG.dir_cap_active(PS.path_norm(ext), "w")
        assert not CG.dir_cap_active(PS.path_norm(ext), "d")

    def test_peer_isolation(self, dirs):
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        set_current_im_ctx("xmpp", "peerB")
        assert not CG.dir_cap_active(PS.path_norm(ext), "r")

    def test_ttl_expiry(self, dirs):
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "ttl",
                              {"systemSettings": {"approvalTtlMinutes": 10}})
        assert CG.dir_cap_active(PS.path_norm(ext), "r")
        for lst in CG._GRANTS.values():  # 直接压过期为过去时刻
            for e in lst:
                e["expires"] = time.monotonic() - 1
        assert not CG.dir_cap_active(PS.path_norm(ext), "r")

    def test_ttl_minutes_clamped(self):
        assert CG._ttl_minutes({"systemSettings": {"approvalTtlMinutes": 0}}) == 1
        assert CG._ttl_minutes({"systemSettings": {"approvalTtlMinutes": 999}}) == 240
        assert CG._ttl_minutes(None) == 10

    def test_r_tool_without_outdir_is_noop(self, dirs):
        ws, _ = dirs
        # 区内 r 本就免费：登记无区外靶子=空（与 once 等价）
        assert CG.register_cap_grant("list_files_tool_local",
                                     {"path": ws + "\\src"}, ws, "session") == []

    def test_nonexistent_target_noop(self, dirs):
        ws, _ = dirs
        assert CG.register_cap_grant(
            "list_files_tool_local", {"path": ws + "..\\no_such_dir_s361\\xyz"},
            ws, "session") == []


# ==================== turn 窗（任务延续语义） ====================

class TestTurnWindow:
    MSGS1 = [{"role": "user", "content": "比较两个工程"}]

    def test_turn_grant_active_then_closed_by_new_message(self, dirs):
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "turn")
        CG.note_turn_messages("xmpp", "peerA", self.MSGS1)  # 锁定窗哈希
        assert CG.dir_cap_active(PS.path_norm(ext), "r")
        CG.note_turn_messages("xmpp", "peerA", self.MSGS1)  # 重放=同哈希=延续
        assert CG.dir_cap_active(PS.path_norm(ext), "r")
        CG.note_turn_messages("xmpp", "peerA",
                              [{"role": "user", "content": "新任务"}])  # 新任务
        assert not CG.dir_cap_active(PS.path_norm(ext), "r")

    def test_turn_close_keeps_session_and_ttl(self, dirs, tmp_path):
        ws, ext = dirs
        ext2, ext3 = str(tmp_path / "keep"), str(tmp_path / "justturn")
        Path(ext2).mkdir()
        Path(ext3).mkdir()
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        CG.register_cap_grant("list_files_tool_local", {"path": ext2}, ws, "ttl")
        CG.register_cap_grant("list_files_tool_local", {"path": ext3}, ws, "turn")
        CG.note_turn_messages("xmpp", "peerA", self.MSGS1)
        CG.note_turn_messages("xmpp", "peerA", [{"role": "user", "content": "next"}])
        assert CG.dir_cap_active(PS.path_norm(ext), "r")
        assert CG.dir_cap_active(PS.path_norm(ext2), "r")
        assert not CG.dir_cap_active(PS.path_norm(ext3), "r")

    def test_turn_hard_cap(self, dirs):
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "turn")
        CG.note_turn_messages("xmpp", "peerA", self.MSGS1)
        CG._TURN_WINDOW[("xmpp", "peerA")]["until"] = time.monotonic() - 1
        assert not CG.dir_cap_active(PS.path_norm(ext), "r")


# ==================== call_cap_active（工具名闸 / C4） ====================

class TestCallCap:
    def test_w_tool_entry(self, dirs):
        ws, _ = dirs
        CG.register_cap_grant("edit_file_tool_local", {"path": ws + "\\a.py"},
                              ws, "session")
        assert CG.call_cap_active("edit_file_tool_local",
                                  {"path": ws + "\\b.py"}, ws)
        assert not CG.call_cap_active("delete_file_tool_local",
                                      {"path": ws + "\\a.py"}, ws)

    def test_shell_cmd_prefixes_fail_closed(self, dirs):
        ws, _ = dirs
        CG.register_cap_grant("shell_tool_local", {"command": "git add -A"},
                              ws, "session")
        assert CG.call_cap_active("shell_tool_local", {"command": "git add ."}, ws)
        assert not CG.call_cap_active("shell_tool_local",
                                      {"command": "git add . && rm -rf x"}, ws)

    def test_shell_unparsable_falls_back_tool_entry(self, dirs):
        ws, _ = dirs
        CG.register_cap_grant("shell_tool_local",
                              {"command": "for i in `ls`; do x $i; done"},
                              ws, "session")
        assert CG.call_cap_active("shell_tool_local", {"command": "$(whatever)"}, ws)

    def test_r_tool_not_in_call_cap(self, dirs):
        ws, ext = dirs
        # r 类不在 SENSITIVE 闸内，C4 与它无关（由路径门管）
        assert not CG.call_cap_active("list_files_tool_local", {"path": ext}, ws)


# ==================== C4 集成（_sensitive_approval） ====================

class TestC4Gate:
    @pytest.fixture(autouse=True)
    def _mock_srv(self, monkeypatch):
        class _Srv:
            def cli_permission_mode_for(self, settings):
                from py.path_scope import permission_mode_for
                return permission_mode_for(settings)
        monkeypatch.setattr(TH, "_srv", lambda: _Srv())

    def test_gate_blocked_then_cap_grant_passes(self, dirs):
        ws, _ = dirs
        st = _settings(cwd=ws)
        assert TH._sensitive_approval("edit_file_tool_local", {"path": "x.py"}, st)
        CG.register_cap_grant("edit_file_tool_local", {"path": ws + "\\x.py"},
                              ws, "session")
        assert TH._sensitive_approval("edit_file_tool_local", {"path": "y.py"}, st) is None

    def test_d_separate_from_w(self, dirs):
        ws, _ = dirs
        st = _settings(cwd=ws)
        CG.register_cap_grant("edit_file_tool_local", {"path": ws + "\\x.py"},
                              ws, "session")
        assert TH._sensitive_approval("delete_file_tool_local",
                                      {"path": ws + "\\x.py"}, st)  # d 未被 w 授权覆盖


# ==================== PathScope 接入（永久 v2 + 时效） ====================

class TestPathScopeS361:
    def _mk_cfg(self, cwd, raw_allowed_dirs):
        import json
        cfg = Path(cwd) / ".party"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "config.json").write_text(
            json.dumps({"allowed_tools": [], "allowed_dirs": raw_allowed_dirs}),
            encoding="utf-8")

    def test_v2_caps_and_v1_compat(self, dirs):
        ws, ext = dirs
        self._mk_cfg(ws, [{"path": PS.path_norm(ext), "caps": "r"},
                          PS.path_norm(ws + "\\..\\other")])
        from py.agent import is_dir_allowed_by_project_config
        assert is_dir_allowed_by_project_config(ws, PS.path_norm(ext + "\\sub"), "r")
        assert not is_dir_allowed_by_project_config(ws, PS.path_norm(ext), "w")
        other = PS.path_norm(ws + "\\..\\other")
        assert is_dir_allowed_by_project_config(ws, other, "w")
        assert is_dir_allowed_by_project_config(ws, other)  # 旧调用=全能力

    def test_evaluate_r_entry_passes_w_still_blocked(self, dirs):
        ws, ext = dirs
        self._mk_cfg(ws, [{"path": PS.path_norm(ext), "caps": "r"}])
        st = _settings(cwd=ws)
        free = PS.evaluate("list_files_tool_local", {"path": ext}, st)
        assert free is None or not free.block  # 白名单放行=grants Decision(block=False)
        blk = PS.evaluate("delete_file_tool_local", {"path": ext + "\\a.txt"}, st)
        assert blk and blk.block

    def test_evaluate_ttl_dir_grant_passes(self, dirs):
        ws, ext = dirs
        st = _settings(cwd=ws)
        first = PS.evaluate("list_files_tool_local", {"path": ext}, st)
        assert first and first.block  # 先要审批
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "ttl")
        after = PS.evaluate("list_files_tool_local", {"path": ext}, st)
        assert after is None or not after.block

    def test_evaluate_cap_dimension_blocks_cross(self, dirs):
        ws, ext = dirs
        st = _settings(cwd=ws)
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        blk = PS.evaluate("edit_file_tool_local", {"path": ext + "\\a.txt"}, st)
        assert blk and blk.block  # r 授权不豁免同目录 w

    def test_symlink_resolved_outside(self, tmp_path):
        import subprocess
        ws = tmp_path / "ws"
        ws.mkdir()
        real = tmp_path / "real_ext"
        real.mkdir()
        (real / "secret.txt").write_text("x", encoding="utf-8")
        link = ws / "link"
        try:
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)],
                               capture_output=True, text=True, timeout=15)
            if not link.is_dir():
                pytest.skip(f"junction 不可用: {r.stderr[:80]}")
        except Exception as e:  # pragma: no cover
            pytest.skip(f"junction 不可用: {e!r}")
        st = _settings(cwd=str(ws))
        info = PS.normalize_path("link/secret.txt", str(ws))
        assert PS.path_norm(str(real / "secret.txt")) == PS.path_norm(info["resolved"])
        # 链接解析后指向区外 → edit 需审批（旧版判区内直通）
        blk = PS.evaluate("edit_file_tool_local", {"path": "link/secret.txt"}, st)
        assert blk and blk.block


# ==================== 面板辅助 ====================

class TestPanelHelpers:
    def test_list_and_clear_peer(self, dirs):
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        items = CG.list_active()
        assert items and items[0]["tier"] == "session"
        assert CG.list_active(peer="peerA") and not CG.list_active(peer="nope")
        assert CG.clear_peer("xmpp", "peerA") == 1
        assert CG.list_active() == []


# ==================== S361b: IM 指令 / payload / 面板端点 / 注入 ====================

class TestIMCommandsS361b:
    def test_tier_aliases(self):
        from py.approval_im import parse_approval_command as P
        assert P("/y1") == ("turn", "")
        assert P("/y2 顺便快点") == ("session", "顺便快点")
        assert P("/y3") == ("ttl", "")
        assert P("/y") == ("approve", "")
        assert P("/a") == ("always", "")
        assert P("/yolo") is None  # 既有指令不误伤

    def test_decision_reply_covers_tiers(self):
        from py.approval_im import _decision_reply
        for d in ("approve", "always", "turn", "session", "ttl"):
            assert _decision_reply("t", d)

    def test_web_panel_accepts_tiers(self, monkeypatch):
        import asyncio
        from py import approval_im as AI

        async def _deny_hook(*a, **k):
            return {"result": "ran"}
        AI.set_executor(_deny_hook)
        ok, msg = asyncio.run(AI.resolve_by_id_web("no-such-id", "session"))
        assert not ok and "已失效" in msg  # 白名单通过(非 decision 拒绝)=记录不存在
        ok, msg = asyncio.run(AI.resolve_by_id_web("no-such-id", "bogus"))
        assert not ok and "decision" in msg


class TestPayloadTtlS361b:
    def test_payload_carries_ttl_minutes(self):
        from py.tool_dispatch import _approval_payload
        import json
        p = json.loads(_approval_payload("edit_file_tool_local", {}, "default", "c:\\x"))
        assert p["ttl_minutes"] == 10  # 无 server 宿主时兜底


class TestPanelEndpointsS361b:
    def test_active_grants_list_and_clear(self, dirs):
        import asyncio
        from py.routers.permissions import clear_active_grants, get_active_grants
        from py.routers.permissions import PeerReq
        ws, ext = dirs
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        d = asyncio.run(get_active_grants())
        assert d["grants"] and d["grants"][0]["tier"] == "session"
        r = asyncio.run(clear_active_grants(PeerReq(platform="xmpp", peer="peerA")))
        assert r["cleared"] == 1
        assert CG.list_active() == []


class TestDynamicTailInjectionS361b:
    def test_note_cap_turn_injects_active_grants(self, dirs):
        from types import SimpleNamespace
        from py.chat_endpoint_helpers import note_cap_turn
        ws, ext = dirs
        req = SimpleNamespace(platform="xmpp", peer_id="peerA",
                              messages=[{"role": "system", "content": "s"},
                                        {"role": "user", "content": "干活"}])
        n0 = len(req.messages)
        note_cap_turn(req)
        assert len(req.messages) == n0  # 无授权=不注入
        CG.register_cap_grant("list_files_tool_local", {"path": ext}, ws, "session")
        note_cap_turn(req)
        assert len(req.messages) > n0  # 有授权=注入 runtime note/system
        blob = "\n".join(str(m.get("content") or "") for m in req.messages)
        assert PS.path_norm(ext) in PS.path_norm(blob) and "生效授权" in blob
