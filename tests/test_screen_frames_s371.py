# -*- coding: utf-8 -*-
"""S371 pins：发言多帧三模式（single/burstBefore/burstAfter）——爆发采样去重、
B/C 相位接线、BehaviorItem.screen_images 透传、CE 多图注入、设置/UI/i18n。"""
import asyncio
import sys
import types
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from py import screen_speak  # noqa: E402
from py.screen_watcher import (ScreenWatcher, compute_ahash,  # noqa: E402
                               encode_jpeg_data_uri)
from py.vision_tools import _attach_screen_image_for_behavior  # noqa: E402

SW = (_ROOT / "py" / "screen_watcher.py").read_text(encoding="utf-8")


def _img(color):
    return Image.new("RGB", (24, 16), color)


async def _nosleep(_):
    return None


@pytest.fixture()
def fast_sleep(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _nosleep)


def _w(**speak):
    w = ScreenWatcher()          # 单例（模块级已 _inited）——逐测重置 config
    w.config = {"speak": dict(speak), "maxImageWidth": 768}
    return w


class TestBurstCfg:
    def test_defaults_single(self):
        assert _w()._burst_cfg() == ("single", 5, 1.0)

    def test_invalid_mode_falls_single(self):
        assert _w(frameMode="weird")._burst_cfg()[0] == "single"
        assert _w(frameMode="burstBefore")._burst_cfg()[0] == "burstBefore"
        assert _w(frameMode="burstAfter")._burst_cfg()[0] == "burstAfter"

    def test_clamps(self):
        assert _w(frameCount=0, frameStepSeconds=0.01)._burst_cfg()[1:] == (2, 0.3)
        assert _w(frameCount=99, frameStepSeconds=9)._burst_cfg()[1:] == (8, 3.0)


class TestSampleBurst:
    def test_adjacent_dedup_and_last(self, fast_sleep):
        w = _w(frameCount=4, frameStepSeconds=0.5)
        seq = [_img("red"), _img("blue"), _img("blue"), _img("blue")]
        w._grab = lambda: seq.pop(0)
        frames, last = asyncio.run(w._sample_burst(first_img=_img("green")))
        # i0=green 收，i1=red 收，i2=blue 收，i3=blue 相邻重复跳过
        assert len(frames) == 3
        assert compute_ahash(last) == compute_ahash(_img("blue"))
        assert frames[0] == encode_jpeg_data_uri(_img("green"), 768).split(",", 1)[1]

    def test_static_screen_degrades_to_one(self, fast_sleep):
        w = _w(frameCount=5)
        w._grab = lambda: _img("red")
        frames, last = asyncio.run(w._sample_burst())
        assert len(frames) == 1 and compute_ahash(last) == compute_ahash(_img("red"))

    def test_no_first_img_captures_all(self, fast_sleep):
        w = _w(frameCount=3, frameStepSeconds=0.3)
        grabbed = []
        cols = ("red", "green", "blue")   # 纯色帧 aHash 恒 0——去重键含 RGB 均值

        def grab():
            im = _img(cols[len(grabbed) % 3])
            grabbed.append(im)
            return im
        w._grab = grab
        frames, last = asyncio.run(w._sample_burst())
        assert len(grabbed) == 3 and len(frames) == 3
        assert last is grabbed[-1]


class TestBehaviorItem:
    def _item(self, **kw):
        from py.behavior_engine import BehaviorAction, BehaviorItem, BehaviorTrigger
        return BehaviorItem(enabled=True, trigger=BehaviorTrigger(type="screenEvent"),
                            action=BehaviorAction(type="prompt", prompt="p"), **kw)

    def test_default_empty(self):
        it = self._item()
        assert it.screen_images == []
        assert "screen_images" not in it.tools_override()   # S225 等式钉不破

    def test_passthrough(self):
        it = self._item(screen_images=["QUJD", "  ", "REVG"])
        assert it.tools_override()["screen_images"] == ["QUJD", "REVG"]  # 空白剔除

    def test_multi_prompt_sentence(self):
        ev = {"title": "t", "summary": "s", "activity": "idle", "importance": 5}
        assert "旧→新" in screen_speak.build_behavior_item(ev, multi_frames=True).action.prompt
        assert "旧→新" not in screen_speak.build_behavior_item(ev).action.prompt


