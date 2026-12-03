# -*- coding: utf-8 -*-
"""S364 v4：采样六参数一等公民 + "SAP决定/引擎决定"开关。

事故背景：用户按 Qwen 官方推荐设 temperature=1.0，恰踩旧 "值==1=不发" 哨兵盲区
→ 请求不带 temperature → 引擎默认 0.7/40 接管；且 top_k 全库零发送点。
新协议：数值=显式下发（含 1.0）；null/缺失=引擎决定（键缺席，永不发 null）。
"""
import sys
import types
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # site-packages py.py shim 让位给仓库包

from py.get_setting import _migrate_sampling_control_v1  # noqa: E402
from py.model_params import effective_main_params, provider_overrides  # noqa: E402
from py.stream_gen_helpers import (SAMPLING_EXT, SAMPLING_STD,  # noqa: E402
                                   apply_role_sampling, apply_sampling_params)

_REQ_KEYS = ("temperature", "top_p", "presence_penalty")


def _req(**kw):
    d = {k: None for k in _REQ_KEYS}
    d.update(kw)
    return types.SimpleNamespace(**d)


def _eff(**kw):
    d = {k: None for k in ("temperature", "top_p", "presence_penalty",
                           "top_k", "min_p", "repetition_penalty")}
    d.update(kw)
    return d


class TestApplySamplingParams:
    def test_all_null_sends_nothing(self):
        extra, eb = {}, {}
        apply_sampling_params(extra, _req(), _eff(), eb)
        assert extra == {} and eb == {}

    def test_one_is_now_sent_explicitly(self):
        # 旧哨兵核心缺陷的反向钉：1.0 必须显式下发
        extra = {}
        apply_sampling_params(extra, _req(), _eff(temperature=1.0))
        assert extra["temperature"] == 1.0

    def test_zero_is_legal_value(self):
        extra, eb = {}, {}
        apply_sampling_params(extra, _req(), _eff(presence_penalty=0, min_p=0), eb)
        assert extra["presence_penalty"] == 0
        assert eb["min_p"] == 0

    def test_request_numeric_priority(self):
        extra = {}
        apply_sampling_params(extra, _req(temperature=0.5), _eff(temperature=1.0))
        assert extra["temperature"] == 0.5

    def test_request_one_is_explicit_too(self):
        extra = {}
        apply_sampling_params(extra, _req(top_p=1), _eff(top_p=0.95))
        assert extra["top_p"] == 1

    def test_request_none_falls_back_to_eff(self):
        extra = {}
        apply_sampling_params(extra, _req(temperature=None), _eff(temperature=0.3))
        assert extra["temperature"] == 0.3

    def test_bool_not_number(self):
        extra, eb = {}, {}
        apply_sampling_params(extra, _req(temperature=True), _eff(top_k=True), eb)
        assert "temperature" not in extra and "top_k" not in eb

    def test_ext_keys_go_to_extra_body_only(self):
        extra, eb = {}, {}
        apply_sampling_params(extra, _req(), _eff(top_k=20, repetition_penalty=1.0), eb)
        assert eb == {"top_k": 20, "repetition_penalty": 1.0}
        assert "top_k" not in extra and "repetition_penalty" not in extra

    def test_extra_body_none_tolerated(self):
        extra = {}
        apply_sampling_params(extra, _req(), _eff(top_k=20), None)
        assert extra == {}


class TestApplyRoleSampling:
    def test_std_named_ext_into_extra_body(self):
        extra = {}
        apply_role_sampling(extra, _eff(temperature=0.7, top_k=40))
        assert extra["temperature"] == 0.7
        assert extra["extra_body"] == {"top_k": 40}

    def test_existing_extra_body_merged_not_replaced(self):
        extra = {"extra_body": {"enable_thinking": False}}
        apply_role_sampling(extra, _eff(min_p=0.05))
        assert extra["extra_body"] == {"enable_thinking": False, "min_p": 0.05}

    def test_all_null_no_keys(self):
        extra = {}
        apply_role_sampling(extra, _eff())
        assert extra == {}

    def test_std_ext_key_split(self):
        assert set(SAMPLING_STD) == {"temperature", "top_p", "presence_penalty"}
        assert set(SAMPLING_EXT) == {"top_k", "min_p", "repetition_penalty"}


class TestMigrationV1:
    def test_sentinel_one_becomes_null_everywhere(self):
        s = {"temperature": 1, "top_p": 0.95,
             "reasoner": {"temperature": 1.0}, "fast": {"top_p": 1}, "vision": {"temperature": 1},
             "modelProviders": [{"params": {"temperature": 1, "top_p": 0.9}}, {"params": {}}, {}]}
        assert _migrate_sampling_control_v1(s) is True
        assert s["temperature"] is None and s["top_p"] == 0.95
        assert s["reasoner"]["temperature"] is None
        assert s["fast"]["top_p"] is None
        assert s["vision"]["temperature"] is None
        assert s["modelProviders"][0]["params"] == {"temperature": None, "top_p": 0.9}
        assert s["samplingControlMigratedV1"] is True

    def test_non_sentinel_values_untouched(self):
        s = {"temperature": 0.7, "top_p": 1.0, "reasoner": {"temperature": True}}
        _migrate_sampling_control_v1(s)
        assert s["temperature"] == 0.7
        assert s["top_p"] is None  # 1.0 float 也是哨兵
        assert s["reasoner"]["temperature"] is True  # bool 不是数字

    def test_missing_keys_stay_missing(self):
        s = {"model": "m", "reasoner": {"max_tokens": 4}}
        _migrate_sampling_control_v1(s)
        assert "temperature" not in s and "top_p" not in s
        assert "temperature" not in s["reasoner"]

    def test_idempotent_user_can_set_one_again(self):
        s = {"temperature": 1}
        assert _migrate_sampling_control_v1(s) is True
        assert s["temperature"] is None
        s["temperature"] = 1  # 用户此后显式设 1.0
        assert _migrate_sampling_control_v1(s) is False
        assert s["temperature"] == 1


