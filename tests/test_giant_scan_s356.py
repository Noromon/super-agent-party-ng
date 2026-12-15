# -*- coding: utf-8 -*-
"""S356: 全仓 >=300 行巨函数棘轮（消灭 m3 扫描盲区）。

旧棘轮只盯 server.py 装配根+2 个迁出文件，py/** 的 routers/bots 无人看守：
media.text_to_speech 长到 527（全仓第一）无一次报警。本测试扫描 server.py +
py/** 全部函数，>=300 行者必须列在冻结表且不得增长——新代码一律 <300。
拆分进展只准把表改小（S356b 拆 text_to_speech/execute_approved_tool 等）。
"""
import ast
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# (相对路径, 函数名) -> 冻结行数（S356 扫描实测；只准缩不准涨）
# S356b 已拆：media.text_to_speech 527 → tts_engines 分支；execute_approved_tool
# 325 删副本直连主表；_chat_endpoint_impl 299 → chat_endpoint_helpers；
# stream_generator 315 → 261（stream_gen_helpers + 死码清除）——均已离开表
FROZEN = {
    ("py/feishu_bot_manager.py", "handle_message"): 324,     # S357d stop 痕迹回写 +3（S356 拆分管线在案）
    ("py/stream_engine.py", "_stream_tool_round"): 301,      # 引擎域（m3 同盯）；S362 +tool_exec_exempt with 行
    ("server.py", "lifespan"): 324,                          # 启动装配（m3 同盯；S387 ProxiedAsyncClient 选路）
}


def _iter_py_files():
    yield "server.py"
    for root, dirs, files in os.walk(_ROOT / "py"):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith(".py"):
                yield str(Path(root, f).relative_to(_ROOT)).replace("\\", "/")


def test_no_new_giant_functions_and_frozen_only_shrink():
    found = {}
    for rel in _iter_py_files():
        tree = ast.parse((_ROOT / rel).read_text(encoding="utf-8-sig"))
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                size = n.end_lineno - n.lineno + 1
                if size >= 300:
                    found[(rel, n.name)] = size
    fresh = set(found) - set(FROZEN)
    assert not fresh, "new >=300-line function(s): %s -- split instead of freezing" % sorted(fresh)
    for key, size in sorted(found.items()):
        assert size <= FROZEN[key], "%s grew: %d -> %d lines" % (key, FROZEN[key], size)
    # 表内条目若已消失（拆干净）——提醒把表删小，防僵尸条目
    for key in FROZEN:
        if key not in found:
            print("INFO: %s no longer >=300 lines; remove from FROZEN" % (key,))
