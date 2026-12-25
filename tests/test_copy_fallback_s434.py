# -*- coding: utf-8 -*-
"""S434: 复制按钮统一入口 copyText（三级回退）。

事故口径：应用内 17 处复制按钮直用 navigator.clipboard.writeText——
Electron 非安全上下文/失焦时该 API 静默 reject，按钮无反应且无提示。
修复=window.copyText 三级回退（Electron IPC → 安全上下文异步 Clipboard
API → textarea+execCommand），全部调用点替换，Promise 语义保持。
"""
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

UTIL = _ROOT / "static" / "js" / "clipboard_util.js"


class TestCopyUtil:
    def setup_method(self):
        self.src = UTIL.read_text(encoding="utf-8")

    def test_util_defines_global_entry(self):
        assert "window.copyText = function (text)" in self.src

    def test_tier1_electron_ipc(self):
        assert "electronAPI.clipboardWrite" in self.src

    def test_tier2_requires_secure_context(self):
        assert re.search(r"navigator\.clipboard\s*&&\s*window\.isSecureContext", self.src)

    def test_tier3_exec_command(self):
        assert "document.execCommand('copy')" in self.src
        assert "removeChild" in self.src  # 临时节点必须回收


class TestWiring:
    def test_no_raw_clipboard_in_app_code(self):
        bad = []
        for p in (_ROOT / "static" / "js").rglob("*.js"):
            if "libs" in p.parts or p.name in ("clipboard_util.js", "preload.js", "webview-preload.js"):
                continue
            if "navigator.clipboard" in p.read_text(encoding="utf-8", errors="replace"):
                bad.append(str(p))
        assert not bad

    def test_entry_loaded_in_both_shell_pages(self):
        for page in ("index.html", "chat.html"):
            html = (_ROOT / "static" / page).read_text(encoding="utf-8")
            assert 'src="js/clipboard_util.js"' in html, page

    def test_entry_loaded_before_sanitizer(self):
        # copyText 使用方（methods/*、renderer.js）都在 sanitize/renderer 域之后，
        # 装载点必须先于它们，否则事件回调触发时 helper 缺席。
        for page in ("index.html", "chat.html"):
            html = (_ROOT / "static" / page).read_text(encoding="utf-8")
            assert html.index("clipboard_util.js") < html.index("sanitize.js"), page
        html = (_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        assert html.index("clipboard_util.js") < html.index("renderer.js")


class TestCallSitesConverted:
    def test_known_sites_use_copy_text(self):
        sites = {
            "static/js/methods/08_message_render.js": 1,
            "static/js/methods/22_providers.js": 1,
            "static/js/methods/27_agent_a2a.js": 2,
            "static/js/methods/43_tha_domain.js": 1,
            "static/js/methods/60_system_settings.js": 5,
            "static/js/methods/66_render_preview.js": 2,
            "static/js/methods/72_live_danmu.js": 2,
            "static/js/methods/82_translate_panel.js": 1,
            "static/js/methods/98_browser_tabs.js": 1,
            "static/js/renderer.js": 1,
        }
        for rel, n in sites.items():
            src = (_ROOT / rel).read_text(encoding="utf-8")
            assert src.count("copyText(") >= n, rel
