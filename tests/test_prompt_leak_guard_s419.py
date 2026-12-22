# -*- coding: utf-8 -*-
# S419a 系统提示词清洗 Phase2 防泄漏守卫（A类互指：确定性修复部分）。
# 不变量同 S417：LLM 可见文本里出现的工具名必须 ⊆ 本轮声明集。本批覆盖
# 运行期产出的文案——tool_allowlist.available/is_declared（未绑定一律不可用，
# 与 is_allowed 的「未绑定=放行」相反）；GUIDE_HINT 拆为无工具名通用底 +
# 按可用性追加的 browser 子句；bg_task_ledger 错名 bg_task_list_tool 收口。
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s419"))

from py import tool_allowlist as tal  # noqa: E402
from py import tool_taxonomy as tt  # noqa: E402
from py.web_search_browser import GUIDE_HINT, guide_hint  # noqa: E402


def _distinctive_names():
    names = set()
    for _, (_label, members) in tt._CATEGORIES.items():
        for m in members:
            if "_" in m:
                names.add(m)
    names.add("browser_lookup")
    names.update({"new_page", "navigate_page", "take_snapshot"})
    return names


KNOWN = _distinctive_names()


def _names_in(text):
    return {nm for nm in KNOWN if re.search(r"(?<!\w)" + re.escape(nm) + r"(?!\w)", text)}


def _bind(names):
    tal.bind_from_tools([{"function": {"name": n}} for n in names])


def _reset():
    tal.bind_from_tools(None)


# ---------------------------------------------------------------- available()
class TestAvailableHelpers:
    def test_unbound_means_nothing_available(self):
        _reset()
        assert tal.current() is None
        assert tal.available("read_file_tool_local", "new_page") == frozenset()
        assert tal.is_declared("read_file_tool_local") is False

    def test_bound_returns_intersection(self):
        try:
            _bind(["read_file_tool_local", "shell_tool_local"])
            assert tal.available("read_file_tool_local", "new_page") == frozenset({"read_file_tool_local"})
            assert tal.is_declared("shell_tool_local") is True
            assert tal.is_declared("browser_lookup") is False
        finally:
            _reset()

    def test_empty_bind_all_unavailable(self):
        try:
            _bind([])  # 空集=全拒
            assert tal.is_declared("read_file_tool_local") is False
        finally:
            _reset()

    def test_available_opposite_of_is_allowed_when_unbound(self):
        _reset()
        assert tal.is_allowed("anything") is True  # 执行层：未绑定=放行
        assert tal.is_declared("anything") is False  # 提示层：未绑定=不点名


# ---------------------------------------------------------------- GUIDE_HINT
class TestGuideHintNoLeak:
    def test_base_constant_has_no_tool_names(self):
        # 通用底不得点名任何具体工具（含 browser_lookup/CDP 家族）
        assert _names_in(GUIDE_HINT) == set()
        # 兼容既有钉：CJK 引导与"搜索失败"语义保留
        assert "严禁手敲 %XX" in GUIDE_HINT
        assert "搜索失败" in GUIDE_HINT

    def test_unbound_returns_base_only(self):
        _reset()
        assert guide_hint() == GUIDE_HINT
        assert "browser_lookup" not in guide_hint()

    def test_browser_lookup_named_only_when_declared(self):
        try:
            _bind(["browser_lookup"])
            out = guide_hint()
            assert "browser_lookup" in out
            assert "new_page" not in out  # browse 未声明→不点名 CDP 家族
        finally:
            _reset()

    def test_browse_named_only_when_declared(self):
        try:
            _bind(["new_page", "navigate_page", "take_snapshot"])
            out = guide_hint()
            assert "new_page" in out and "take_snapshot" in out
            assert "browser_lookup" not in out
        finally:
            _reset()

    def test_output_names_always_subset_of_declared(self):
        for bound in ([], ["new_page"], ["browser_lookup"],
                      ["browser_lookup", "new_page", "navigate_page", "take_snapshot"]):
            try:
                _bind(bound)
                leaked = _names_in(guide_hint()) - set(bound)
                assert leaked == set(), f"bound={bound} 泄漏未声明名: {sorted(leaked)}"
            finally:
                _reset()


