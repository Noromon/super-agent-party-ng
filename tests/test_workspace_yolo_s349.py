# -*- coding: utf-8 -*-
"""S349：workspace-yolo 模式（区内全自动/区外照审）+ ModeAudit 变更审计。

背景（审计）：yolo=全盘 bypass 与用户"工作区内yolo"心智错位；整夜模式
切换日志零痕迹。本钉：path_scope 六场景、validate_bash_command 豁免边界、
agent_prompt/mode_change/acpx/shortcut 接线、save_settings 审计纯函数、UI 源钉。
"""
import json
import logging
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

SENT = '{"__sap_approval_v1__":1,'


def _ps():
    import py.path_scope as ps
    return ps


def _settings(cwd, mode="default"):
    return {"CLISettings": {"cc_path": str(cwd), "engine": "local", "enabled": True},
            "localEnvSettings": {"permissionMode": mode}}


@pytest.fixture
def ws(tmp_path):
    ps = _ps()
    w = tmp_path / "ws"
    w.mkdir()
    (w / "a.txt").write_text("inside", encoding="utf-8")
    sub = w / "sub"
    sub.mkdir()
    (sub / "b.png").write_bytes(b"\x89PNG\r\n\x1a\nx")
    out = tmp_path / "out"
    out.mkdir()
    (out / "secret.txt").write_text("outside", encoding="utf-8")
    ps.clear_grants()
    yield w, out
    ps.clear_grants()


class TestWorkspaceYoloGate:
    def test_inside_fs_and_read_free(self, ws):
        ps = _ps()
        w, _ = ws
        st = _settings(w, "workspace-yolo")
        assert ps.evaluate("read_file_tool_local", {"path": "a.txt"}, st) is None
        # S349 核心差异：read 族区内条目全免（default 下同调用必须审批）
        assert ps.evaluate("secondhand_describe_image",
                           {"image_url": str(w / "sub" / "b.png")}, st) is None
        d0 = ps.evaluate("secondhand_describe_image",
                         {"image_url": str(w / "sub" / "b.png")}, _settings(w, "default"))
        assert d0.payload.startswith(SENT)  # 对照：default 不豁免

    def test_outside_still_approval_not_wildcard(self, ws):
        ps = _ps()
        w, out = ws
        st = _settings(w, "workspace-yolo")
        d = ps.evaluate("read_file_tool_local", {"path": str(out / "secret.txt")}, st)
        assert d.payload.startswith(SENT) and not d.grants  # 审批哨兵，非 grants="*"
        d2 = ps.evaluate("secondhand_describe_image",
                         {"image_url": str(out / "secret.txt")}, st)
        assert d2.payload.startswith(SENT) and not d2.grants
        # 对照：yolo 全盘通配
        dy = ps.evaluate("read_file_tool_local", {"path": str(out / "secret.txt")},
                         _settings(w, "yolo"))
        assert dy.block is None and dy.grants == "*"

    def test_outside_missing_still_param_error(self, ws):
        ps = _ps()
        w, out = ws
        d = ps.evaluate("read_file_tool_local",
                        {"path": str(out / "gone_zz" / "x.txt")}, _settings(w, "workspace-yolo"))
        assert d.error and "本地文件/目录不存在" in d.error

    def test_outside_in_allowed_dirs_free(self, ws):
        from py.agent import add_dirs_to_project_config
        ps = _ps()
        w, out = ws
        add_dirs_to_project_config(str(w), [ps.path_norm(out)])
        try:
            d = ps.evaluate("read_file_tool_local", {"path": str(out / "secret.txt")},
                            _settings(w, "workspace-yolo"))
            assert d.block is None and ps.path_norm(out) in d.grants
        finally:
            ps.clear_grants()


class TestBashValidateBoundary:
    def test_risk_section_exempt_blacklist_kept(self):
        from py.cli_tool import validate_bash_command
        ok, _ = validate_bash_command("sudo ls", os.getcwd(), mode="workspace-yolo")
        assert ok  # 风险段豁免（同 yolo）
        ok2, _ = validate_bash_command("sudo ls", os.getcwd(), mode="default")
        assert not ok2  # 对照：default 仍拦
        ok3, _ = validate_bash_command("rm -rf /", os.getcwd(), mode="workspace-yolo")
        assert not ok3  # 毁灭黑名单全模式生效
        ok4, _ = validate_bash_command("type ..\\..\\..\\windows\\win.ini",
                                       os.getcwd(), mode="workspace-yolo")
        assert not ok4  # 段1 穿越防御仍在


