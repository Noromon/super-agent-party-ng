# -*- coding: utf-8 -*-
"""S358cd（对齐 opencode）：工具输出阈值随窗口联动 + 技能摘要 mtime 缓存。"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import prompt_builders as PB  # noqa: E402
from py.tool_output_store import tool_output_cfg  # noqa: E402


def _settings(win=None):
    cm = {"enabled": True, "contextWindow": win} if win else {"enabled": False}
    return {"contextManagement": cm}


class TestWindowLinkedLimits:
    def test_big_window_relaxes_defaults(self):
        lines, byts, _ = tool_output_cfg(_settings(262144))
        assert (lines, byts) == (2000, 51200)

    def test_small_window_keeps_conservative(self):
        lines, byts, _ = tool_output_cfg(_settings(32768))
        assert (lines, byts) == (800, 20000)

    def test_explicit_config_wins_over_window(self):
        s = _settings(262144)
        s["toolOutput"] = {"maxOutputLines": 300, "maxOutputBytes": 9000}
        lines, byts, _ = tool_output_cfg(s)
        assert (lines, byts) == (300, 9000)

    def test_no_cm_settings_safe(self):
        lines, byts, _ = tool_output_cfg({})
        assert lines >= 100 and byts >= 5000


class TestSkillSummaryCache:
    def test_cache_hit_and_invalidation(self, tmp_path, monkeypatch):
        root = tmp_path / ".agent" / "skills"
        d1 = root / "alpha"
        d1.mkdir(parents=True)
        (d1 / "SKILL.md").write_text("---\nname: alpha\ndescription: A\n---\nbody", encoding="utf-8")
        s1 = asyncio.run(PB.get_project_skills_summary(str(tmp_path), "workspace"))
        assert "alpha" in s1
        assert PB._SKILL_SUMMARY_CACHE  # 已入缓存

        # 未变=命中（缓存对象同一）
        key = (str(root), "workspace")
        sig_before = PB._SKILL_SUMMARY_CACHE[key][0]
        s2 = asyncio.run(PB.get_project_skills_summary(str(tmp_path), "workspace"))
        assert s2 == s1 and PB._SKILL_SUMMARY_CACHE[key][0] == sig_before

        # 新增技能目录 → 签名变 → 重建
        d2 = root / "beta"
        d2.mkdir()
        (d2 / "skill.md").write_text("plain text", encoding="utf-8")
        s3 = asyncio.run(PB.get_project_skills_summary(str(tmp_path), "workspace"))
        assert "beta" in s3 and "alpha" in s3

    def test_scope_none_empty(self):
        assert asyncio.run(PB.get_project_skills_summary("x", "none")) == ""
