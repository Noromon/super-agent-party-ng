# -*- coding: utf-8 -*-
"""S351：相对路径解析基准统一=工作区，根除进程目录同名文件劫持。
事故实证：工作区新建 README.md，进程目录(app 安装目录)恰有同名
文件，审批目标被劫持到 app 目录（区外误弹卡+"总是允许"错授 app 全盘）。"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# Package-mode import of repo py/* (a third-party `py` shim can hijack `import py`).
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
def hijack(tmp_path, monkeypatch):
    """proc=模拟后端进程目录（有 README.md）；ws=会话工作区（无 README.md）。"""
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "README.md").write_text("app readme", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(proc)
    ps = _ps()
    ps.clear_grants()
    yield proc, ws
    ps.clear_grants()


class TestResolve:
    def test_new_relative_not_hijacked(self, hijack):
        ps = _ps()
        proc, ws = hijack
        r = ps.normalize_path("README.md", str(ws))
        assert r["kind"] == "path"
        assert ps.path_norm(r["resolved"]) == ps.path_norm(ws / "README.md")
        assert not r["exists"]  # 工作区视角：新建=不存在

    def test_workspace_existing_wins(self, hijack):
        ps = _ps()
        proc, ws = hijack
        (ws / "README.md").write_text("ws readme", encoding="utf-8")
        r = ps.normalize_path("README.md", str(ws))
        assert r["exists"] and ps.path_norm(r["resolved"]) == ps.path_norm(ws / "README.md")

    def test_no_cwd_keeps_process_fallback(self, hijack):
        ps = _ps()
        proc, _ws = hijack
        r = ps.normalize_path("README.md")
        assert r["exists"] and ps.path_norm(r["resolved"]) == ps.path_norm(proc / "README.md")

    def test_subpath_relative_same_base(self, hijack):
        ps = _ps()
        proc, ws = hijack
        (proc / "docs").mkdir()
        (proc / "docs" / "x.md").write_text("p", encoding="utf-8")
        r = ps.normalize_path("docs/x.md", str(ws))
        assert ps.path_norm(r["resolved"]) == ps.path_norm(ws / "docs" / "x.md")


class TestGate:
    def test_edit_new_relative_in_zone_free(self, hijack):
        ps = _ps()
        proc, ws = hijack
        # 旧逻辑：解析到 proc\README.md(区外)→弹卡。新逻辑：ws\README.md 区内新建全免
        assert ps.evaluate("edit_file_tool_local", {"path": "README.md"}, _settings(ws)) is None

    def test_workspace_yolo_new_relative_in_zone_free(self, hijack):
        ps = _ps()
        _proc, ws = hijack
        assert ps.evaluate("edit_file_tool_local", {"path": "README.md"},
                           _settings(ws, "workspace-yolo")) is None

    def test_payload_shows_resolved_target(self, hijack):
        ps = _ps()
        proc, ws = hijack
        d = ps.evaluate("read_file_tool_local", {"path": str(proc / "README.md")}, _settings(ws))
        assert d is not None and d.payload.startswith(SENT)
        obj = json.loads(d.payload)
        assert ps.path_norm(proc / "README.md") in ps.path_norm(obj["reason"])
        assert "->" in obj["reason"]

    def test_read_relative_hijacked_now_in_zone(self, hijack):
        ps = _ps()
        proc, ws = hijack
        # 读取族相对串：解析在工作区（当时不存在）→ 区外检查不命中 → 默认模式
        # 走"不存在"参数错误而非把 proc 文件当目标弹卡
        d = ps.evaluate("read_file_tool_local", {"path": "README.md"}, _settings(ws))
        assert d is None  # 区内 read 相对新建：不再被误判为区外 proc 文件
