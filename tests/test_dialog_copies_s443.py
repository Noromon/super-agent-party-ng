# -*- coding: utf-8 -*-
"""S443: 重复弹窗副本能力对齐（防"改一漏二"漂移）。

showModelDialog/showMemoryDialog 在多个文档各有一份内联/模板副本（index.html 内联、
page_chat_dialogs、page_chat_main、page_home）；曾发生搜索框与 debug 开关只加其一。
本 pin 遍历全库副本，逐份要求能力齐备。
"""
import io
import os
import tempfile
from pathlib import Path

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s443_")

_ROOT = Path(__file__).resolve().parents[1]


def _dialog_blocks(vmodel):
    blocks = []
    files = list((_ROOT / "static").glob("*.html")) + \
        list((_ROOT / "static" / "templates").glob("*.html"))
    for f in files:
        src = io.open(f, encoding="utf-8-sig").read()
        probe = 'v-model="' + vmodel + '"'
        pos = 0
        while True:
            i = src.find(probe, pos)
            if i < 0:
                break
            start = src.rfind("<el-dialog", 0, i)
            end = src.find("</el-dialog>", i)
            assert start >= 0 and end > i, f"{f.name}: 弹窗结构异常"
            blocks.append((f.name, src[start:end]))
            pos = end
    return blocks


class TestDialogCopiesParity:
    def test_model_dialog_copies_exist(self):
        names = [n for n, _ in _dialog_blocks("showModelDialog")]
        assert len(names) >= 2, f"副本枚举异常: {names}"

    def test_all_model_dialog_copies_have_search(self):
        for name, block in _dialog_blocks("showModelDialog"):
            assert "modelDialogQuery" in block, f"{name} 缺搜索框"
            assert "filteredModelDialogProviders()" in block, f"{name} 未走过滤列表"
            assert "searchModelNoMatch" in block, f"{name} 缺无匹配提示"

    def test_all_memory_dialog_copies_have_debug_switch(self):
        names = [n for n, _ in _dialog_blocks("showMemoryDialog")]
        assert len(names) >= 2, f"副本枚举异常: {names}"
        for name, block in _dialog_blocks("showMemoryDialog"):
            assert 'v-model="memorySettings.debug"' in block, f"{name} 缺记忆调试开关"
