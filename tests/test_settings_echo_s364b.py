# -*- coding: utf-8 -*-
"""S364b：多客户端设置保存回声风暴看护钉。

事故：A 保存 → 服务端 broadcast_settings_update(exclude=A) → B applySettingsPayload
重赋值 modelProviders（JSON 新引用）→ B 的 modelProviders 深度 watcher →
syncProviderConfig 无条件 autoSaveSettings → B 保存 → 广播回 A → 无限乒乓，
后端 ~200ms/轮猛刷 落盘+代理热切+行为引擎/XMPP 热更。
修：①syncProviderConfig 仅真实变化才保存；②广播等值时 modelProviders 不重赋值；
③watcher 自身清理/自动选中用 mpDirty 落盘一次。
"""
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PROVIDERS = (_ROOT / "static" / "js" / "methods" / "22_providers.js").read_text(encoding="utf-8")
_SCHEMA = (_ROOT / "static" / "js" / "settings_schema.js").read_text(encoding="utf-8")
_RENDERER = (_ROOT / "static" / "js" / "renderer.js").read_text(encoding="utf-8")


def _sync_body():
    i = _PROVIDERS.index("async syncProviderConfig(targetConfig)")
    j = _PROVIDERS.index("\n    },", i)
    return _PROVIDERS[i:j]


class TestSyncProviderConditionalSave:
    def test_no_unconditional_save(self):
        body = _sync_body()
        # 两处保存必须都在变化分支内：shouldUpdate 与 provider 缺失重置
        assert body.count("autoSaveSettings()") == 2
        assert "if (shouldUpdate) {" in body
        assert "S364b" in body  # 修痕注释在场（旧 if/else 后统一保存形态不得复活）


class TestBroadcastEqualSkip:
    def test_model_providers_deep_equal_guard(self):
        i = _SCHEMA.index("function applySettingsPayload")
        j = _SCHEMA.index("\n  }", i)
        seg = _SCHEMA[i:j]
        assert "wire === 'modelProviders'" in seg
        assert "JSON.stringify" in seg


class TestWatcherDirtyPersist:
    def test_mp_dirty_saves_cleanup_and_autoselect(self):
        i = _RENDERER.index("modelProviders: {")
        j = _RENDERER.index("if (mpDirty) this.autoSaveSettings()", i)
        seg = _RENDERER[i:j]
        assert "mpDirty = true;" in seg
        assert "config.selectedProvider = newProviders[0].id;" in seg