# ---------------------------------------------------------------- web_search 接线
class TestWebSearchWiring:
    def test_web_search_uses_dynamic_hint(self):
        src = open(os.path.join(_ROOT, "py", "web_search.py"), encoding="utf-8").read()
        assert "GUIDE_HINT" not in src, "web_search 不应再直引静态 GUIDE_HINT"
        assert src.count("guide_hint()") >= 4, "四个失败兜底追加点均改用 guide_hint()"


# ---------------------------------------------------------------- bg 错名收口
class TestBgTaskListNameFix:
    def test_no_phantom_bg_task_list_tool(self):
        src = open(os.path.join(_ROOT, "py", "bg_task_ledger.py"), encoding="utf-8").read()
        # bg_task_list_tool 后不接 _local 即为幻影名（真名带 _local 后缀）
        assert not re.search(r"bg_task_list_tool(?!_local)", src), "bg_task_list_tool 幻影名未清零"
        assert "bg_task_list_tool_local" in src


# ---------------------------------------------------------------- S419b pick()
class TestPick:
    def test_pick_engine_correct_name(self):
        _reset()
        assert tal.pick("read_file_range_tool_local", "read_file_range_tool") is None
        try:
            _bind(["read_file_range_tool"])  # docker 引擎：无 _local 变体
            assert tal.pick("read_file_range_tool_local", "read_file_range_tool") == "read_file_range_tool"
        finally:
            _reset()


# ------------------------------------------------- S419b 落盘 marker 按声明集点名
class TestOutputMarkerNoLeak:
    def _marker(self, bound):
        from py import tool_output_store as tos
        try:
            _bind(bound)
            return tos._marker_text(".agent/tool_output/tool_1.txt")
        finally:
            _reset()

    def test_local_names_when_declared(self):
        out = self._marker(["read_file_range_tool_local", "search_files_tool_local"])
        assert "read_file_range_tool_local" in out and "search_files_tool_local" in out

    def test_docker_names_when_declared(self):
        out = self._marker(["read_file_range_tool", "search_files_tool"])
        assert "read_file_range_tool" in out and "search_files_tool" in out
        assert "read_file_range_tool_local" not in out

    def test_generic_when_undeclared(self):
        out = self._marker([])  # 受限白名单轮 / CLI 关
        assert "read_file_range_tool" not in out and "search_files_tool" not in out
        assert _names_in(out) == set()
        assert "output truncated; full content saved to .agent" in out  # 兼容既有前缀钉


# ------------------------------------------------- S419b 浏览器搜索错误指引门控
class TestErrTipsNoLeak:
    def _err(self, bound):
        from py.web_search_browser import _err
        try:
            _bind(bound)
            return _err("x")
        finally:
            _reset()

    def test_fill_hint_only_when_declared(self):
        out = self._err(["take_snapshot", "fill"])
        assert "take_snapshot" in out and "fill" in out
        assert "%XX" in out and "captcha_detected" in out

    def test_generic_when_cdp_undeclared(self):
        out = self._err([])
        assert "take_snapshot" not in out and "fill" not in out
        assert "%XX" in out and "captcha_detected" in out
        assert _names_in(out) == set()


# ------------------------------------------------- S419b cdp 落盘读取指引择名
class TestCdpFileReadHint:
    def test_picks_declared_or_none(self):
        from py.cdp_tool import _file_read_hint
        _reset()
        assert _file_read_hint() == (None, None)
        try:
            _bind(["read_file_range_tool_local"])
            assert _file_read_hint() == ("read_file_range_tool_local", None)
        finally:
            _reset()


# ------------------------------------------------- S419c env-info 执行工具具名门控
class TestEnvInfoCommandToolGating:
    def test_default_names_shell_tool_local(self):
        from py.prompt_builders import get_system_context
        assert "shell_tool_local" in get_system_context(cwd=".")  # 默认模式可达 → 点名

    def test_generic_when_execution_disabled(self):
        from py.prompt_builders import get_system_context
        out = get_system_context(cwd=".", command_tool=None)  # plan/auto-approve
        assert "shell_tool_local" not in out
        assert "命令执行类工具在本模式下受限" in out
        assert "命令必须符合当前系统的语法规范" in out  # 通用指引仍在，只是不点名

    def test_server_wiring_gates_local_and_ds(self):
        src = open(os.path.join(_ROOT, "server.py"), encoding="utf-8").read()
        assert '_cmd_tool = None if permissionMode in ("plan", "auto-approve")' in src
        assert "command_tool=_cmd_tool" in src  # local：禁用执行传 None
        assert "system_context.replace(" in src and '"2. 执行 docker_sandbox' in src  # ds：中和具名行


