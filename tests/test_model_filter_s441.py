# -*- coding: utf-8 -*-
"""S441: 弹窗/各页模型·音色·角色卡类下拉统一带 filterable + 提取管线 [MemDbg]。

遍历 pin：任何 v-model 命中模型/音色/角色卡族的 el-select 必须带 filterable；
提取观测：memorySettings.debug 开启时 run_round 输出 extract_* 日志，关闭/缺省零输出。
"""
import hashlib
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

import numpy as np

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s441_")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import sap_extract  # noqa: E402
from py.sap_mem import SapMem, SapMemFacade  # noqa: E402

MODELISH = re.compile(
    r"(selectedMemory|selectedModelId|selectedProvider|modelId|llm_model|pollinations_model"
    r"|mossVoice|edgettsVoice|danmakuVoice|segmentVoiceEditBuffer|azureVoice|googleVoice"
    r"|volcResourceId|baiduSecretKey|minimaxGroupId|xunfeiApiSecret|fishApiKey"
    r"|fontPxModel|codeFontPxModel)")

_SELECT_RE = re.compile(r'<el-select\b[^>]*?>', re.DOTALL)
_VMODEL_RE = re.compile(r'v-model="([^"]+)"')


def _violations():
    bad = []
    for f in (_ROOT / "static" / "templates").glob("page_*.html"):
        src = f.read_text(encoding="utf-8-sig")
        for tag in _SELECT_RE.finditer(src):
            m = _VMODEL_RE.search(tag.group(0))
            if m and MODELISH.search(m.group(1)) and "filterable" not in tag.group(0):
                bad.append((f.name, m.group(1)))
    return bad


class TestModelishSelectorsFilterable:
    def test_no_modelish_select_without_filterable(self):
        assert _violations() == []

    def test_s441_targets_present_and_filterable(self):
        seen = set()
        for f in (_ROOT / "static" / "templates").glob("page_*.html"):
            src = f.read_text(encoding="utf-8-sig")
            for tag in _SELECT_RE.finditer(src):
                m = _VMODEL_RE.search(tag.group(0))
                if m and MODELISH.search(m.group(1)) and "filterable" in tag.group(0):
                    seen.add(m.group(1))
        for want in ("memorySettings.selectedMemory", "discordBotConfig.llm_model",
                     "slackBotConfig.llm_model", "segmentVoiceEditBuffer[idx]",
                     "liveConfig.danmakuVoice", "text2imgSettings.pollinations_model",
                     "ttsSettings.edgettsVoice", "newTTSConfig.mossVoice",
                     "newTTSConfig.edgettsVoice", "fontPxModel", "codeFontPxModel"):
            assert want in seen, f"missing filterable select: {want}"

    def test_memory_dialog_selector_has_filterable(self):
        src = (_ROOT / "static" / "templates" / "page_chat_main.html").read_text(encoding="utf-8-sig")
        for tag in _SELECT_RE.finditer(src):
            if 'v-model="memorySettings.selectedMemory"' in tag.group(0):
                assert "filterable" in tag.group(0)
                return
        raise AssertionError("memory dialog select not found")


D = 16


def fake_embed(texts):
    out = []
    for t in texts:
        seed = int.from_bytes(hashlib.sha256(str(t).encode("utf-8")).digest()[:8], "big")
        out.append(np.random.default_rng(seed).standard_normal(D).astype("float32"))
    return out


class _StubLLM:
    def __init__(self, reply_extract, reply_decide):
        self.calls = []
        self.replies = [(reply_extract, reply_decide)]

    def __call__(self, prompt):
        self.calls.append(prompt)
        return self.replies[0][0 if "记忆提取器" in prompt else 1]


class _BoomLLM:
    def __init__(self, at_extract=True):
        self.at_extract = at_extract

    def __call__(self, prompt):
        if ("记忆提取器" in prompt) == self.at_extract:
            raise RuntimeError("boom")
        return "NONE"


def _s(debug):
    return {"memorySettings": {"debug": debug}}


class TestExtractMemdbg:
    def test_debug_on_logs_full_trail(self, tmp_path, caplog):
        sm = SapMem(str(tmp_path / "sapmem.db"), fake_embed, "stub@x")
        llm = _StubLLM("用户搬到海川", "ADD|用户搬到海川")
        with caplog.at_level(logging.DEBUG, logger="app"):
            out = sap_extract.run_round(sm, "我搬到海川了", "好的",
                                        llm_fn=llm, settings=_s(True))
        assert out["applied"] == 1
        text = caplog.text
        for frag in ("[MemDbg] extract_start", "[MemDbg] extract_facts n=1",
                     "[MemDbg] extract_candidates existing=0",
                     "[MemDbg] extract_ops n=1", "[MemDbg] extract_done"):
            assert frag in text, f"missing: {frag}"
        assert "用户搬到海川" in text  # 预览透出内容

    def test_debug_off_and_none_silent(self, tmp_path, caplog):
        sm = SapMem(str(tmp_path / "sapmem.db"), fake_embed, "stub@x")
        with caplog.at_level(logging.DEBUG, logger="app"):
            sap_extract.run_round(sm, "u", "r", llm_fn=_StubLLM("NONE", "x"),
                                  settings=_s(False))
            sap_extract.run_round(sm, "u", "r", llm_fn=_StubLLM("NONE", "x"))
        assert "[MemDbg]" not in caplog.text

    def test_error_path_logged_and_raised(self, tmp_path, caplog):
        sm = SapMem(str(tmp_path / "sapmem.db"), fake_embed, "stub@x")
        with caplog.at_level(logging.DEBUG, logger="app"):
            try:
                sap_extract.run_round(sm, "u", "r", llm_fn=_BoomLLM(True),
                                      settings=_s(True))
                raise AssertionError("must re-raise")
            except RuntimeError:
                pass
        assert "[MemDbg] extract_error stage=facts" in caplog.text

    def test_facade_passes_settings(self, tmp_path, monkeypatch):
        captured = {}

        def fake_run_round(sm, user, reply, llm_fn=None, settings=None, **kw):
            captured["settings"] = settings
            return {"facts": 0, "applied": 0, "skipped": []}

        monkeypatch.setattr(sap_extract, "run_round", fake_run_round)
        facade = SapMemFacade(None, {}, {"memorySettings": {"debug": True}})
        facade.add([{"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "hello"}], infer=True)
        assert captured["settings"] == {"memorySettings": {"debug": True}}