class TestPromptAndToolSurfacing:
    def test_core_prompt_note(self):
        from py.agent_prompt import build_agent_core_prompt, build_mode_footer
        p = build_agent_core_prompt("workspace-yolo")
        assert "All tools execute directly without confirmation" in p
        assert "OUTSIDE the workspace still require user approval" in p
        assert "区内" in build_mode_footer("workspace-yolo")

    def test_mode_change_local_only(self):
        src = open(os.path.join(ROOT, "py", "mode_change.py"), encoding="utf-8").read()
        assert src.count('"plan", "default", "auto-approve", "yolo", "cowork", "workspace-yolo"') == 2
        assert "WORKSPACE-YOLO mode active" in src
        body = src[src.index("mode_change_tool"):]
        assert body.count("workspace-yolo") == 2  # description 行 + local enum
        # 其余三引擎 enum 不含新值
        for k in ("ds_permission_mode", "acp_permission_mode", "wsl_permission_mode"):
            seg = body[body.index('"%s"' % k):]
            enum = seg[:seg.index("]")]
            assert "workspace-yolo" not in enum


class TestWiringPins:
    def test_acpx_coerce(self):
        src = open(os.path.join(ROOT, "py", "acpx_tools.py"), encoding="utf-8").read()
        assert 'if final_mode == "workspace-yolo":' in src
        assert src.index('if final_mode == "workspace-yolo":') < src.index("Environment variables")

    def test_shortcut_registered(self):
        import py.shortcut_commands as sc
        assert sc.MODE_COMMAND_MAP["/wyolo"] == "workspace-yolo"
        assert sc.MODE_COMMAND_MAP["/区内"] == "workspace-yolo"
        assert any(s.get("id") == "mode_wyolo" for s in sc.COMMAND_SPECS)
        src = open(os.path.join(ROOT, "py", "shortcut_commands.py"), encoding="utf-8").read()
        body = src[src.index("async def build_mode_info_text"):]
        assert "/wyolo" in body[:body.index("return")]

    def test_hooks_rule_a_extended(self):
        src = open(os.path.join(ROOT, "py", "tool_hooks.py"), encoding="utf-8").read()
        assert 'if permission_mode in ("yolo", "cowork", "workspace-yolo"):' in src

    def test_ui_option_local_only(self):
        for f in ("page_chat_main.html", "page_home.html", "page_toolkit.html"):
            src = open(os.path.join(ROOT, "static", "templates", f), encoding="utf-8").read()
            assert "'workspace-yolo'" in src or 'value="workspace-yolo"' in src, f
        tk = open(os.path.join(ROOT, "static", "templates", "page_toolkit.html"),
                  encoding="utf-8").read()
        assert tk.count('value="workspace-yolo"') == 1  # 仅 local select
        for loc in ("zh-CN.js", "en-US.js"):
            s = open(os.path.join(ROOT, "static", "js", "locales", loc), encoding="utf-8").read()
            assert "workspaceYoloMode" in s


class TestModeAuditLog:
    def test_diff_logged(self, caplog):
        from py.get_setting import _log_mode_audit_diff
        old = json.dumps({"localEnvSettings": {"permissionMode": "default"},
                          "dsSettings": {"permissionMode": "default"}})
        new = {"localEnvSettings": {"permissionMode": "workspace-yolo"},
               "dsSettings": {"permissionMode": "default"}}
        with caplog.at_level(logging.INFO):
            _log_mode_audit_diff(old, new)
        assert "[ModeAudit] local: default -> workspace-yolo" in caplog.text
        assert "ds:" not in caplog.text  # 未变不记

    def test_silent_paths(self, caplog):
        from py.get_setting import _log_mode_audit_diff
        old = json.dumps({"localEnvSettings": {"permissionMode": "default"}})
        with caplog.at_level(logging.INFO):
            _log_mode_audit_diff(old, json.loads(old))  # 无变更
            _log_mode_audit_diff("{{{坏旧值", {"localEnvSettings": {"permissionMode": "yolo"}})
        assert "[ModeAudit]" not in caplog.text

    def test_first_install_logs_from_unset(self, caplog):
        from py.get_setting import _log_mode_audit_diff
        with caplog.at_level(logging.INFO):
            _log_mode_audit_diff(None, {"localEnvSettings": {"permissionMode": "yolo"}})
        assert any("[ModeAudit] local: (未设置) -> yolo" in r.message for r in caplog.records)
