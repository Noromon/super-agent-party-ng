# -*- coding: utf-8 -*-
# S418 生产保真 E2E 守卫（隔离真服务器 + mock LLM 捕获真实出站请求体）。
# 与 S417 静态守卫互补：S417 钉渲染器纯函数；本批在真实 /v1 链路上，从 mock 抓回
# 服务器真正发给 LLM 的 body（含注入后的 system prompt 与 tools 数组），断言
# 「提示词里出现的工具名 ⊆ 本轮 tools 声明集」——即装配器在运行期不泄漏未声明名。
# G2 额外起一个 chromeMCPSettings=internal 的隔离实例，让 browse 类别声明而
# browser_lookup 不声明，端到端复现并回归 S417 修复点（旧代码会在此泄漏）。
# G3 用审批执行通道 /execute_tool_manually 端到端验证 S416：批复执行通道与生成
# 流声明集快照同源（合法批复放行、声明集外工具拒）。全程隔离实例，不碰生产。
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

import pytest
import requests

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s418"))

import conftest as _cf  # noqa: E402  复用隔离种子 + SapUrl + free_port
from py import tool_taxonomy as _tt  # noqa: E402
from test_token import tok  # noqa: E402
from test_contract_sse import collect, post_chat, sse  # noqa: E402

MARKER = "<!--sap-tool-discipline-->"
DECL_EXEC_REJECT = "不在该次生成的工具声明中"


def _distinctive_names():
    """带下划线的真实工具名（判别性强，不与英文散文词碰撞）。"""
    names = set()
    for _, (_label, members) in _tt._CATEGORIES.items():
        for m in members:
            if "_" in m:
                names.add(m)
    names.add("browser_lookup")  # 条件建成的真工具，不在 _CATEGORIES 显式成员
    return names


KNOWN = _distinctive_names()


def _names_in(text):
    return {nm for nm in KNOWN if re.search(r"(?<!\w)" + re.escape(nm) + r"(?!\w)", text)}


def _sys_text(body):
    """拼接所有 system 角色消息文本（content 兼容 str / 多模态 parts 列表）。"""
    parts = []
    for m in body.get("messages", []):
        if m.get("role") != "system":
            continue
        c = m.get("content")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            parts.append("".join(p.get("text", "") for p in c if isinstance(p, dict)))
    return "\n".join(parts)


def _declared_names(body):
    return {t.get("function", {}).get("name") for t in body.get("tools", [])}


# --------------------------------------------------------------------------- G1
class TestDisciplineSubsetDeclared:
    """真实 /v1 装配链路：注入的能力索引/纪律块不得出现声明集外的工具名。"""

    def test_discipline_names_subset_of_declared(self, sap, mock_llm):
        mock_llm.script([{"kind": "text", "content": "ok s418 g1"}])
        post_chat(sap, {"messages": [{"role": "user", "content": "hi"}]}, stream=False)
        body = mock_llm.history[0]
        declared = _declared_names(body)
        sysmsg = _sys_text(body)
        assert MARKER in sysmsg, "能力纪律块应随真实装配注入 system prompt"
        block = sysmsg[sysmsg.index(MARKER):]
        leaked = _names_in(block) - declared
        assert leaked == set(), f"纪律块泄漏未声明工具名: {sorted(leaked)}"
        # 非空判定：索引确实按声明列出名字（否则上面的断言是空真）
        assert _names_in(block), "纪律块应按声明列出判别性工具名"

    def test_browser_lookup_parity_in_real_prompt(self, sap, mock_llm):
        # browser_lookup 仅条件建成；默认轮次它不在声明集，提示词也不得点名它。
        mock_llm.script([{"kind": "text", "content": "ok s418 parity"}])
        post_chat(sap, {"messages": [{"role": "user", "content": "hi"}]}, stream=False)
        body = mock_llm.history[0]
        declared = _declared_names(body)
        full = json.dumps(body.get("messages", []), ensure_ascii=False)
        assert ("browser_lookup" in full) == ("browser_lookup" in declared), \
            "真实提示词里 browser_lookup 的出现必须与其声明状态一致"