class TestModelParamsNull:
    def test_main_defaults_are_engine_decide(self):
        s = {"modelProviders": [], "extra_params": []}
        eff = effective_main_params(s)
        assert eff["temperature"] is None and eff["top_p"] is None
        assert eff["presence_penalty"] is None and eff.get("top_k") is None

    def test_card_ext_override_numeric_valid(self):
        s = {"temperature": None, "modelProviders": [
            {"id": 1, "params": {"top_k": 20, "min_p": 0, "repetition_penalty": "x"}}],
            "selectedProvider": 1, "extra_params": []}
        ov = provider_overrides(s, 1)
        assert ov.get("top_k") == 20 and ov.get("min_p") == 0
        assert ov.get("repetition_penalty") is None or "repetition_penalty" not in ov


class TestTemplateDefaults:
    def test_template_null_defaults_and_ext_keys(self):
        import json
        t = json.loads((_ROOT / "config" / "settings_template.json").read_text(encoding="utf-8"))
        for seg in (t, t["fast"], t["reasoner"], t["vision"]):
            assert seg["temperature"] is None
            for k in ("presence_penalty", "top_k", "min_p", "repetition_penalty"):
                assert k not in seg or seg[k] is None


class TestWiringPins:
    def _read(self, *parts):
        return (_ROOT.joinpath(*parts)).read_text(encoding="utf-8")

    def test_no_sentinel_blocks_left(self):
        for rel in ("py/stream_engine.py", "py/stream_prep.py", "py/vision_tools.py"):
            assert "'temperature') != 1" not in self._read(*rel.split("/"))
            assert "'temperature') !=1" not in self._read(*rel.split("/"))
        ce = self._read("py", "complete_engine.py")
        assert "request.top_p != 1" not in ce
        assert "temperature=request.temperature or" not in ce

    def test_central_assembly_points(self):
        assert "apply_role_sampling(reasoner_extra, _eff_reasoner)" in self._read("py", "stream_gen_helpers.py")
        sg = self._read("py", "stream_response.py")
        assert sg.count("apply_sampling_params(extra, request, _eff_main, extra_params)") == 2
        assert "_sampling_into(extra, settings" in self._read("py", "vision_tools.py")
        srv = self._read("server.py")
        assert "**_samp," in srv and "settings.get('temperature', 0.7)" not in srv

    def test_build_stream_extras_wires_role_sampling(self):
        sg = self._read("py", "stream_gen_helpers.py")
        i = sg.index("def build_stream_extras")
        j = sg.index("return extra, reasoner_extra, _eff_main")
        assert "apply_role_sampling(reasoner_extra, _eff_reasoner)" in sg[i:j]


class TestFrontendPins:
    def _read(self, *parts):
        return (_ROOT.joinpath(*parts)).read_text(encoding="utf-8")

    def test_schema_null_preserving_restore(self):
        s = self._read("static", "js", "settings_schema.js")
        assert "NULLABLE_SAMPLING" in s
        assert "temperature: null" in s
        for k in ("presence_penalty", "top_k", "min_p", "repetition_penalty"):
            assert k in s

    def test_role_methods_present(self):
        p = self._read("static", "js", "methods", "22_providers.js")
        for frag in ("samplingRows()", "samplingOn(obj, key)", "setSamplingValue", "setSamplingNumber"):
            assert frag in p, frag

    def test_four_pages_use_switch_rows(self):
        t = self._read("static", "templates", "page_model-config.html")
        assert t.count("in samplingRows()") == 4
        for obj in ("settings", "fastSettings", "reasonerSettings", "visionSettings"):
            assert ("samplingOn(%s, row.key)" % obj) in t
        for k in ("presence_penalty", "top_k", "min_p", "repetition_penalty"):
            assert ("key: '%s'" % k) in t

    def test_i18n_keys_top_level_both_locales(self):
        import re

        def top_keys(path):
            keys, depth, started = set(), 0, False
            for line in path.read_text(encoding="utf-8").splitlines():
                code = re.sub(r"//.*$", "", line)
                if not started:
                    if re.search(r"window\.lang_\w+\s*=\s*\{", code):
                        started, depth = True, 1
                    continue
                m = re.match(r"\s+'([A-Za-z0-9_]+)'\s*:", code) if depth == 1 else None
                if m:
                    keys.add(m.group(1))
                depth += code.count("{") - code.count("}")
                if depth <= 0:
                    break
            return keys
        need = {"top_k", "min_p", "presencePenalty", "repetitionPenalty",
                "sapDecides", "engineDecides", "samplingExtHint"}
        for name in ("zh-CN.js", "en-US.js"):
            assert need <= top_keys(_ROOT / "static" / "js" / "locales" / name), name
