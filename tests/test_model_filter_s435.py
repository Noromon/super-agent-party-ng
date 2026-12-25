# -*- coding: utf-8 -*-
"""S435: 模型选择器搜索过滤（filterable）。

VRM/THA/外观模型选择框与 moss 音色下拉此前不支持输入过滤，模型多时只能
滚动翻找；统一补 filterable（provider 模型下拉上游已带，回归 pin 防退化）。
"""
import io
import os
import re
import tempfile
from pathlib import Path

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s435_")

_ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return io.open(_ROOT / rel, encoding="utf-8-sig").read()


def _select_tag_has(vmodel, rel):
    src = _read(rel)
    m = re.search(r'<el-select[^>]*?v-model="' + re.escape(vmodel) + r'"[^>]*?>',
                  src, re.DOTALL)
    assert m, f"select not found: {vmodel} in {rel}"
    return "filterable" in m.group(0)


class TestModelSelectorsFilterable:
    def test_vrm_deploy(self):
        assert _select_tag_has("VRMConfig.selectedModelId",
                               "static/templates/page_deploy-bot.html")

    def test_tha_deploy(self):
        assert _select_tag_has("THAConfig.selectedModelId",
                               "static/templates/page_deploy-bot.html")

    def test_new_appearance(self):
        assert _select_tag_has("newAppearanceConfig.selectedModelId",
                               "static/templates/page_role.html")

    def test_moss_voice(self):
        assert _select_tag_has("ttsSettings.mossVoice",
                               "static/templates/page_model-config.html")

    def test_provider_model_regression(self):
        # 上游能力回归：provider 模型下拉必须保持可过滤+可手输
        assert _select_tag_has("provider.modelId",
                               "static/templates/page_model-config.html")
        assert "allow-create" in _read("static/templates/page_model-config.html")
