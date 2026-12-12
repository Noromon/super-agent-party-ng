# -*- coding: utf-8 -*-
"""S384 桌宠悬浮窗治理：VRM profile 去重 / THA 单例 / 窗内×走 IPC / 设置页停止键。"""
import pathlib

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _read(*rel):
    return (_ROOT.joinpath(*rel)).read_text(encoding="utf-8-sig")


# ---------------- main.js ----------------

def test_vrm_profile_dedupe():
    m = _read("main.js")
    assert "const vrmProfiles = new Map();" in m
    assert "const profile = String(windowConfig.profile || 'default');" in m
    # 去重块在开窗之前（同 handler 内，止于下一个 handler）
    i0 = m.index("ipcMain.handle('start-vrm-window'")
    i1 = m.index("ipcMain.handle('start-tha-window'")
    seg = m[i0:i1]
    assert seg.index("prevWin.focus()") < seg.index("new BrowserWindow({")
    assert "vrmProfiles.set(profile, vrmWindow);" in seg
    assert "if (vrmProfiles.get(profile) === vrmWindow) vrmProfiles.delete(profile);" in seg


def test_tha_singleton():
    m = _read("main.js")
    i0 = m.index("ipcMain.handle('start-tha-window'")
    i1 = m.index("ipcMain.handle('start-soulx-window'")
    seg = m[i0:i1]
    assert "thaWindows = thaWindows.filter(w => !w.isDestroyed());" in seg
    assert seg.index("existing.focus()") < seg.index("new BrowserWindow({")


def test_close_current_window_handler():
    m = _read("main.js")
    assert "ipcMain.handle('close-current-window'" in m
    seg = m[m.index("ipcMain.handle('close-current-window'"):]
    seg = seg[:seg.index("});")]
    assert "BrowserWindow.fromWebContents(event.sender)" in seg
    assert "win !== mainWindow" in seg  # 主窗不在授权面


# ---------------- preload + 悬浮页 × ----------------

def test_preload_exposes_close_current_window():
    p = _read("static", "js", "preload.js")
    assert "closeCurrentWindow: () => ipcRenderer.invoke('close-current-window')" in p


def test_inwindow_close_uses_ipc_with_fallback():
    for f in ("static/js/vrm.js", "static/js/tha.js"):
        s = _read(*f.split("/"))
        assert "window.electronAPI.closeCurrentWindow" in s, f
        assert "window.close()" in s, f  # 浏览器/OBS 源回退保留
    # 反向钉：vrm.js 旧死键（裸 window.close 绑×）不得回潮
    assert "bindTapEvent(closeButton, (e) => { window.close(); });" not in _read("static/js/vrm.js")


# ---------------- renderer / 设置页 ----------------

def test_start_passes_profile_and_stop_method_exists():
    s = _read("static/js/methods/40_voice_tts.js")
    assert "profile: 'default'," in s
    assert "profile: name," in s
    i0 = s.index("async stopVRM()")
    seg = s[i0:i0 + 500]
    assert "stopVRMWindow()" in seg
    assert "if (!this.isElectron) return;" in seg


def test_deploy_bot_has_stop_button():
    h = _read("static/templates/page_deploy-bot.html")
    i0 = h.index('@click="startVRMweb"')
    seg = h[i0:i0 + 1500]  # 停止键必须紧贴 VRM 卡头部（网页启动键之后）
    assert '@click="stopVRM"' in seg
    assert "t('stop_table_pet')" in seg
    # THA 卡的停止键（先例）原样在位
    assert '@click="stopTHA"' in h
