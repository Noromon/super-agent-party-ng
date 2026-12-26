# -*- coding: utf-8 -*-
"""S442: 记忆观测正控（系统设置页）+ 重复弹窗对齐 + 选模型弹窗/服务页搜索。

背景：memorySettings.debug 是全局设置，曾只挂 chat 版🧠弹窗（home 副本缺）；
现系统设置页为正控，两弹窗均有快捷开关；模型选择弹窗与模型服务页提供搜索过滤。
"""
import io
import os
import re
import tempfile
from pathlib import Path

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s442_")

_ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return io.open(_ROOT / rel, encoding="utf-8-sig").read()


_SWITCH_RE = re.compile(
    r'<el-switch[^>]*?v-model="memorySettings\.debug"[^>]*?@change="autoSaveSettings"',
    re.DOTALL)


class TestMemoryDebugEntries:
    def test_system_page_has_master_switch(self):
        src = _read("static/templates/page_system.html")
        assert _SWITCH_RE.search(src), "系统设置页缺少 memorySettings.debug 正控开关"
        assert "memoryDebugNotice" in src and "memoryDebugLabel" in src

    def test_home_dialog_has_switch_parity(self):
        home = _read("static/templates/page_home.html")
        chat = _read("static/templates/page_chat_main.html")
        assert bool(_SWITCH_RE.search(home)), "home 记忆弹窗缺开关（与 chat 版失配）"
        assert bool(_SWITCH_RE.search(chat)), "chat 记忆弹窗开关退化"

    def test_i18n_keys_both_locales(self):
        zh = _read("static/js/locales/zh-CN.js")
        en = _read("static/js/locales/en-US.js")
        for key in ("memoryDebugNotice", "searchModelFilter", "searchModelNoMatch"):
            assert f"'{key}'" in zh and f"'{key}'" in en, key


class TestModelSearch:
    def test_chat_model_dialog_search(self):
        src = _read("static/templates/page_chat_dialogs.html")
        assert 'v-model="modelDialogQuery"' in src
        assert "filteredModelDialogProviders()" in src
        assert 't(\'searchModelNoMatch\')' in src

    def test_provider_page_search_toggle_only(self):
        src = _read("static/templates/page_model-config.html")
        assert 'v-model="providerCardQuery"' in src
        assert 'v-show="providerMatchesQuery(provider)"' in src
        # 卡片网格仍遍历原数组（index 语义保留，removeProvider/copyProvider 不受影响）
        assert re.search(r'v-for="\(provider, index\) in modelProviders" '
                         r'v-show="providerMatchesQuery\(provider\)"', src)

    def test_methods_and_data_keys_registered(self):
        methods = _read("static/js/methods/22_providers.js")
        for fn in ("providerMatchesQuery(p)", "providerCardNoMatch()",
                   "filteredModelDialogProviders()"):
            assert fn in methods, fn
        assert "modelDialogQuery: ''" in _read("static/js/data/00_ui_core.js")
        assert "providerCardQuery: ''" in _read("static/js/data/20_brain_settings.js")
