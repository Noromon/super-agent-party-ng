# -*- coding: utf-8 -*-
"""S426：核心契约把"长任务在会话内轮询到完成"改为"主动移交、结束本轮"。

- 旧强制措辞（poll its status until done）已弱化为"按是否长时间阻塞自行判断"。
- 新增：长任务优先挂后台并登记 handoff 后结束本轮；勿轮询已移交项；心跳票勿重复登记。
- 契约不硬编码具体工具名（S204），用「Capability index 的 background-handoff 能力」泛指。
"""
import io
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("SAP_DATA_DIR", tempfile.mkdtemp(prefix="sap_s426_"))
_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py.agent_prompt import _CORE_HEAD, build_agent_core_prompt  # noqa: E402


def _read(p):
    return io.open(_ROOT / p, encoding="utf-8-sig").read()


def test_old_mandate_removed():
    assert "poll its status until done" not in _CORE_HEAD
    assert "poll its status until done" not in build_agent_core_prompt("default")


def test_new_handoff_guidance_present():
    core = build_agent_core_prompt("default")
    assert '"started" is not "finished"' in core          # ownership 仍硬约束
    assert "if each individual operation is genuinely quick, just await it in-session" in core
    assert "register a handoff with a background-handoff capability" in core
    assert "end the turn with a status summary" in core
    assert "do NOT hold the turn re-polling it" in core


def test_anti_churn_note_present():
    core = build_agent_core_prompt("default")
    assert "do not close it and re-register on every wake" in core
    assert "register each watched process only once" in core


def test_contract_does_not_hardcode_bg_tool_name():
    # S204：契约层不写死 bg_handoff_tool_local 具体名（能力索引按声明注入）
    assert "bg_handoff_tool_local" not in _CORE_HEAD


def test_tool_description_anti_churn():
    desc = _read("py/cli_tool.py")
    assert "do NOT close and re-register it on every wake" in desc
    assert "register each process only once" in desc
