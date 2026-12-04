# -*- coding: utf-8 -*-
"""S366：扩展 MCP 工具属主登记 + 单播调用 + 无头注册判定。

属主映射：register_node_extension_mcp 时记 ext_id→ws（最后注册者为主）；
工具调用单播给属主（防多窗口宿主同一扩展时双份执行），无属主回退广播
（dynamic_island 的 Python 侧注册路径与老行为兼容）。断连清理走
forget_owner（server ws finally 循环调用）。

headless_enabled：全局开=统一开（无视单扩展开关）；全局关=单扩展开关
有效（默认关）。两开关都关=零行为变化（S366 兼容性承诺）。
"""
import asyncio
import uuid


_owner_ws = {}  # ext_id -> WebSocket（最后注册者）


def note_owner(ext_id, websocket):
    if ext_id is not None and websocket is not None:
        _owner_ws[str(ext_id)] = websocket


def forget_owner(ext_id):
    _owner_ws.pop(str(ext_id or ""), None)


def get_owner(ext_id):
    return _owner_ws.get(str(ext_id or ""))


async def call_tool(ext_id, tool_name, tool_params, ws_manager, mcp_call_results,
                    timeout=30.0):
    """单播属主（无主回退广播）。语义与原 call_node_extension_tool 一致：
    call_id future 等待，30s 超时，结果字符串化。"""
    call_id = str(uuid.uuid4())
    future = asyncio.Future()
    mcp_call_results[call_id] = future
    msg = {"type": "call_mcp_tool",
           "data": {"ext_id": ext_id, "tool_name": tool_name,
                    "tool_params": tool_params, "call_id": call_id}}
    owner = get_owner(ext_id)
    try:
        if owner is not None:
            await ws_manager.send_json(msg, owner)
        else:
            await ws_manager.broadcast(msg)
        return str(await asyncio.wait_for(future, timeout=timeout))
    except asyncio.TimeoutError:
        return f"调用扩展 {ext_id} 的工具 {tool_name} 超时"
    finally:
        mcp_call_results.pop(call_id, None)


def headless_enabled(settings, ext_id):
    s = settings or {}
    if s.get("extMcpAutoRegister"):
        return True
    per = s.get("extensionMcpHeadless")
    return bool(isinstance(per, dict) and per.get(str(ext_id)))
