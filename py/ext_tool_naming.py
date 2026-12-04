# -*- coding: utf-8 -*-
"""S366：扩展 MCP 工具公告名统一加 `{ext_id}_` 前缀（纯函数模块）。

注册/调用协议仍用原名（扩展页面零改动）；前缀只发生在公告层
（tool_assembly）与反解层（tool_dispatch），使不同扩展的同名工具可被
区分，LLM 一眼识别工具归属。原名已含 `{ext_id}_` 前缀时不双加
（sap-tieba-viewer 等既有扩展自我前缀，保持原样）。
"""


def announce_name(ext_id, tool_name):
    """公告名 = {ext_id}_{tool}；已自我前缀则原样返回。"""
    ext_id = str(ext_id or "")
    tool_name = str(tool_name or "")
    if not ext_id or not tool_name:
        return tool_name
    if tool_name == ext_id or tool_name.startswith(ext_id + "_"):
        return tool_name
    return f"{ext_id}_{tool_name}"


def resolve_qualified(ext_mcp_tools, announced_name):
    """公告名反解 (ext_id, 原名)；不匹配返回 None。

    ext_mcp_tools : {ext_id: [tool_meta]} 注册表（tool['name'] 为原名）。
    """
    if not announced_name:
        return None
    for ext_id, tools in (ext_mcp_tools or {}).items():
        for tool in tools or []:
            raw = tool.get("name") if isinstance(tool, dict) else None
            if raw and announced_name == announce_name(ext_id, raw):
                return str(ext_id), raw
    return None
