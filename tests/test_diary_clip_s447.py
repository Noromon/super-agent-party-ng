# -*- coding: utf-8 -*-
"""S447-B：旧日记注入不再静默截半——句末对齐摘录 + 完结声明 + 既往回忆块 + 滑块配置。"""
import asyncio
import datetime
import io
import json
import random
import sys
import types
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # 同款防污染：conftest 链路上的 legacy py 模块遮蔽本地包

from py.diary_system import clip_for_quote  # noqa: E402
from py import diary_engine as de  # noqa: E402


def _read(*rel):
    return io.open(_ROOT.joinpath(*rel), encoding="utf-8-sig").read()


# ---------------- clip_for_quote ----------------

def test_short_untouched():
    s, clipped = clip_for_quote("今天雨停了。", 40)
    assert s == "今天雨停了。" and clipped is False


def test_no_punct_hard_cut_with_ellipsis():
    s, clipped = clip_for_quote("甲" * 80, 40)
    assert s == "甲" * 40 + "……" and clipped is True


def test_sentence_aligned_clip():
    text = "甲" * 25 + "。" + "乙" * 30
    s, clipped = clip_for_quote(text, 40)
    assert clipped is True
    assert s.endswith("……")
    core = s[:-2]
    assert core.endswith("。")            # 收在句末
    assert len(core) <= 41


def test_far_boundary_falls_back_to_limit():
    s, clipped = clip_for_quote("丙" * 30 + "。" + "丁" * 30, 60)
    # 句末在 31 字 < 60//3=20? 不，31>=20 → 仍句末对齐
    assert s == "丙" * 30 + "。……" or s == "丙" * 30 + "。" + "……"
    s2, c2 = clip_for_quote("戊" * 100, 60)
    assert s2 == "戊" * 60 + "……" and c2 is True


def test_flattens_newlines():
    s, _ = clip_for_quote("行一\n行二", 40)
    assert "\n" not in s


# ---------------- 思绪种子 ----------------

def test_seed_long_prev_declares_complete(monkeypatch):
    async def fake_recent(book_id, n=1):
        return [{"content": "开头一句很重要。" + "己" * 100}]

    monkeypatch.setattr(de, "get_recent_diary_entries", fake_recent)
    random.seed(1)
    seed = asyncio.run(de.build_recall_seed("b", prev_ratio=1.0, seed_clip=40))
    assert seed.startswith("上一篇日记你写到「")
    assert "该篇已完整写完" in seed
    assert "……" in seed
    assert "己" * 41 not in seed


def test_seed_short_prev_no_note(monkeypatch):
    async def fake_recent(book_id, n=1):
        return [{"content": "雨停了，杯子还没收。"}]

    monkeypatch.setattr(de, "get_recent_diary_entries", fake_recent)
    seed = asyncio.run(de.build_recall_seed("b", prev_ratio=1.0))
    assert "该篇已完整写完" not in seed
    assert seed.startswith("上一篇日记你写到「雨停了")


# ---------------- 既往回忆块 ----------------

_NOW = datetime.datetime(2026, 12, 28, 15, 0)


def _mk_pool():
    return [
        {"id": "e1", "type": "think", "time": "2026-12-20T09:00:00", "content": "旧事甲。" + "A" * 300},
        {"id": "e2", "type": "chatSummary", "time": "2026-12-21T10:00:00", "content": "旧事乙。"},
        {"id": "e3", "type": "think", "time": "2026-12-22T11:00:00", "content": "旧事丙。"},
        {"id": "today", "type": "think", "time": "2026-12-28T09:00:00", "content": "当天条目不该被抽。"},
        {"id": "prev", "type": "think", "time": "2026-12-27T20:00:00", "content": "上一篇不该被抽。"},
    ]


def _run_block(cfg, pool=None):
    fake_self = types.SimpleNamespace(config=cfg)
    entries = pool if pool is not None else _mk_pool()

    async def fake_recent(book_id, n=200):
        return entries

    old = de.get_recent_diary_entries
    de.get_recent_diary_entries = fake_recent
    try:
        return asyncio.run(de.DiaryEngine._build_past_recall_block(fake_self, "bk", _NOW))
    finally:
        de.get_recent_diary_entries = old


def test_block_excludes_today_and_prev():
    random.seed(0)
    block = _run_block({"recallClipCount": 3, "recallFullCount": 1, "recallFullMaxChars": 2000})
    assert block.startswith("【既往回忆】")
    assert "每篇都已完整写完并保存" in block
    assert "当天条目不该被抽" not in block
    assert "上一篇不该被抽" not in block
    assert "全文回读" in block


def test_block_safety_cap_notes_original_saved():
    random.seed(0)
    pool = [{"id": "x1", "type": "think", "time": "2026-12-20T09:00:00",
             "content": "长文开头。" + "A" * 500},
            {"id": "x2", "type": "think", "time": "2026-12-21T09:00:00",
             "content": "另一篇。" + "B" * 500}]
    block = _run_block({"recallClipCount": 0, "recallFullCount": 1,
                        "recallFullMaxChars": 100}, pool=pool)
    assert "保险截断，原文完整已保存" in block


def test_block_zero_both_empty():
    assert _run_block({"recallClipCount": 0, "recallFullCount": 0}) == ""


def test_block_bad_config_uses_defaults():
    random.seed(0)
    block = _run_block({"recallClipCount": "x", "recallFullCount": None})
    assert block.startswith("【既往回忆】")


# ---------------- 注入文案与接线（源码钉） ----------------

def test_engine_wiring_pins():
    src = _read("py/diary_engine.py")
    assert "_build_past_recall_block" in src
    assert "_neutralize(_recall_block" in src
    assert "seed_clip=_seed_clip" in src
    assert "省略号仅代表摘录" in src          # 今日概况与既往回忆段头
    assert "该条已完整发出" in src           # imMessage 上一条引用声明


def test_stream_response_pins():
    src = _read("py/stream_response.py")
    assert "clip_for_quote" in src
    assert "[角色日记 - 近期回忆]" in src
    assert "省略号仅代表摘录" in src


# ---------------- 配置下发与 UI ----------------

_KEYS = ("recallSeedClip", "recallClipCount", "recallClipChars",
         "recallFullCount", "recallFullMaxChars")


def test_template_backfill_keys():
    tpl = json.loads(io.open(_ROOT / "config/settings_template.json", encoding="utf-8-sig").read())
    ds = tpl["diarySettings"]
    for k in _KEYS:
        assert k in ds, k


def test_frontend_defaults_and_sliders():
    d = _read("static/js/data/60_cards_options.js")
    for k in _KEYS:
        assert k in d, k
    h = _read("static/templates/page_role.html")
    for k in _KEYS:
        assert f"diarySettings.{k}" in h, k


def test_locale_parity_new_keys():
    zh = _read("static/js/locales/zh-CN.js")
    en = _read("static/js/locales/en-US.js")
    for k in _KEYS:
        cap = k[0].upper() + k[1:]
        for suf in ("", "Hint"):
            key = f"diary{cap}{suf}"
            assert f"'{key}'" in zh, key
            assert f"'{key}'" in en, key
