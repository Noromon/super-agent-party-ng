# S394c 文件面围栏 + 更新链供应链钉：路径穿越、点号豁免收紧、VMC 回环、
# sw.js network-first、日志脱敏、lock 保留/严格安装。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s394c"))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from py import auth as sap_auth  # noqa: E402
from py.skills import _safe_skill_id, _under_root  # noqa: E402


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


class TestDotExemptionTightened:
    def test_static_ext_still_exempt(self):
        for p in ("/uploaded_files/a.png", "/ext/foo/index.html", "/tool_temp/x.js",
                  "/static/css/app.css", "/fonts/f.woff2", "/v/a.webm"):
            assert sap_auth.is_exempt(p), p

    def test_non_whitelist_requires_token(self):
        # S394c-F4：txt/json/无扩展名/伪装点号不再打穿豁免
        for p in ("/uploaded_files/a.txt", "/uploaded_files/x.json",
                  "/uploaded_files/.machine_token", "/tool_temp/cmd.out",
                  "/data/db", "/api/something.weird"):
            assert not sap_auth.is_exempt(p), p

    def test_node_proxy_never_exempt(self):
        assert not sap_auth.is_exempt("/ext/foo/node/api/users.js")
        assert not sap_auth.is_exempt("/api/extensions/foo/node/data.json")  # F4 /api 面

    def test_bootstrap_exempt_by_design(self):
        assert sap_auth.is_exempt("/")
        # /session_token 是 SameSite=Lax cookie bootstrap 端点=设计内豁免
        assert sap_auth.is_exempt("/session_token")


class TestSkillIdFence:
    @pytest.mark.parametrize("bad", ["../x", "..", ".", "a/b", "a\\b", "C:\\abs",
                                     "", None, "x\x00y"])
    def test_bad_ids_rejected(self, bad):
        with pytest.raises(HTTPException):
            _safe_skill_id(bad)

    def test_good_ids_pass(self):
        assert _safe_skill_id("ai-painter") == "ai-painter"
        assert _safe_skill_id("a.b.c") == "a.b.c"  # 点号本身合法

    def test_under_root(self):
        root = os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s394c-root")
        os.makedirs(root, exist_ok=True)
        _under_root(os.path.join(root, "ok"), root)  # 不抛
        with pytest.raises(HTTPException):
            _under_root(os.path.join(root, "..", "escape"), root)


class TestDeleteFencesSource:
    def _fn_src(self, path, def_line, span=1600):
        src = _read(*path)
        i = src.index(def_line)
        return src[i:i + span]

    def test_remove_kb_fenced(self):
        # F5：kb_id 穿越拒绝（path_under 围栏）
        seg = self._fn_src(("server.py",), "async def remove_kb")
        assert "path_under(kb_dir, [KB_DIR])" in seg

    def test_remove_agent_fenced(self):
        # F8：agentId 穿越拒绝
        seg = self._fn_src(("py", "routers", "agents.py"), "async def remove_agent_endpoint", 900)
        assert "path_under(agent_dir, [AGENT_DIR])" in seg

    def test_extension_delete_fenced(self):
        # F7：ext_id 穿越拒绝（对齐本文件 agent-access 口径）
        seg = self._fn_src(("py", "extensions.py"), "async def delete_extension", 900)
        assert "relative_to(Path(EXT_DIR).resolve())" in seg

    def test_skills_all_four_fenced(self):
        src = _read("py", "skills.py")
        assert src.count("_safe_skill_id(") >= 3   # content/delete/sync
        assert src.count("_under_root(") >= 4      # content/delete/sync×2
        assert '".." in Path(str(path)).parts' in src or '".." in Path(' in src  # project-status


class TestShellSurface:
    def test_vmc_loopback(self):
        src = _read("main.js")
        assert "localAddress: '127.0.0.1'" in src
        assert "localAddress: '0.0.0.0'" not in src

    def test_sw_cache_bumped_network_first(self):
        src = _read("static", "sw.js")
        assert "sap-cache-v4" in src           # 存量 v3（可能投毒）被 activate 清理
        i = src.index("if (versioned)")
        seg = src[i:i + 500]
        assert "fetch(req)" in seg and "caches.match(req)" in seg  # network-first+兜底
        assert seg.index("fetch(req)") < seg.index("caches.match(req)")

    def test_extension_iframe_sandbox(self):
        for p in (("static", "templates", "page_chat_main.html"),
                  ("static", "templates", "page_home.html")):
            assert 'sandbox="allow-scripts allow-same-origin allow-forms allow-popups"' \
                in _read(*p)

    def test_fallback_bind_warning(self):
        assert "[S394c-F11]" in _read("py", "boot_utils.py")


class TestLogRedact:
    def test_telegram_download_no_url(self):
        src = _read("py", "telegram_client.py")
        assert src.count("type(e).__name__") >= 2  # 图片+语音两处只报异常类型

    def test_dingtalk_response_truncated(self):
        assert '"钉钉获取Token失败: %.200s"' in _read("py", "dingtalk_bot_manager.py")
        assert 'f"钉钉获取Token失败: {await resp.text()}"' not in _read(
            "py", "dingtalk_bot_manager.py")


class TestUpdateChain:
    def test_ps1_frozen_and_ci(self):
        src = _read("update.ps1")
        assert "uv sync --frozen" in src
        assert "ci" in src and "--ignore-scripts" in src
        assert "& $NodeJs $NpmCli install 2>&1" not in src  # 裸 install 主路径已除

    def test_sh_frozen_and_ci(self):
        # S409：update.sh 更新链与 update.ps1/bat 对等——原 sh 增量更新链裸 uv sync/npm
        # install=静默重解析依赖(漂移)+跑包 install 钩子(供应链 RCE)；ps1/bat 早已堵，sh 漏堵。
        src = _read("update.sh")
        assert "uv sync --frozen" in src
        assert "--ignore-scripts" in src
        assert '"$NPM_SUB" --ignore-scripts' in src  # 更新链 bundled+系统两路均 --ignore-scripts
        assert 'NPM_SUB="ci"' in src and 'NPM_SUB="install"' in src  # 有锁 ci/无锁 install
        assert "&& npm install" not in src  # 更新链裸系统 install 已除
        assert '"$NODEJS" "$NPM_CLI" install' not in src  # 更新链裸 bundled install 已除

    def test_ps1_origin_priority_warning(self):
        src = _read("update.ps1")
        assert "NON-origin remote" in src

    def test_bat_keeps_lockfile(self):
        src = _read("一键更新(update).bat")
        assert 'del /F /Q "package-lock.json"' not in src
        assert "ci --ignore-scripts" in src
        assert "uv sync --frozen" in src
