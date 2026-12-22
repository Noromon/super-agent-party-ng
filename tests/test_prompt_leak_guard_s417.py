# S417 系统提示词清洗 Phase1：可见性泄漏守卫。
# 不变量：模型可见的提示词文本里出现的「工具名」必须 ⊆ 本轮声明集；核心契约/能力
# 索引/纪律块只允许通用能力措辞或本轮声明名（S204 去硬编码、S404 可见=可达）。
# 守卫只扫「带下划线的判别性工具名 token」（不会误伤英文散文里的 time/click 等），
# 因此既稳又真。browser_lookup 是条件建成的他类工具——纪律块不得无条件点名。
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s417"))

from py import agent_prompt as ap  # noqa: E402
from py import tool_discipline as td  # noqa: E402
from py import tool_taxonomy as tt  # noqa: E402


def _distinctive_names():
    """带下划线的真实工具名（判别性强，不会与英文散文词碰撞）。"""
    names = set()
    for _, (_label, members) in tt._CATEGORIES.items():
        for m in members:
            if "_" in m:
                names.add(m)
    names.add("browser_lookup")  # 条件建成的真工具，不在 _CATEGORIES 显式成员
    return names


KNOWN = _distinctive_names()


def _names_in(text):
    return {nm for nm in KNOWN if re.search(r"(?<!\w)" + re.escape(nm) + r"(?!\w)", text)}


class TestNameFreeContractSections:
    # 核心契约与各模式块必须零具体工具名（S204：能力索引才是名字的唯一权威来源）
    def test_core_head_has_no_tool_names(self):
        assert _names_in(ap._CORE_HEAD) == set()

    def test_mode_sections_have_no_tool_names(self):
        for sec in (ap._MODE_SECTION, ap._AUTO_APPROVE_SECTION, ap._PLAN_SECTION,
                    ap._YOLO_SECTION, ap._WS_YOLO_NOTE):
            assert _names_in(sec) == set()

    def test_t0_and_zero_line_have_no_tool_names(self):
        assert _names_in(td._T0) == set()
        assert _names_in(td._ZERO_LINE) == set()

    def test_cowork_core_only_names_orchestration(self):
        # cowork 主契约具名是安全的：cowork 声明集恒含 create_subtask/query_task_progress
        named = _names_in(ap._COWORK_CORE)
        assert named <= {"create_subtask", "query_task_progress"}
        assert named  # 确实用到了（非空），钉住该块语义不漂移


class TestDisciplineOnlyDeclaredNames:
    def test_zero_round_has_no_names(self):
        assert _names_in(td.render_tool_discipline([])) == set()

    def test_broad_declared_no_undeclared_name(self):
        declared = [
            "read_file_tool_local", "list_files_tool_local", "search_files_tool_local",
            "edit_file_patch_tool_local", "edit_file_tool_local",
            "shell_tool_local", "kill_process_tool",
            "DDGsearch", "simple_fetch",
            "new_page", "navigate_page", "take_snapshot", "click", "fill",
            "hover", "drag", "wait_for", "take_screenshot", "scroll_and_find",
            "get_weather", "time",
            "query_diary", "query_knowledge_base",
            "todo_write_tool_local",
            "ask_user_question_tool",
            "create_subtask", "query_task_progress", "acpx_agent",
            "view_images", "see_desktop",
            "update_workspace_settings",
        ]
        out = td.render_tool_discipline(declared)
        leaked = _names_in(out) - set(declared)
        assert leaked == set(), "纪律渲染泄漏未声明工具名: %s" % sorted(leaked)

    def test_declared_names_are_listed(self):
        out = td.render_tool_discipline(["read_file_tool_local", "shell_tool_local"])
        assert "read_file_tool_local" in out and "shell_tool_local" in out


class TestBrowserLookupGated:
    # browser_lookup 仅在声明时按名提示；browse 类别存在不等于它存在（他类/条件工具）
    def test_absent_when_not_declared(self):
        out = td.render_tool_discipline(
            ["new_page", "navigate_page", "take_snapshot", "click", "fill"])
        assert "browser_lookup" not in out

    def test_present_when_declared(self):
        out = td.render_tool_discipline(["new_page", "navigate_page", "browser_lookup"])
        assert "browser_lookup" in out
