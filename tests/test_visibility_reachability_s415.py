# S415：可见性=可达性漂移收口（Phase4）——源码结构钉，锁死 5 项不回退。
#  #1 complete_engine：kb_tool 必须在 _ns_bind_final 之前追加（否则可见≠可达）
#  #2 complete_engine：behavior 零工具轮 tools=[] 后必须重绑声明集（空集=全拒）
#  #3 tool_hooks：is_allowed 拒绝层刻意保留为冗余第二层（S404 已先拒）
#  #4 sub_agent：disable_tools 用真实工具名 query_task_progress（非 query_tasks_tool）
#  #5 tool_taxonomy：删幽灵 run_sub_agent，保留真身 acpx_agent
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]


def _read(*parts):
    return open(os.path.join(_ROOT, *parts), encoding="utf-8").read()


def _impl_body():
    src = _read("py", "complete_engine.py")
    return src[src.index("async def _generate_complete_impl"):]


class TestKbBindBeforeAppend:
    def test_kb_appended_before_final_bind(self):
        body = _impl_body()
        i_kb = body.index("tools.append(kb_tool)")
        i_bind = body.index("_ns_bind_final(request, tools)")
        assert i_kb < i_bind, "kb_tool 必须在绑定之前追加，否则 KB 启用时可见却不可达"


class TestBehaviorRoundRebinds:
    def test_empty_tools_round_rebinds_allowlist(self):
        body = _impl_body()
        i_guard = body.index('if getattr(request, "behavior_trigger", False):')
        i_first_call = body.index("msg = await images_add_in_messages")
        seg = body[i_guard:i_first_call]
        assert "tools = []" in seg
        assert "bind_from_tools(tools)" in seg, "零工具轮必须重绑声明集"
        assert seg.index("tools = []") < seg.index("bind_from_tools(tools)"), \
            "重绑须在 tools=[] 之后（空集=全拒），否则该轮仍可达工具"


class TestRedundantAllowlistLayerRetained:
    def test_is_allowed_second_layer_kept(self):
        th = _read("py", "tool_hooks.py")
        # S404 已先拒未绑定/表外；is_allowed 层刻意保留为冗余防御（s345 钉死其存在）
        assert "tool_allowlist.is_allowed(tool_name)" in th
        assert "冗余防御第二层" in th


class TestSubAgentDisableRealName:
    def test_disable_uses_query_task_progress(self):
        src = _read("py", "sub_agent.py")
        assert '"disable_tools":["create_subtask", "query_task_progress", "cancel_subtask"]' in src
        assert '"query_tasks_tool"' not in src


class TestTaxonomyNoGhost:
    def test_run_sub_agent_removed(self):
        src = _read("py", "tool_taxonomy.py")
        assert "run_sub_agent" not in src
        assert "acpx_agent" in src  # 真身保留（有 locale/handler/测试）

    def test_orchestration_still_classifies_real(self):
        from py import tool_taxonomy as tt
        assert tt.classify("acpx_agent") == "orchestration"
        assert tt.classify("create_subtask") == "orchestration"
