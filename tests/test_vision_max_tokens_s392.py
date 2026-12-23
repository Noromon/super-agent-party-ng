# S392：二手视觉/屏幕旁观统一输出上限单键 vision.max_tokens
import asyncio
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s392"))

from py.get_setting import vision_max_kwargs, vision_max_tokens  # noqa: E402


# ---------- helper 语义 ----------

def test_helper_default_and_override():
    assert vision_max_tokens({}) == 8192
    assert vision_max_tokens(None) == 8192
    assert vision_max_tokens({"max_tokens": None}) == 8192
    assert vision_max_tokens({"max_tokens": "abc"}) == 8192
    assert vision_max_tokens({"max_tokens": 777}) == 777
    assert vision_max_tokens({"max_tokens": "4096"}) == 4096


def test_helper_zero_means_no_limit():
    assert vision_max_tokens({"max_tokens": 0}) is None
    assert vision_max_kwargs({"max_tokens": 0}) == {}
    assert vision_max_kwargs({}) == {"max_tokens": 8192}


# ---------- _sampling_into 装配（vision_tools 全部二手 create 的共同入口） ----------

def _settings(vmt="__unset__", vision_enabled=True):
    v = {"enabled": vision_enabled, "api_key": "k", "base_url": "http://v/v1", "model": "vm"}
    if vmt != "__unset__":
        v["max_tokens"] = vmt
    return {"vision": v, "unifiedModel": False, "api_key": "k", "base_url": "http://m/v1",
            "model": "mm", "max_tokens": 32000}


def test_sampling_into_caps_both_branches():
    from py.vision_tools import _sampling_into

    e = {}
    _sampling_into(e, _settings(), "vision")
    assert e["max_tokens"] == 8192
    e2 = {}
    _sampling_into(e2, _settings(), None)  # 主模型回退分支同键管控
    assert e2["max_tokens"] == 8192
    e3 = {}
    _sampling_into(e3, _settings(vmt=0), "vision")
    assert "max_tokens" not in e3 and "max_completion_tokens" not in e3  # 0=无上限不下发
    e4 = {}
    _sampling_into(e4, _settings(vmt=777), None)
    assert e4["max_tokens"] == 777


# ---------- 端到端：analyze_image 两分支都带 max_tokens ----------

class _Resp:
    def __init__(self, text):
        self.choices = [type("C", (), {"message": type("M", (), {"content": text})()})()]


class _Capt:
    def __init__(self, holder):
        self.h = holder

    async def create(self, **kw):
        self.h.update(kw)
        return _Resp("ok")


class _Client:
    def __init__(self, *a, **k):
        self.chat = type("Ch", (), {"completions": _Capt(self.holder)})()


def _run_analyze(monkeypatch, settings):
    import py.vision_tools as vt

    holder = {}

    class C:
        def __init__(self, *a, **k):
            self.chat = type("Ch", (), {"completions": _Capt(holder)})()

    async def _b64(u, *a, **k):
        return "QUJD"

    async def _mt(u, b):
        return "image/png"

    async def _ls():
        return settings

    monkeypatch.setattr(vt, "AsyncOpenAI", C)
    monkeypatch.setattr(vt, "get_image_base64", _b64)
    monkeypatch.setattr(vt, "get_image_media_type", _mt)
    monkeypatch.setattr(vt, "load_settings", _ls)
    out = asyncio.run(vt.analyze_image("http://x/a.png", "看什么"))
    return out, holder


def test_analyze_image_vision_branch_capped(monkeypatch):
    out, cap = _run_analyze(monkeypatch, _settings())
    assert out == "ok"
    assert cap.get("max_tokens") == 8192
    assert cap.get("model") == "vm"


def test_analyze_image_fallback_branch_capped(monkeypatch):
    out, cap = _run_analyze(monkeypatch, _settings(vision_enabled=False))
    assert out == "ok"
    assert cap.get("max_tokens") == 8192
    assert cap.get("model") == "mm"


def test_analyze_image_zero_no_limit(monkeypatch):
    out, cap = _run_analyze(monkeypatch, _settings(vmt=0))
    assert out == "ok"
    assert "max_tokens" not in cap


# ---------- 源码钉：覆盖面与 UI ----------

def test_all_secondhand_creates_wired():
    src = open(os.path.join(_ROOT, "py", "vision_tools.py"), encoding="utf-8").read()
    assert src.count("_sampling_into(extra") == 10  # 9 处装配 + 1 定义
    assert src.count(".create(") == 9  # 二手 create 全部经 _sampling_into（见 S392 注释）
    assert "S392" in src


def test_watcher_uses_shared_key():
    src = open(os.path.join(_ROOT, "py", "screen_watcher.py"), encoding="utf-8").read()
    assert "vision_max_kwargs(vision)" in src
    assert "or 2048" not in src


def test_ui_present():
    html = open(os.path.join(_ROOT, "static/templates/page_model-config.html"),
                encoding="utf-8").read()
    assert 'v-model="visionSettings.max_tokens"' in html
    assert "visionMaxTokensHint" in html
    for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
        assert "visionMaxTokensHint" in open(os.path.join(_ROOT, loc), encoding="utf-8").read()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