# --------------------------------------------------------------------------- G2
@pytest.fixture(scope="module")
def sap_browser(tmp_path_factory, mock_llm):
    """第二个隔离实例：chromeMCPSettings=internal → browse/cdp 恒声明，而
    browser_lookup（web 搜索/日记条件工具）默认不声明——复现 S417 泄漏触发面。"""
    root = tmp_path_factory.mktemp("sap-browser")
    data_dir = root / "data"
    project_dir = root / "project"
    data_dir.mkdir()
    project_dir.mkdir()
    _cf._seed_db(data_dir, mock_llm, project_dir)
    # 在默认种子之上仅改浏览器控制开关（webSearch 保持默认 off → browser_lookup 不建成）
    con = sqlite3.connect(data_dir / "super_agent_party.db")
    cur = con.execute("SELECT data FROM settings WHERE id=1")
    settings = json.loads(cur.fetchone()[0])
    settings["chromeMCPSettings"] = {
        "enabled": True, "mcpName": "browser-mcp", "type": "internal",
        "CDPport": 9222, "adblock": True, "guardRedirect": False,
    }
    con.execute("UPDATE settings SET data=? WHERE id=1",
                (json.dumps(settings, ensure_ascii=False),))
    con.commit()
    con.close()

    port = _cf.free_port()
    env = {**os.environ,
           "SAP_DATA_DIR": str(data_dir),
           "PYTHONUNBUFFERED": "1",
           "PYTHONIOENCODING": "utf-8",
           "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "",
           "http_proxy": "", "https_proxy": "", "all_proxy": ""}
    out = open(root / "server.out", "wb")
    err = open(root / "server.err", "wb")
    proc = subprocess.Popen([sys.executable, "server.py", "--port", str(port)],
                            cwd=str(_ROOT), env=env, stdout=out, stderr=err)
    base = _cf.SapUrl(f"http://127.0.0.1:{port}")
    base.data_dir = data_dir
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            if requests.get(f"{base}/health", timeout=2).status_code == 200:
                break
        except Exception:
            if proc.poll() is not None:
                raise RuntimeError(f"browser server died at startup; see {root}/server.err")
            time.sleep(1)
    else:
        proc.kill()
        raise RuntimeError(f"browser server not healthy in 90s; see {root}/server.err")
    yield base
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.terminate()
    proc.wait(timeout=30)
    out.close()
    err.close()


class TestBrowseDeclaredBrowserLookupNoLeak:
    """端到端回归 S417：browse 声明而 browser_lookup 不声明时，提示词绝不点名它。"""

    def test_browse_declared_and_no_browser_lookup(self, sap_browser, mock_llm):
        from py.cdp_tool import all_cdp_tools
        cdp_names = {t.get("function", {}).get("name") for t in all_cdp_tools}
        mock_llm.script([{"kind": "text", "content": "ok s418 g2"}])
        post_chat(sap_browser, {"messages": [{"role": "user", "content": "open a web page"}]},
                  stream=False)
        body = mock_llm.history[0]
        declared = _declared_names(body)
        assert declared & cdp_names, "chromeMCP internal 应声明 browse/cdp 工具"
        assert "browser_lookup" not in declared, \
            "前置：默认（webSearch off、非日记）browser_lookup 不应被声明"
        sysmsg = _sys_text(body)
        assert MARKER in sysmsg, "browse 轮次也应注入能力纪律块"
        assert "browser_lookup" not in sysmsg, \
            "S417：browse 指引不得无条件点名未声明的 browser_lookup"
        full = json.dumps(body.get("messages", []), ensure_ascii=False)
        assert ("browser_lookup" in full) == ("browser_lookup" in declared)


# --------------------------------------------------------------------------- G3
def _drive_approval_pending(base, mock_llm, tool_name, args):
    """驱动一轮：模型请求一个需审批的工具 → 服务端发 approval_required 并停。
    返回该生成流的 stream_id（其 entry 携带 S416 声明集快照 _decl_exec）。"""
    mock_llm.script([{"kind": "tool", "name": tool_name, "arguments": args, "id": "call_s418"}])
    r = post_chat(base, {"messages": [{"role": "user", "content": "run this"}]}, stream=True)
    frames = collect(sse(r))
    approval = [t for t in
                (f["choices"][0]["delta"]["tool_content"] for f in frames
                 if f.get("choices", [{}])[0].get("delta", {}).get("tool_content"))
                if t.get("type") == "tool_result" and "approval_required" in (t.get("content") or "")]
    assert approval, "默认模式下需审批工具应发出 approval_required"
    sid = next(f["choices"][0]["delta"]["stream_id"] for f in frames
               if f.get("choices", [{}])[0].get("delta", {}).get("stream_id"))
    return sid


