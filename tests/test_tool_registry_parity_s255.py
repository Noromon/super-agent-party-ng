# build=S303
# S255：schema↔dispatch 一致性防线——S253 把 scroll_and_find/network_watch 注册进 schema
# 却漏了 server.py 两张 _TOOL_HOOKS 映射，模型看得见却一调就 [Unknown Tool]（幽灵工具），
# 整套测试却全绿。本测试静态解析钩子注册表，断言每个 cdp schema 名都真实注册。
# S356b：审批执行副本表已删（直连 _srv()._TOOL_HOOKS 单一事实源），本钉随之
# 收敛为单表钉 + 副本不得复活钉——双表漂移（S330 事故根源）从结构上不可能。
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.cdp_tool as cdp  # noqa: E402

SRC = ((ROOT / "server.py").read_text(encoding="utf-8")
       + (ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")).replace("\r\n", "\n")
AE_SRC = (ROOT / "py" / "approval_exec.py").read_text(encoding="utf-8")

# 唯一注册表：tool_hooks._build_tool_hooks() 的赋值块
# （server.py 模块级空占位 `_TOOL_HOOKS = {}` 非注册表，按含 cdp 注册过滤掉）
_ALL_BLOCKS = re.findall(r"_TOOL_HOOKS\s*=\s*\{(.*?)\n    \}", SRC, re.S)
_BLOCKS = [b for b in _ALL_BLOCKS if '"take_snapshot"' in b]


def _keys(block):
    return set(re.findall(r"[\x22\x27]([A-Za-z_][A-Za-z0-9_]*)[\x22\x27]\s*:", block))


def test_single_hooks_table_found():
    assert len(_BLOCKS) == 1, (
        f"应恰好解析到 1 张 _TOOL_HOOKS 主表，实际 {len(_BLOCKS)}（注册表结构变了要同步本测试）")


def test_no_copy_table_resurrection():
    # 审批执行必须走主表；本地副本表复活 = 漂移风险回归
    assert "_srv()._TOOL_HOOKS" in AE_SRC
    assert not re.search(r"_TOOL_HOOKS\s*=\s*\{", AE_SRC), (
        "approval_exec 出现本地 _TOOL_HOOKS 表——S356b 已删副本，请直连 _srv()._TOOL_HOOKS")


def test_all_cdp_schema_tools_are_dispatchable():
    names = [t["function"]["name"] for t in cdp.all_cdp_tools]
    assert len(names) >= 20
    keys = _keys(_BLOCKS[0])
    missing = [n for n in names if n not in keys]
    assert not missing, (
        f"_TOOL_HOOKS 主表漏注册: {missing} —— "
        "schema 有而 dispatch 无 = 幽灵工具，模型一调就 [Unknown Tool]")


def test_s253_ghost_tools_now_registered():
    assert {"scroll_and_find", "network_watch"} <= _keys(_BLOCKS[0])


def test_hooks_imports_match_mapping():
    # 映射值引用的函数名必须在同文件有对应 import/定义（防"注册了名字但没 import"）
    for m in re.finditer(r"[\x22\x27]([A-Za-z_][A-Za-z0-9_]*)[\x22\x27]\s*:\s*([A-Za-z_][A-Za-z0-9_]*)\s*[,}\n]", _BLOCKS[0]):
        key, val = m.group(1), m.group(2)
        if val in ("_fb",):  # 工厂包装另算
            continue
        assert re.search(r"\b" + re.escape(val) + r"\b", SRC), (
            f"主表键 {key} 引用 {val} 但无此符号（import 漏了？）")