# ------------------------------------------------- S420a 截断 hint 引擎变体择名
class TestTruncHintVariant:
    def test_docker_variant_when_declared(self):
        from py.cli_tool import _trunc_hint
        try:
            _bind(["read_file_range_tool"])  # docker 引擎：无 _local 变体
            assert _trunc_hint() == "Use 'read_file_range_tool'"
        finally:
            _reset()

    def test_local_variant_when_declared(self):
        from py.cli_tool import _trunc_hint
        try:
            _bind(["read_file_range_tool_local"])  # local 引擎
            assert _trunc_hint() == "Use 'read_file_range_tool_local'"
        finally:
            _reset()

    def test_unbound_generic_zero_name(self):
        from py.cli_tool import _trunc_hint
        _reset()  # 未绑定=不确定 → 不点名任何变体
        assert _trunc_hint() == "Use the range-read tool"


# ------------------------------------------------- S421 描述具名兜底净化
class TestScrubDescriptions:
    def _tool(self, name, desc, param=None):
        fn = {"name": name, "description": desc,
              "parameters": {"type": "object", "properties": (param or {})}}
        return {"type": "function", "function": fn}

    def test_all_declared_is_byte_identical_zero_copy(self):
        from py import tool_allowlist as _ta
        t0 = self._tool("read_file_tool_local",
                        "Read; continue with read_file_range_tool_local; for images use get_image_content")
        tools = [t0, self._tool("read_file_range_tool_local", "range"),
                 self._tool("get_image_content", "img")]
        out = _ta.scrub_descriptions(tools)
        assert out[0] is t0  # 全声明 → 无改动，保留同一对象
        d = out[0]["function"]["description"]
        assert "read_file_range_tool_local" in d and "get_image_content" in d  # 已声明名逐字保留

    def test_undeclared_name_replaced_with_placeholder(self):
        from py import tool_allowlist as _ta
        out = _ta.scrub_descriptions([self._tool("read_file_tool_local", "for images use get_image_content")])
        d = out[0]["function"]["description"]
        assert "get_image_content" not in d and _ta._SAN_PLACEHOLDER in d

    def test_shared_schema_dict_not_mutated(self):
        from py import tool_allowlist as _ta
        shared = self._tool("read_file_tool_local", "use get_image_content")
        out = _ta.scrub_descriptions([shared])
        assert shared["function"]["description"] == "use get_image_content"  # 共享原 dict 不动
        assert "get_image_content" not in out[0]["function"]["description"]  # 列表元素换成净化副本

    def test_variant_remap_prefers_declared_engine(self):
        from py import tool_allowlist as _ta
        # docker 文案写死无后缀名，但本轮声明的是 _local 变体 → 重映射，不留占位
        out = _ta.scrub_descriptions([
            self._tool("read_file_tool_local", "continue with read_file_range_tool"),
            self._tool("read_file_range_tool_local", "range")])
        d = out[0]["function"]["description"]
        assert "read_file_range_tool_local" in d and _ta._SAN_PLACEHOLDER not in d

    def test_external_tool_descriptions_skipped(self):
        from py import tool_allowlist as _ta
        t = {"type": "function", "function": {"name": "custom_http_foo",
             "description": "call read_file_tool_local here"}}
        out = _ta.scrub_descriptions([t])
        assert out[0] is t  # 外部族由用户自撰，不净化

    def test_param_description_scrubbed_too(self):
        from py import tool_allowlist as _ta
        param = {"ids": {"type": "array", "description": "Ids from list_processes_tool"}}
        out = _ta.scrub_descriptions([self._tool("bg_handoff_tool_local", "handoff", param)])
        pd = out[0]["function"]["parameters"]["properties"]["ids"]["description"]
        assert "list_processes_tool" not in pd and _ta._SAN_PLACEHOLDER in pd

    def test_bind_from_tools_sanitizes_in_place(self):
        from py import tool_allowlist as _ta
        tools = [self._tool("read_file_tool_local", "use get_image_content")]
        try:
            _ta.bind_from_tools(tools)
            assert _ta.current() == frozenset({"read_file_tool_local"})
            assert "get_image_content" not in tools[0]["function"]["description"]
        finally:
            _ta.bind_from_tools(None)