class TestApprovalExecSourceOfTruth:
    """S416 端到端：批复执行通道按生成流声明集快照同源校验。"""

    def test_declared_tool_runs_undeclared_rejected(self, sap, mock_llm, tmp_path):
        marker = tmp_path / "s418-approved.txt"
        cmd = f'cmd /c echo MARK > "{marker}"'
        sid = _drive_approval_pending(sap, mock_llm, "shell_tool_local", {"command": cmd})

        # 负路径：同一生成流，声明集外的工具（engine=local → acpx_agent 未声明）必须被拒
        neg = requests.post(f"{sap}/execute_tool_manually",
                            headers={"X-SAP-Token": tok(sap)},
                            json={"tool_name": "acpx_agent", "tool_params": {},
                                  "approval_type": "once", "stream_id": sid},
                            timeout=60).json()
        assert DECL_EXEC_REJECT in json.dumps(neg, ensure_ascii=False), \
            f"S416：声明集外工具批复应被同源校验拒绝，实得: {neg}"

        # 正路径：声明集内的被批工具应放行（绝不得返回 S416 同源拒语）
        pos = requests.post(f"{sap}/execute_tool_manually",
                            headers={"X-SAP-Token": tok(sap)},
                            json={"tool_name": "shell_tool_local", "tool_params": {"command": cmd},
                                  "approval_type": "once", "stream_id": sid},
                            timeout=90).json()
        assert DECL_EXEC_REJECT not in json.dumps(pos, ensure_ascii=False), \
            f"S416：合法批复不应被同源校验误拒，实得: {pos}"
        # 真执行佐证：被批命令确实落盘（轮询容忍执行耗时）
        _end = time.time() + 10
        while time.time() < _end and not marker.exists():
            time.sleep(0.3)
        assert marker.exists(), f"被批 shell 命令应执行并生成 marker，实得: {pos}"


# --------------------------------------------------------------------------- G4
def _desc_texts(tool):
    """递归收集单个工具 schema 内所有 description 字符串（含 function 与参数级）。"""
    texts = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "description" and isinstance(v, str):
                    texts.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for it in node:
                walk(it)

    walk(tool)
    return texts


def _is_external(nm):
    return ("__" in nm
            or nm.startswith(("custom_http_", "comfyui_", "mcp_", "chrome_mcp", "ha_")))


class TestDescriptionCrossNameSubsetDeclared:
    """S421 端到端：真实出站 tools 的 schema description（含参数级）里的跨工具具名
    ⊆ 本轮声明集。S421a 净化器若有旁路（后建工具引用未声明名等）会在此暴露。
    复用净化器同一具名宇宙（tool_allowlist._san_patterns）——守卫与修复完全同标。"""

    def _assert_subset(self, body, require_present=False):
        from py import tool_allowlist as _ta
        pats = _ta._san_patterns()
        declared = _declared_names(body)
        present_declared = set()
        leak = set()
        for t in body.get("tools", []):
            nm = t.get("function", {}).get("name", "")
            if not nm or _is_external(nm):  # 外部族用户自撰，净化器跳过，守卫同豁免
                continue
            blob = "\n".join(_desc_texts(t))
            for name, pat in pats.items():
                if name in declared:
                    if pat.search(blob):
                        present_declared.add(name)
                    continue
                if pat.search(blob):
                    leak.add((nm, name))
        assert not leak, f"出站 description 泄漏未声明工具名: {sorted(leak)}"
        if require_present:
            assert present_declared, "非空判定：应有声明工具的 description 点名了已声明的同族工具名"

    def test_default_round_descriptions_subset(self, sap, mock_llm):
        mock_llm.script([{"kind": "text", "content": "ok s421 g4"}])
        post_chat(sap, {"messages": [{"role": "user", "content": "hi"}]}, stream=False)
        body = mock_llm.history[0]
        assert body.get("tools"), "默认轮应声明若干工具"
        self._assert_subset(body, require_present=True)

    def test_browse_round_descriptions_subset(self, sap_browser, mock_llm):
        mock_llm.script([{"kind": "text", "content": "ok s421 g4b"}])
        post_chat(sap_browser, {"messages": [{"role": "user", "content": "open a web page"}]},
                  stream=False)
        self._assert_subset(mock_llm.history[0])
