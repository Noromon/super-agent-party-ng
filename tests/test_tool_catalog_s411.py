# S411：统一工具目录 shadow resolver（Phase0 零接线）。
# 契约：唯一 classify_source/resolve 覆盖全部工具来源并返回正确 source；
# 此前零审批直通的外部族（custom_http/comfyui/HA/ChromeMCP/SQL）——其名字均不在
# _TOOL_HOOKS / mcp_client_list / node_ext_mcp_tools 三表内（default_gate/dyn_origin
# 双盲）——现全部可被单一 resolver 正确归类（Phase1 据此施加统一 authorize）。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s411"))

import pytest  # noqa: E402

from py import tool_catalog as tc  # noqa: E402


class _Conn:
    def __init__(self, tools):
        self.tools = tools


class _MCPClient:
    def __init__(self, tools):
        self._conn = _Conn(tools)


class _ToolClient:
    """HA / ChromeMCP / sql 客户端形态：仅 _tools 成员判定。"""
    def __init__(self, tools):
        self._tools = tools


def _all_settings():
    return {
        "custom_http": [{"name": "weatherapi", "enabled": True}, {"name": "off", "enabled": False}],
        "workflows": [{"unique_filename": "txt2img", "enabled": True}],
        "HASettings": {"enabled": True},
        "chromeMCPSettings": {"enabled": True, "type": "external"},
        "sqlSettings": {"enabled": True},
    }


def _injectables():
    return dict(
        hooks={"read_file_tool_local": object(), "shell_tool_local": object(),
               "edit_file_tool_local": object(), "see_desktop": object()},
        ext_tools={"myext": [{"name": "do_thing"}],
                   "dynamic_island": [{"name": "island_read"}, {"name": "island_write"}]},
        mcp_clients={"srvA": _MCPClient({"mcp_add": {}})},
        ha_client=_ToolClient({"HassTurnOn": {}}),
        chrome_client=_ToolClient({"chrome_click": {}}),
        sql_client=_ToolClient({"sql_query": {}}),
    )


# ---------- 逐来源解析 ----------

@pytest.mark.parametrize("name,expected_source", [
    ("custom_http_weatherapi", tc.SOURCE_CUSTOM_HTTP),   # 外部族：三表皆无
    ("comfyui_txt2img", tc.SOURCE_COMFYUI),
    ("HassTurnOn", tc.SOURCE_HA),
    ("chrome_click", tc.SOURCE_CHROME_MCP),
    ("sql_query", tc.SOURCE_SQL),
    ("mcp_add", tc.SOURCE_MCP),                          # mcp/ext 已有闸（回归不破坏）
    ("myext_do_thing", tc.SOURCE_EXT),
    ("dynamic_island_island_read", tc.SOURCE_ISLAND),
    ("island_write", tc.SOURCE_ISLAND),                  # 裸名也命中（对齐 dyn_origin）
    ("read_file_tool_local", tc.SOURCE_BUILTIN),
    ("shell_tool_local", tc.SOURCE_BUILTIN),
    ("create_subtask", tc.SOURCE_TASK),
    ("ask_user_question_tool", tc.SOURCE_ASK),
])
def test_resolve_source(name, expected_source):
    spec = tc.resolve(name, _all_settings(), **_injectables())
    assert spec is not None, name
    assert spec.source == expected_source, name


def test_external_families_marked_external_and_covered():
    # 安全核心：五个零审批直通族，均被单一 resolver 覆盖且标记为 external。
    for name in ("custom_http_weatherapi", "comfyui_txt2img",
                 "HassTurnOn", "chrome_click", "sql_query"):
        spec = tc.resolve(name, _all_settings(), **_injectables())
        assert spec is not None and spec.is_external, name


def test_external_families_absent_from_three_registries():
    # 证盲区：这些名字不在 hooks / mcp / ext 任一表内（default_gate 与 dyn_origin 双盲）。
    inj = _injectables()
    hooked = set(inj["hooks"])
    mcp_names = tc._mcp_tool_names(inj["mcp_clients"])
    ext_names = set()
    for tools in inj["ext_tools"].values():
        ext_names |= {t["name"] for t in tools}
    for name in ("custom_http_weatherapi", "comfyui_txt2img"):
        assert name not in hooked and name not in mcp_names and name not in ext_names
    # HA/Chrome/SQL 工具名同样不在三表（它们独立挂载于 app_state 客户端对象）
    for name in ("HassTurnOn", "chrome_click", "sql_query"):
        assert name not in hooked and name not in mcp_names and name not in ext_names


def test_kind_per_external_source():
    inj = _injectables()
    st = _all_settings()
    assert tc.resolve("custom_http_weatherapi", st, **inj).kind == "net"
    assert tc.resolve("comfyui_txt2img", st, **inj).kind == "generation"
    assert tc.resolve("HassTurnOn", st, **inj).kind == "device"
    assert tc.resolve("chrome_click", st, **inj).kind == "browser"
    assert tc.resolve("sql_query", st, **inj).kind == "data"


def test_builtin_kind_uses_perm_cap():
    inj = _injectables()
    assert tc.resolve("shell_tool_local", {}, **inj).kind == "exec"
    assert tc.resolve("edit_file_tool_local", {}, **inj).kind == "write"
    assert tc.resolve("read_file_tool_local", {}, **inj).kind == "read"


# ---------- 门控/禁用/边界 ----------

def test_disabled_external_not_resolved():
    inj = _injectables()
    st = _all_settings()
    st["HASettings"]["enabled"] = False
    assert tc.resolve("HassTurnOn", st, **inj) is None
    st2 = _all_settings()
    st2["chromeMCPSettings"]["type"] = "internal"        # internal=CDP 走 builtin，非 chrome_mcp
    assert tc.resolve("chrome_click", st2, **inj) is None


def test_unmatched_external_client_name_is_none():
    inj = _injectables()
    assert tc.resolve("not_a_real_ha_service", _all_settings(), **inj) is None


def test_unknown_name_none():
    assert tc.resolve("totally_made_up_tool", _all_settings(), **_injectables()) is None
    assert tc.resolve("", {}, **_injectables()) is None


def test_multi_tool_use_prefix_stripped():
    spec = tc.resolve("multi_tool_use.custom_http_weatherapi", _all_settings(), **_injectables())
    assert spec is not None and spec.source == tc.SOURCE_CUSTOM_HTTP
    assert spec.name == "custom_http_weatherapi"


def test_custom_http_prefix_resolved_even_without_settings_entry():
    # 保守：任何 custom_http_ 前缀都按 custom_http 来源治理（与 dispatch 子串路由对齐）。
    spec = tc.resolve("custom_http_madeup", {}, **_injectables())
    assert spec is not None and spec.source == tc.SOURCE_CUSTOM_HTTP


def test_classify_source_returns_none_origin_for_unknown():
    src, origin = tc.classify_source("nope", {}, **_injectables())
    assert src is None and origin == ""
