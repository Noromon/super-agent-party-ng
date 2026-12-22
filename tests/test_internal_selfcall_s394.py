# S394d 内部自调用鉴权钉：假 key 清零、直连带凭据、备份排除 token 文件。
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s394d"))

from py import auth as sap_auth  # noqa: E402
from py import data_backup  # noqa: E402
from py.internal_api import internal_auth_headers, internal_token  # noqa: E402

# 自调用文件清单（d2/d3 覆盖面）——文件内不得再有假 key / 裸本地调用
_SELF_CALL_FILES = [
    "agent_tool.py", "discord_bot_manager.py", "dingtalk_bot_manager.py",
    "feishu_bot_manager.py", "island_channel.py", "qq_bot_manager.py",
    "slack_bot_manager.py", "telegram_client.py", "wechat_bot_manager.py",
    "wecom_bot_manager.py", "xmpp_client.py", "sub_agent.py", "stream_stop.py",
    "diary_engine.py", "diary_chat_integration.py",
]


def _read(name):
    with open(os.path.join(_ROOT, "py", name), "r", encoding="utf-8") as f:
        return f.read()


class TestFakeKeysGone:
    def test_no_hardcoded_fake_keys_in_self_call_files(self):
        for f in _SELF_CALL_FILES:
            src = _read(f)
            assert 'api_key="super-secret-key"' not in src, f
            assert 'api_key="none"' not in src, f
            assert 'api_key="sk"' not in src, f

    def test_self_call_uses_internal_token(self):
        # 每个含自调用 /v1 的 AsyncOpenAI 的文件必须走 internal_token()
        for f in _SELF_CALL_FILES:
            src = _read(f)
            if "base_url=f\"http://127.0.0.1" not in src:
                continue
            assert "internal_token()" in src, f


class TestDirectCallsFenced:
    def test_local_posts_carry_auth(self):
        # 直连自家端点（/v1 /simple_chat /asr /tts /start_HA /streams/cancel）
        # 的每条 post/stream 调用链上必须可见 internal_auth_headers
        for f in _SELF_CALL_FILES:
            src = _read(f)
            for m in re.finditer(r'(session|s|client|http_client)\.(post|stream)\(\s*\n?\s*'
                                 r'f?"http://127\.0\.0\.1:\{[^}]+\}/(v1|simple_chat|asr|tts|'
                                 r'start_HA|v1/streams)', src):
                # 找到调用点后 300 字符内必须有 headers=internal_auth_headers
                window = src[m.start():m.start() + 320]
                assert "internal_auth_headers()" in window, f"{f}@{m.start()}"

    def test_sub_agent_client_has_headers(self):
        src = _read("sub_agent.py")
        assert "AsyncClient(timeout=600.0, headers=internal_auth_headers())" in src

    def test_local_url_vars_carry_auth(self):
        # S405：S394d 的 post(字面量) 正则漏了「url=变量 → post(url)」形态
        # （cancel_by_peer 事故根因）。补钉：任何赋值为 loopback 受保护端点的
        # 变量，被 .post/.get/.stream/.put 使用时，调用点回溯窗口内必须带凭据。
        _url_var = re.compile(r'\b(\w+)\s*=\s*f?"http://127\.0\.0\.1:\{[^}]+\}/'
                              r'(?:v1|simple_chat|asr|tts|start_HA)')
        _use = re.compile(r'\.(?:post|get|stream|put)\(\s*(\w+)')
        for f in _SELF_CALL_FILES:
            src = _read(f)
            loop_vars = {m.group(1) for m in _url_var.finditer(src)}
            if not loop_vars:
                continue
            for m in _use.finditer(src):
                if m.group(1) not in loop_vars:
                    continue
                window = src[max(0, m.start() - 400):m.start() + 40]
                assert "internal_auth_headers()" in window, f"{f}@{m.start()} {m.group(1)}"


class TestHelperSemantics:
    def test_headers_prefer_machine_token(self, monkeypatch):
        monkeypatch.setattr(sap_auth, "MACHINE_TOKEN", "mt-xyz")
        monkeypatch.setattr(sap_auth, "SESSION_TOKEN", "st-abc")
        assert internal_token() == "mt-xyz"
        assert internal_auth_headers() == {"Authorization": "Bearer mt-xyz"}

    def test_fallback_to_session_token(self, monkeypatch):
        monkeypatch.setattr(sap_auth, "MACHINE_TOKEN", "")
        monkeypatch.setattr(sap_auth, "SESSION_TOKEN", "st-abc")
        assert internal_token() == "st-abc"

    def test_passes_token_match(self, monkeypatch):
        monkeypatch.setattr(sap_auth, "MACHINE_TOKEN", "mt-xyz")
        assert sap_auth._token_match(internal_token())


class TestBackupExcludesTokenFiles:
    def test_dotfiles_not_in_backup_sources(self, tmp_path):
        (tmp_path / "settings_x.json").write_text("{}", encoding="utf-8")
        (tmp_path / ".machine_token").write_text("mt", encoding="utf-8")
        (tmp_path / ".session_token").write_text("st", encoding="utf-8")
        rels = [r for r, _a, _k in data_backup._iter_backup_sources(str(tmp_path), False)]
        assert "settings_x.json" in rels
        assert ".machine_token" not in rels
        assert ".session_token" not in rels


class TestE2EsWithMachineToken:
    def test_v1_bearer_and_simple_chat_gated(self, sap):
        import requests
        tok = (sap.data_dir / ".machine_token").read_text(encoding="utf-8").strip()
        r = requests.post(f"{sap}/v1/chat/completions", json={"model": "super-model",
                                                              "messages": [
            {"role": "user", "content": "hi"}], "stream": False}, timeout=60)
        assert r.status_code == 401
        r2 = requests.post(f"{sap}/simple_chat", json={"messages": [
            {"role": "user", "content": "hi"}]}, timeout=60)
        assert r2.status_code == 401
        # 带真 token（自调用同款头）：simple_chat 必须放行（200；mock 模型回复内容不限）
        r3 = requests.post(f"{sap}/simple_chat",
                           headers={"Authorization": f"Bearer {tok}"},
                           json={"messages": [{"role": "user", "content": "hi"}]},
                           timeout=120)
        assert r3.status_code == 200, r3.text[:200]