class TestAttachMulti:
    def _msg(self):
        return [{"role": "user", "content": "hello"}]

    def _req(self, **kw):
        base = {"behavior_trigger": True, "screen_image": "", "screen_images": None}
        base.update(kw)
        return types.SimpleNamespace(**base)

    def test_multi_label_and_parts(self):
        m = self._msg()
        _attach_screen_image_for_behavior(m, self._req(screen_images=["QUJD", "REVG"]),
                                          {"unifiedModel": True})
        parts = m[-1]["content"]
        labels = [p for p in parts if p.get("type") == "text" and "连续画面" in p.get("text", "")]
        imgs = [p for p in parts if p.get("type") == "image_url"]
        assert len(labels) == 1 and "2 帧" in labels[0]["text"]
        assert [p["image_url"]["url"] for p in imgs] == \
            ["data:image/jpeg;base64,QUJD", "data:image/jpeg;base64,REVG"]

    def test_multi_wins_over_single(self):
        m = self._msg()
        _attach_screen_image_for_behavior(
            m, self._req(screen_images=["QUJD"], screen_image="OLD"), {"unifiedModel": True})
        imgs = [p for p in m[-1]["content"] if p.get("type") == "image_url"]
        assert len(imgs) == 1 and "QUJD" in imgs[0]["image_url"]["url"]

    def test_single_path_unchanged(self):
        m = self._msg()
        _attach_screen_image_for_behavior(m, self._req(screen_image="QUJD"),
                                          {"unifiedModel": True})
        parts = m[-1]["content"]
        assert len([p for p in parts if p.get("type") == "image_url"]) == 1
        assert not any("连续画面" in str(p.get("text", "")) for p in parts)

    def test_legacy_namespace_without_attr(self):
        m = self._msg()
        legacy = types.SimpleNamespace(behavior_trigger=True, screen_image="QUJD")
        _attach_screen_image_for_behavior(m, legacy, {"unifiedModel": True})
        assert len([p for p in m[-1]["content"] if p.get("type") == "image_url"]) == 1

    def test_unified_off_no_attach(self):
        m = self._msg()
        _attach_screen_image_for_behavior(m, self._req(screen_images=["QUJD"]), {})
        assert m[-1]["content"] == "hello"


class TestWiringPins:
    def test_b_phase(self):
        assert 'if _mode == "burstBefore":' in SW
        assert "await self._sample_burst(first_img=shot)" in SW
        assert "h, cur_rgb = compute_ahash(vlm_img), mean_rgb(vlm_img)" in SW
        assert "await self._maybe_speak(ev, attach_b64, burst_frames, _mode)" in SW

    def test_c_phase(self):
        assert 'if mode == "burstAfter" and attach_b64:' in SW
        assert "frames, _last = await self._sample_burst()" in SW
        assert "multi = bool(frames and len(frames) > 1)" in SW
        assert "build_behavior_item(ev, multi_frames=multi)" in SW
        assert "item.screen_images = frames" in SW

    def test_chatrequest_field(self):
        import server
        f = server.ChatRequest.model_fields["screen_images"]
        assert f.default is None

    def test_settings_three_places(self):
        schema = (_ROOT / "static" / "js" / "settings_schema.js").read_text(encoding="utf-8")
        assert "frameMode: 'single', frameCount: 5, frameStepSeconds: 1.0" in schema
        tpl = (_ROOT / "config" / "settings_template.json").read_text(encoding="utf-8")
        assert '"frameMode": "single"' in tpl and '"frameCount": 5' in tpl
        page = (_ROOT / "static" / "templates" / "page_role.html").read_text(encoding="utf-8")
        for frag in ("screenWatchSettings.speak.frameMode",
                     "screenWatchSettings.speak.frameCount",
                     "screenWatchSettings.speak.frameStepSeconds",
                     'value="burstBefore"', 'value="burstAfter"'):
            assert frag in page, frag

    def test_i18n_keys(self):
        keys = ("screenWatchFrameMode", "screenWatchFrameModeSingle",
                "screenWatchFrameModeBefore", "screenWatchFrameModeAfter",
                "screenWatchFrameHint", "screenWatchFrameCount", "screenWatchFrameStep")
        for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
            s = (_ROOT / loc).read_text(encoding="utf-8")
            for k in keys:
                assert "'%s'" % k in s, (loc, k)
