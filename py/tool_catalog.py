# -*- coding: utf-8 -*-
"""S411：统一工具目录（单一来源解析层 / shadow，Phase0 零接线）。

本模块只读不改变任何既有行为：它为「全框架所有工具来源」提供**唯一**的名字→
ToolSpec 解析（来源 / 能力类 / 审批原因串），供后续阶段：
  - Phase1 用 `classify_source`/`EXTERNAL_SOURCES` 给此前零审批直通的外部族
    （custom_http/comfyui/HA/ChromeMCP/SQL）施加统一 authorize；
  - Phase2 用 `resolve` 取代散落的「名字∈某注册表」判定，统一执行漏斗。

设计原则（用户决策）：**Provider 聚合**——schema 常量仍留在各域文件，本模块只在
逻辑上聚合「谁属于哪个来源」，不物理搬迁 schema。所有运行期事实源（_TOOL_HOOKS /
node_ext_mcp_tools / app_state.mcp_client_list / app_state.HA_client / ChromeMCP_client
/ sql_client）经依赖注入覆盖（默认惰性读取活实例），使本模块可独立单测。

单一事实源对齐：来源判定与 `gov_gates.dyn_origin`（仅 ext/mcp）、`default_gate`（仅
_TOOL_HOOKS）现有成员制严格一致并**补全**它们漏掉的外部族——这正是审计确证的盲区。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

# ---------- 来源标签（唯一枚举） ----------
SOURCE_BUILTIN = "builtin"          # 内置静态执行表 _TOOL_HOOKS
SOURCE_MCP = "mcp"                  # settings['mcpServers'] → app_state.mcp_client_list
SOURCE_EXT = "ext"                  # Node 扩展 node_ext_mcp_tools（排除 dynamic_island）
SOURCE_ISLAND = "island"            # dynamic_island（伪装成扩展，S393 ISLAND_ASK 管理）
SOURCE_CUSTOM_HTTP = "custom_http"  # settings['custom_http'] 内联条目
SOURCE_COMFYUI = "comfyui"          # settings['workflows'] ComfyUI 工作流
SOURCE_HA = "home_assistant"        # app_state.HA_client
SOURCE_CHROME_MCP = "chrome_mcp"    # app_state.ChromeMCP_client（external 模式；internal=CDP=builtin）
SOURCE_SQL = "sql"                  # app_state.sql_client
SOURCE_TASK = "task"                # 任务中心四件套
SOURCE_ASK = "ask"                  # ask_user_question_tool

# 治理重点：这些来源此前不经任何审批闸（tool_dispatch.py:126/136/150/154/158 直通）。
# Phase1 起，default/auto-approve 模式下经统一 authorize 送审（yolo 整族豁免）。
EXTERNAL_SOURCES = frozenset({
    SOURCE_CUSTOM_HTTP, SOURCE_COMFYUI, SOURCE_HA, SOURCE_CHROME_MCP, SOURCE_SQL,
})

# 特殊内置名（与执行特判 tool_hooks.py:800 及 ask_flow 拦截一致）
_TASK_TOOL_NAMES = frozenset({
    "create_subtask", "query_task_progress", "cancel_subtask", "finish_task",
})
_ASK_TOOL_NAMES = frozenset({"ask_user_question_tool"})

# 来源→粗能力类（供 authorize 策略派发；与 tool_taxonomy 正交互补——taxonomy 是
# 提示词分类，这里是授权能力类。外部族按来源定性，内置族用 perm_cap/classify 推导。）
_SOURCE_KIND = {
    SOURCE_CUSTOM_HTTP: "net",      # 任意 HTTP egress / SSRF
    SOURCE_COMFYUI: "generation",   # 生成（低风险，但用户决策：仍送审）
    SOURCE_HA: "device",            # 物理智能家居设备
    SOURCE_CHROME_MCP: "browser",   # 真实登录浏览器
    SOURCE_SQL: "data",             # 任意 SQL 执行
    SOURCE_MCP: "external",
    SOURCE_EXT: "external",
    SOURCE_ISLAND: "island",
    SOURCE_TASK: "orchestration",
    SOURCE_ASK: "interactive",
}


@dataclass(frozen=True)
class ToolSpec:
    """一个工具实例的规范化描述（跨来源统一）。Phase0 仅承载解析结果。"""
    name: str
    source: str
    kind: str
    origin: str = ""                                  # 审批原因用来源串（如 'custom_http:foo'）
    meta: Dict[str, Any] = field(default_factory=dict)  # 预留（Phase2 放 schema/adapter）

    @property
    def is_external(self) -> bool:
        return self.source in EXTERNAL_SOURCES


# ---------- 运行期事实源惰性读取（可被 injectables 覆盖，便于单测） ----------
def _runtime_hooks() -> Dict[str, Any]:
    try:
        from py.srv_ref import srv as _srv
        return _srv()._TOOL_HOOKS or {}
    except Exception:
        return {}


def _runtime_ext_tools() -> Dict[str, Any]:
    try:
        from py.srv_ref import srv as _srv
        return getattr(_srv(), "node_ext_mcp_tools", {}) or {}
    except Exception:
        return {}


def _runtime_registries() -> Dict[str, Any]:
    try:
        from py import app_state
        return {
            "mcp_clients": getattr(app_state, "mcp_client_list", {}) or {},
            "ha_client": getattr(app_state, "HA_client", None),
            "chrome_client": getattr(app_state, "ChromeMCP_client", None),
            "sql_client": getattr(app_state, "sql_client", None),
        }
    except Exception:
        return {"mcp_clients": {}, "ha_client": None, "chrome_client": None, "sql_client": None}


def _mcp_tool_names(mcp_clients: Any) -> set:
    names = set()
    for mc in (mcp_clients or {}).values():
        try:
            conn = getattr(mc, "_conn", None)
            tools_map = getattr(conn, "tools", None) or {}
            if isinstance(tools_map, dict):
                names |= set(tools_map.keys())
            else:
                names |= set(tools_map)
        except Exception:
            continue
    return names


def _client_tool_names(client: Any) -> set:
    try:
        t = getattr(client, "_tools", None) or {}
        return set(t.keys() if isinstance(t, dict) else t)
    except Exception:
        return set()


def _builtin_kind(name: str) -> str:
    try:
        from py import tool_taxonomy
        cap = tool_taxonomy.perm_cap(name)
        if cap in ("x", "d"):
            return "exec"
        if cap == "w":
            return "write"
        if cap == "r":
            return "read"
        cat = tool_taxonomy.classify(name)
        if cat in ("browse",):
            return "browse"
        if cat in ("web_search",):
            return "net"
        if cat == "settings_admin":
            return "setting"
        return "builtin"
    except Exception:
        return "builtin"


def _ext_match(name: str, ext_tools: Any):
    """命中返回 (ext_id, is_island)，否则 None。逻辑对齐 gov_gates.dyn_origin。"""
    if not name:
        return None
    try:
        from py.ext_tool_naming import announce_name
    except Exception:
        announce_name = None
    for ext_id, tools in list((ext_tools or {}).items()):
        is_island = str(ext_id) == "dynamic_island"
        for t in tools or []:
            tn = t.get("name") if isinstance(t, dict) else None
            if not tn:
                continue
            if tn == name or (announce_name and announce_name(ext_id, tn) == name):
                return str(ext_id), is_island
    return None


def classify_source(name: str, settings: Optional[dict] = None, *,
                    hooks: Optional[dict] = None,
                    ext_tools: Optional[dict] = None,
                    mcp_clients: Optional[dict] = None,
                    ha_client: Any = None,
                    chrome_client: Any = None,
                    sql_client: Any = None):
    """name → (source, origin) 或 (None, "")。单一来源判定，补全 dyn_origin/default_gate 漏掉的外部族。

    判定顺序（避免歧义）：特殊内置名 → 外部前缀族(custom_http/comfyui) →
    外部客户端族(HA/Chrome/SQL) → mcp → ext/island → builtin(_TOOL_HOOKS) → None。
    注：外部族前缀判定用 startswith（与 dispatch 子串路由一致的保守超集），使任何
    冒用该前缀的名字都被当作该外部来源治理。"""
    if not name:
        return None, ""
    name = str(name)
    s = settings or {}

    # 0. 多工具前缀剥离（与 dispatch_external_tool / tool_allowlist._normalized 对齐）
    bare = name.replace("multi_tool_use.", "") if "multi_tool_use." in name else name

    # 1. 特殊内置名
    if bare in _ASK_TOOL_NAMES:
        return SOURCE_ASK, "ask"
    if bare in _TASK_TOOL_NAMES:
        return SOURCE_TASK, "task"

    # 1b. S422d：内置保留名胜出——命中内置执行表(_TOOL_HOOKS)一律判内置（执行器唯一
    # 权威执行表）。此前 mcp 先于 builtin，外置源暴露与内置同名工具时治理判 mcp、
    # 执行器却跑内置 hook（来源倒挂 / 展示一个执行另一个）。外置同名工具在公告层已加
    # mcp__ 前缀消歧义（见 tool_name_ns），不会以裸名冒充内置走到此处。
    _hk = hooks if hooks is not None else _runtime_hooks()
    if bare in _hk:
        return SOURCE_BUILTIN, "builtin"

    # 2. 外部前缀族（settings 驱动内联公告名）
    if bare.startswith("custom_http_") or "custom_http_" in bare:
        return SOURCE_CUSTOM_HTTP, "custom_http"
    if bare.startswith("comfyui_") or "comfyui_" in bare:
        return SOURCE_COMFYUI, "comfyui"

    # 3. 外部客户端族（enabled + 客户端 _tools 成员）
    if s.get("HASettings", {}).get("enabled"):
        _ha = _client_tool_names(ha_client if ha_client is not None else _runtime_registries()["ha_client"])
        if bare in _ha:
            return SOURCE_HA, "home_assistant"
    _cm = s.get("chromeMCPSettings", {}) or {}
    if _cm.get("enabled") and _cm.get("type") == "external":
        _cr = _client_tool_names(chrome_client if chrome_client is not None else _runtime_registries()["chrome_client"])
        if bare in _cr:
            return SOURCE_CHROME_MCP, "chrome_mcp"
    if s.get("sqlSettings", {}).get("enabled"):
        _sq = _client_tool_names(sql_client if sql_client is not None else _runtime_registries()["sql_client"])
        if bare in _sq:
            return SOURCE_SQL, "sql"

    # 4. mcp 客户端族（与 dyn_origin 严格一致）
    _mc = mcp_clients if mcp_clients is not None else _runtime_registries()["mcp_clients"]
    # S422d：消歧义公告名 mcp__<tag>__X 归 mcp（执行/治理侧按注册表反解回 server/原名）
    if bare.startswith("mcp__"):
        from py.tool_name_ns import mcp_resolve_original, reserved_builtin_names
        if mcp_resolve_original(_mc, bare, reserved_builtin_names(_hk)) is not None:
            return SOURCE_MCP, "mcp"
    if bare in _mcp_tool_names(_mc):
        return SOURCE_MCP, "mcp"

    # 5. ext / island（与 dyn_origin 一致；island 单列）
    _ext = ext_tools if ext_tools is not None else _runtime_ext_tools()
    m = _ext_match(bare, _ext)
    if m:
        ext_id, is_island = m
        return (SOURCE_ISLAND if is_island else SOURCE_EXT), f"ext:{ext_id}"

    # 6. 内置静态执行表
    _hk = hooks if hooks is not None else _runtime_hooks()
    if bare in _hk:
        return SOURCE_BUILTIN, "builtin"

    return None, ""


def resolve(name: str, settings: Optional[dict] = None, **injectables) -> Optional[ToolSpec]:
    """name → ToolSpec（含来源/能力类/origin）。未解析到任何来源返回 None。

    这是 Phase2 执行漏斗将调用的唯一解析入口；Phase0 仅暴露，未接线。"""
    source, origin = classify_source(name, settings, **injectables)
    if source is None:
        return None
    bare = str(name).replace("multi_tool_use.", "")
    kind = _SOURCE_KIND.get(source) or _builtin_kind(bare)
    return ToolSpec(name=bare, source=source, kind=kind, origin=origin)
