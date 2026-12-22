# build=S420b
"""S420b 守卫：未知工具纠错候选池 = 本轮声明集。

C-19 纠错提示的「最接近的可用工具」若来自全局钩子池，会建议本轮未声明的工具名
→ 模型照调 → 被 S404 拒 → 纠错螺旋。S420b 把候选池交集 tool_allowlist.current()，
建议名恒 ⊆ 声明集（未绑定=不约束，回退旧状）。镜像 tool_call_guard 的声明集匹配。"""
import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # 清除 site-packages 的 py.py 遮蔽（与其余测试同法）

from py import tool_allowlist as ta  # noqa: E402
from py import tool_dispatch as td  # noqa: E402


async def _noop(*a, **k):
    return ""


def _names_in(s: str):
    m = re.search(r"最接近的可用工具：([^。]+)。", s)
    return set() if not m else {x.strip() for x in m.group(1).split(",")}


def _clean(monkeypatch):
    monkeypatch.setattr(td.app_state, "mcp_client_list", {}, raising=False)


def test_suggestions_are_declared_variant_only(monkeypatch):
    _clean(monkeypatch)
    hooks = ["edit_file_patch_tool_local", "edit_file_tool_local"]
    ta.bind_from_tools([{"function": {"name": "edit_file_patch_tool_local"}}])
    try:
        out = asyncio.run(td.dispatch_unknown_tool("edit_file_patch_tool", {}, hooks, {}, _noop))
        assert _names_in(out) == {"edit_file_patch_tool_local"}  # 未声明的 edit_file_tool_local 已剔除
    finally:
        ta.bind_from_tools(None)


def test_undeclared_hook_excluded_from_suggestions(monkeypatch):
    _clean(monkeypatch)
    hooks = ["edit_file_tool_local"]  # 全局钩子里有，但本轮未声明
    ta.bind_from_tools([{"function": {"name": "edit_file_patch_tool_local"}}])
    try:
        out = asyncio.run(td.dispatch_unknown_tool("edit_file_tool_local", {}, hooks, {}, _noop))
        assert "edit_file_tool_local" not in _names_in(out)  # 未声明近似名不再被建议
    finally:
        ta.bind_from_tools(None)


def test_unbound_keeps_legacy_pool(monkeypatch):
    _clean(monkeypatch)
    ta.bind_from_tools(None)  # 未绑定=不约束 → 候选池回退全局钩子
    out = asyncio.run(td.dispatch_unknown_tool("edit_file_tool_local", {}, ["edit_file_tool_local"], {}, _noop))
    assert "edit_file_tool_local" in _names_in(out)
