# -*- coding: utf-8 -*-
"""S422d：跨源工具名消歧义（仅处理与「内置保留名」相撞的外置源名 / T2#3）。

内置执行表 `_TOOL_HOOKS` 的键是「保留名」——它是执行器唯一权威执行表。此前
`classify_source` 把 mcp 排在 builtin 之前：某 MCP server 暴露与内置同名的工具
（如 read_file_tool_local）时，治理判定为 mcp、执行器却跑内置 hook——「展示一个、
执行另一个」的来源倒挂，且公告层同名重复声明。

策略（用户决策：内置保留名胜出，外置源重命名以消歧义）：
- 保留名一律归内置（classify_source 早判）。
- 外置源(MCP)若原始名撞保留名，公告时加 `mcp__<tag>__` 前缀消歧义；内置胜出、
  外置仍可以唯一公告名被模型调用。
- 执行/治理侧按 MCP 注册表**反解**回 (server, 原名) 调用与判源；server 名无需可逆
  净化（正反两侧都用同一函数重算比对，避免任意 server 名的可逆性问题）。

纯函数、零外部依赖（仅 hashlib），供 tool_assembly / tool_catalog / tool_dispatch /
gov_gates 共用，无循环导入。
"""
import hashlib


def reserved_builtin_names(hooks) -> set:
    """内置保留名集合 = 执行表键集。"""
    try:
        return set((hooks or {}).keys())
    except Exception:  # noqa: BLE001
        return set()


def _server_tag(server_name) -> str:
    return hashlib.md5(str(server_name).encode("utf-8")).hexdigest()[:8]


def mcp_announce_name(server_name, tool_name, reserved) -> str:
    """MCP 工具公告名：原始名撞内置保留名 → 加 `mcp__<tag>__` 前缀消歧义；否则原名。

    非破坏：绝大多数 MCP 工具（不撞保留名）公告名不变，行为零漂移。
    """
    tool_name = str(tool_name or "")
    if not tool_name or tool_name not in (reserved or ()):
        return tool_name
    return f"mcp__{_server_tag(server_name)}__{tool_name}"


def mcp_resolve_original(mcp_clients, announced, reserved):
    """消歧义公告名反解 (server_name, original_name)；非 `mcp__` 前缀或未命中返回 None。

    遍历 MCP 注册表用同一 mcp_announce_name 重算比对——不要求 server 名可逆净化。
    """
    a = str(announced or "")
    if not a.startswith("mcp__"):
        return None
    reserved = reserved or ()
    for server_name, mc in (mcp_clients or {}).items():
        conn = getattr(mc, "_conn", None)
        tools_map = getattr(conn, "tools", None) or {}
        names = tools_map.keys() if isinstance(tools_map, dict) else tools_map
        for raw in (names or []):
            if mcp_announce_name(server_name, raw, reserved) == a:
                return str(server_name), str(raw)
    return None
