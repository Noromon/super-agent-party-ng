# -*- coding: utf-8 -*-
"""S339：运行时守卫设置搬家——llmGuardSettings.{engineConcurrency,bgTaskWakeInterval}
→ runtimeSettings.*（_migrate_legacy_keys 官方通道；搬家即删旧键，幂等）。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py.get_setting import _migrate_legacy_keys  # noqa: E402


def test_move_and_delete_legacy():
    s = {"llmGuardSettings": {"enabled": True, "debounceSeconds": 20,
                              "engineConcurrency": 4, "bgTaskWakeInterval": 30}}
    assert _migrate_legacy_keys(s) is True
    rt = s["runtimeSettings"]
    assert rt == {"engineConcurrency": 4, "bgTaskWakeInterval": 30}
    lg = s["llmGuardSettings"]
    assert "engineConcurrency" not in lg and "bgTaskWakeInterval" not in lg
    assert lg["enabled"] is True and lg["debounceSeconds"] == 20


def test_idempotent_second_run_noop():
    s = {"llmGuardSettings": {"enabled": True}, "runtimeSettings": {"bgTaskWakeInterval": 5}}
    assert _migrate_legacy_keys(s) is False
    assert s["runtimeSettings"] == {"bgTaskWakeInterval": 5}


def test_new_key_not_overwritten_by_legacy():
    s = {"llmGuardSettings": {"engineConcurrency": 1},
         "runtimeSettings": {"engineConcurrency": 6}}
    assert _migrate_legacy_keys(s) is True
    assert s["runtimeSettings"]["engineConcurrency"] == 6  # 新键优先，旧值只删不盖
    assert "engineConcurrency" not in s["llmGuardSettings"]


def test_no_legacy_keys_untouched():
    s = {"llmGuardSettings": {"enabled": False, "debounceSeconds": 3}}
    assert _migrate_legacy_keys(s) is False
    assert "runtimeSettings" not in s  # 不制造空组


def test_garbage_llmguard_no_crash():
    s = {"llmGuardSettings": "oops"}
    assert _migrate_legacy_keys(s) is False
