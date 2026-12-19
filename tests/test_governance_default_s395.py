# S395：默认送审兜底（未注册权限族=一律送审）+ 注册棘轮 + plan shell 开关。
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s395"))

from py import gov_gates  # noqa: E402
from py import tool_hooks as th  # noqa: E402
from py.tool_registry import PLAN_BLOCKED_TOOLS, SHELL_EXEC_FAMILY  # noqa: E402


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


def _settings(plan_shell=None, mode="default"):
    cli = {"engine": "local", "cc_path": "C:/ws", "enabled": True}
    if plan_shell:
        cli["planShell"] = plan_shell
    return {"CLISettings": cli, "localEnvSettings": {"permissionMode": mode}}


def _sent(s):
    return isinstance(s, str) and s.startswith('{"__sap_approval_v1__":1,')


def _registry_names():
    src = _read("py", "tool_hooks.py").splitlines()
    start = next(i for i, ln in enumerate(src) if "_srv()._TOOL_HOOKS = {" in ln)
    end = next(i for i in range(start + 1, len(src))
               if re.match(r"^\s{0,4}\}\s*(?:#.*)?$", src[i]))
    blk = "\n".join(src[start + 1:end])
    return set(re.findall(r'"([A-Za-z0-9_]+)":', blk))


# ---------- R1 兜底判定 ----------

class TestDefaultGate:
    def test_unclassified_in_registry_flagged(self):
        r = gov_gates.default_gate("brand_new_tool", {"brand_new_tool"})
        assert r and "S395" in r

    def test_exempt_baseline_passes(self):
        assert gov_gates.default_gate("query_diary", {"query_diary"}) is None
        assert gov_gates.default_gate("DDGsearch", {"DDGsearch"}) is None

    def test_covered_domains_pass(self):
        assert gov_gates.default_gate("shell_tool_local", {"shell_tool_local"}) is None
        assert gov_gates.default_gate("read_file_tool_local", {"read_file_tool_local"}) is None

    def test_empty_registry_or_unknown_name_skipped(self):
        # 幻影名不进审批刷屏：registry 未构建 / 名字不在表内一律跳过
        assert gov_gates.default_gate("brand_new_tool", set()) is None
        assert gov_gates.default_gate("brand_new_tool", {"other"}) is None

    def test_ratchet_all_registry_names_classified(self):
        names = _registry_names()
        assert len(names) >= 120  # 内置表规模下界钉
        offenders = [n for n in names
                     if n not in gov_gates.DEFAULT_REVIEW_EXEMPT
                     and not gov_gates._registered_covered(n)]
        assert not offenders, f"新工具未注册权限族（分类或加豁免基线带 SXXX 注）: {offenders}"

    def test_exempt_subset_no_overlap_conflict(self):
        # 豁免基线成员不得同时是审批族成员（双注册=语义打架，棘轮失效）
        clash = [n for n in gov_gates.DEFAULT_REVIEW_EXEMPT
                 if n in PLAN_BLOCKED_TOOLS]
        assert not clash, clash


class TestDefaultGateWiring:
    def test_s393_approval_hits_default_gate(self, monkeypatch):
        class _S:
            _TOOL_HOOKS = {"brand_new_tool": None}
        monkeypatch.setattr(th, "_srv", lambda: _S())
        s = th._s393_approval("brand_new_tool", {}, _settings())
        assert _sent(s)
        assert "S395" in json.loads(s)["reason"]

    def test_exempt_tool_no_double_pop(self, monkeypatch):
        class _S:
            _TOOL_HOOKS = {"query_diary": None}
        monkeypatch.setattr(th, "_srv", lambda: _S())
        assert th._s393_approval("query_diary", {}, _settings()) is None

    def test_yolo_exempt(self, monkeypatch):
        class _S:
            _TOOL_HOOKS = {"brand_new_tool": None}
        monkeypatch.setattr(th, "_srv", lambda: _S())
        assert th._s393_approval("brand_new_tool", {}, _settings(mode="yolo")) is None


# ---------- R3 plan shell 开关 ----------

class TestPlanShell:
    def test_family_matches_taxonomy(self):
        from py.tool_taxonomy import _CATEGORIES
        assert SHELL_EXEC_FAMILY == frozenset(_CATEGORIES["shell_exec"][1])

    def test_all_family_currently_plan_blocked(self):
        # block（缺省）语义=现状：全族本就隐藏+硬拦
        assert SHELL_EXEC_FAMILY <= PLAN_BLOCKED_TOOLS

    def test_block_mode_still_blocks(self):
        assert "[Blocked]" in th._plan_mode_block("shell_tool_local", _settings(mode="plan"))
        assert th._plan_mode_block("list_processes_tool", _settings(mode="plan")) is not None

    def test_review_mode_skips_hard_block(self):
        for t in SHELL_EXEC_FAMILY:
            assert th._plan_mode_block(t, _settings("review", mode="plan")) is None

    def test_review_mode_non_plan_unaffected(self):
        assert th._plan_mode_block("shell_tool_local", _settings("review")) is None

    def test_non_family_still_blocked_in_review(self):
        assert th._plan_mode_block("edit_file_tool_local",
                                   _settings("review", mode="plan")) is not None

    def test_hide_keeps_family_in_review(self):
        tools = [{"function": {"name": n}} for n in
                 ("shell_tool_local", "kill_process_tool", "edit_file_tool_local",
                  "update_workspace_settings", "read_file_tool_local")]
        kept = {t["function"]["name"] for t in th_hidden(tools, True, _settings("review", mode="plan"))}
        assert {"shell_tool_local", "kill_process_tool", "read_file_tool_local"} <= kept
        assert "edit_file_tool_local" not in kept and "update_workspace_settings" not in kept

    def test_hide_blocks_family_in_block_mode(self):
        tools = [{"function": {"name": "shell_tool_local"}}]
        assert th_hidden(tools, True, _settings(mode="plan")) == []

    def test_precheck_end_to_end(self, monkeypatch):
        class _S:
            @staticmethod
            def cli_permission_mode_for(s):
                return "plan"
        monkeypatch.setattr(th, "_srv", lambda: _S())
        s = _settings("review", mode="plan")
        got = th._approval_precheck("shell_tool_local", {"command": "ls"}, s)
        assert _sent(got)  # 落入 SENSITIVE 审批链路=意图审查卡
        got2 = th._approval_precheck("shell_tool_local", {"command": "ls"},
                                     _settings(mode="plan"))
        assert isinstance(got2, str) and "[Blocked]" in got2  # 兜底同闸进 precheck

    def test_always_downgrade_only_plan_review(self):
        s_rev_plan = _settings("review", mode="plan")
        assert gov_gates.always_downgrade("shell_tool_local", {"command": "ls"}, s_rev_plan)
        assert not gov_gates.always_downgrade("shell_tool_local", {"command": "ls"},
                                              _settings("review"))
        assert not gov_gates.always_downgrade("shell_tool_local", {"command": "ls"},
                                              _settings(mode="plan"))
        assert not gov_gates.always_downgrade("read_file_tool_local", {"path": "a"},
                                              s_rev_plan)


def th_hidden(tools, is_plan, settings):
    from py.tool_assembly import _plan_hide_blocked_tools
    return _plan_hide_blocked_tools(tools, is_plan, settings)
