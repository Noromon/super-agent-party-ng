# -*- coding: utf-8 -*-
"""S150: IM 审批闭环编排——/y /n /a 斜杠审批、approver 门禁、人话化与续跑派发。

链路（xmpp 先行，其余 bot 在 S152 抽 base_bot helper 后接入）：
  工具命中审批哨兵 → server 在工具轮收尾快照内部 messages 并 approval_store.create
  → 本模块注册的 notify（bot 侧）把审批卡文字推给对端 → 对端回 /y /n /a [批语]
  → resolve_and_resume：approver 门禁 → 原子摘除 →（批准则执行工具）→ 平台
  续跑器用快照重放 /v1「原位续流」，结果回推同一会话。
模型面人话化：sanitize_incoming 把历史里残留的审批哨兵 JSON 换成人类可读
说明（事故根之一：哨兵原文随历史回灌本地底模诱发泄漏漂移）；前端审批卡仍
收原始哨兵帧（test_frontend_pins 嗅探不受影响）。
"""
import asyncio
import json
import logging
from typing import Any, Callable, Optional, Tuple

from py.tool_dispatch import _APPROVAL_PREFIX

_APPROVE_ALIASES = {"/y", "/yes", "/批准", "/同意", "/批准"}
_DENY_ALIASES = {"/n", "/no", "/拒绝", "/否决"}
_ALWAYS_ALIASES = {"/a", "/always", "/总是", "/一直允许"}
# S361b 时效档（不落盘，重启失效）：本轮 /y1 · 本会话 /y2 · N分钟 /y3
_TIER_ALIASES = {"/y1": "turn", "/y2": "session", "/y3": "ttl"}

_EXECUTOR: Optional[Callable] = None  # server 注入：execute_approved_tool


def set_executor(fn: Callable):
    global _EXECUTOR
    _EXECUTOR = fn


def parse_approval_command(text: str):
    """/y /n /a 及其中文化名；返回 (decision, note) 或 None。首 token 精确匹配
    （/yolo 等既有指令不受影响），命令后的整行文字作为批语。"""
    if not text:
        return None
    cmd = text.strip()
    if not cmd.startswith("/"):
        return None
    parts = cmd.split(None, 1)
    first = parts[0].lower()
    note = parts[1].strip() if len(parts) > 1 else ""
    if first in _APPROVE_ALIASES:
        return "approve", note
    if first in _DENY_ALIASES:
        return "deny", note
    if first in _ALWAYS_ALIASES:
        return "always", note
    if first in _TIER_ALIASES:  # S361b
        return _TIER_ALIASES[first], note
    return None


def _summarize_args(tool_params: Any) -> str:
    try:
        s = tool_params if isinstance(tool_params, str) else json.dumps(
            tool_params, ensure_ascii=False)
    except Exception:
        s = str(tool_params)
    s = " ".join((s or "").split())
    return (s[:800] + " …") if len(s) > 800 else (s or "{}")


def build_notice(record: dict, lang: str = "zh") -> str:
    mins = max(1, int((record.get("expires_at", 0) - record.get("created_at", 0)) // 60))
    lines = [
        f"⚠️ 需要审批：工具 `{record.get('tool_name', '?')}` 已挂起，输出暂停（{mins} 分钟无响应自动超时）。",
        f"参数：{_summarize_args(record.get('tool_params'))}",
    ]
    mode = record.get("permission_mode")
    if mode:
        lines.append(f"权限模式：{mode}")
    try:
        from py.cap_grants import _ttl_minutes
        from py.srv_ref import srv as _srv
        _mins = _ttl_minutes(_srv().settings)
    except Exception:
        _mins = 10
    lines.append(
        "回复 /y 批准本次 · /y1 本轮内允许 · /y2 本会话允许 · /y3 限时"
        f"{_mins}分钟 · /a 批准并加入白名单(永久) · /n 拒绝；指令后可附批语（仅记入日志与模型上下文）。"
        "后三档均不落盘，后端重启即失效。")
    return "\n".join(lines)


def _decision_reply(tool_name: str, decision: str) -> str:
    if decision == "approve":
        return f"✅ 已按批准执行 `{tool_name}`，继续任务…"
    if decision == "always":
        return f"✅ 已执行 `{tool_name}` 并将其加入项目白名单（永久，可在授权面板撤销），继续任务…"
    _tier_cn = {"turn": "本轮（本次生成任务）内允许", "session": "本会话内允许", "ttl": "限时内允许"}
    return (f"✅ 已执行 `{tool_name}` 并授权：{_tier_cn.get(decision, decision)}"
            "（时效授权不落盘，重启失效；同动作同对象在窗口内免弹窗），继续任务…")


def denied_text(tool_name: str, note: str = "") -> str:
    """S357a（对齐 opencode reject 语义）：无留言=任务级硬停；有留言=按批语调整。

    旧文案"改用其他方式"实际纵容模型换工具绕行（审批风暴/刷屏同族）——
    拒绝即停手，由用户决定下一步。"""
    if note:
        return (f"用户拒绝执行工具 '{tool_name}'，并留下批语：{note}。"
                "请按批语意图调整方案；不要原样重试该调用。")
    return (f"用户拒绝执行工具 '{tool_name}'（无留言）——当前任务视为已停止："
            "不要重试、不要改用其他工具绕行；用一句话向用户说明情况，等待进一步指示。")


def timeout_text(tool_name: str) -> str:
    return (f"审批超时（用户未在时限内响应），工具 '{tool_name}' 未执行。"
            "请不要再次触发该审批，直接向用户说明情况或调整方案。")


def stopped_text(tool_name: str) -> str:
    return f"用户已取消任务，工具 '{tool_name}' 未执行。"


def humanize_sentinel(payload: dict) -> str:
    name = (payload or {}).get("tool_name") or "工具"
    return (f"[待审批] 工具 {name} 需要用户批准才能执行；用户尚未响应审批请求，"
            "该工具未执行。不要假设其已产生任何效果。")


def sanitize_incoming(messages: list) -> int:
    """历史回灌防线：把 tool 消息里的审批/提问哨兵 JSON 换成人类可读说明。
    返回替换条数。前端/续跑重放都以替换后内容发送，这里只兜底第三方/迟到路径。"""
    from py.ask_flow import _ASK_PREFIX, is_ask_result, humanize_sentinel as ask_humanize
    n = 0
    if not isinstance(messages, list):
        return 0
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "tool":
            continue
        c = m.get("content")
        if isinstance(c, str) and c.startswith(_ASK_PREFIX):  # S194 提问哨兵
            if is_ask_result(c) is not None:
                m["content"] = ask_humanize({})
                n += 1
            continue
        if isinstance(c, str) and c.startswith(_APPROVAL_PREFIX):
            try:
                payload = json.loads(c)
            except Exception:
                payload = {}
            m["content"] = humanize_sentinel(payload)
            n += 1
    return n


def strip_system_messages(messages: list) -> list:
    """快照预处理：剔除注入类 system 消息（重放时由 tools_change_messages 重新
    注入，避免双重 system/权限行）。返回浅拷贝新列表。"""
    return [m for m in (messages or [])
            if not (isinstance(m, dict) and m.get("role") == "system")]


def replace_sentinel_content(messages: list, result_text: str) -> bool:
    """把快照中最后一条哨兵 tool 消息换成审批结果文本（原位续流的核心动作）。"""
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "tool" \
                and isinstance(m.get("content"), str) \
                and m["content"].startswith(_APPROVAL_PREFIX):
            m["content"] = result_text
            return True
    return False


async def approver_gate(platform: str, peer_id: str) -> Tuple[bool, str]:
    """S146/S394：审批门禁。该平台名录为空 → 向后兼容放行；**名录非空但没有
    任何 approver 标记** → 拒绝并指引（S394 翻转：群共享 peer 场景下「任何
    成员可批」不再默认成立——登记过成员=主人已在管理此平台）。"""
    try:
        from py.get_setting import load_settings
        settings = await load_settings()
    except Exception:
        return True, ""
    roster = ((settings or {}).get("imPeerSettings") or {}).get("roster") or {}
    plat = roster.get(platform) or {}
    approvers = [pid for pid, e in plat.items()
                 if isinstance(e, dict) and e.get("approver")]
    if not plat:
        return True, ""
    if not approvers:
        return False, ("ℹ️ 该平台已启用对端名录但尚未标记审批人，审批暂时全关："
                       "请在 部署-Bot → IM 对端名录 中为可信对端勾选「可批准工具调用」。")
    if peer_id in approvers:
        return True, ""
    return False, "ℹ️ 你不在该机器人的审批人名录中，本次审批需由审批人回复（/y /n /a）。"


def _log_note(record: dict, decision: str, note: str, actor: str = "peer"):
    try:
        logging.getLogger("app").info(
            "[Approval] %s by %s: %s peer=%s id=%s note=%s",
            decision, actor, record.get("tool_name"), record.get("peer_id"),
            record.get("approval_id"), (note or "")[:200])
    except Exception:
        pass


async def resolve_and_resume(platform: str, peer_id: str, decision: str,
                             note: str = "") -> str:
    """对端批复入口：门禁 → 原子摘除 →（批准则执行工具）→ 派发育续跑器。
    返回给 IM 的即时回执文本；续流在后台任务中完成。"""
    from py import approval_store
    ok, reason = await approver_gate(platform, peer_id)
    if not ok:
        return reason
    record, err = await approval_store.resolve(platform, peer_id, decision, note)
    if record is None:
        return "ℹ️ 当前没有待审批的任务。（/y 批准 · /n 拒绝 · /a 批准并加白名单）"
    tool = record.get("tool_name", "?")
    result_text = ""
    reply = ""
    if decision in ("approve", "always", "turn", "session", "ttl"):
        if _EXECUTOR is None:
            return "⚠️ 审批执行器未就绪（服务未完成初始化），请稍后重试。"
        # S361: 时效授权登记锚（IM 消息任务不经 chat wrapper）
        approval_store.set_current_im_ctx(record.get("platform") or "",
                                          record.get("peer_id") or "")
        from py import ephemeral as _eph_arm  # S383：无痕会话的批复工具落盘登记台账
        _eph_arm.arm_conv("im:%s:%s" % (record.get("platform") or "", record.get("peer_id") or ""))
        try:
            res = await _EXECUTOR(tool, record.get("tool_params") or {}, decision, None)
        except Exception as e:
            res = {"result": f"Error executing {tool}: {e}"}
        result_text = str((res or {}).get("result", res))
        if decision != "always":  # S330→S350: 一次性通行绑定本次靶子，防重试双弹且不外溢
            approval_store.grant_oneshot(record.get("platform"),
                                         record.get("peer_id"), tool,
                                         record.get("tool_params") or {},
                                         record.get("cwd") or "")
        reply = _decision_reply(tool, decision)
    elif decision == "deny":
        result_text = denied_text(tool, note)
        reply = "🚫 已拒绝，正在告知模型并继续收尾…"
    else:
        result_text = stopped_text(tool)
    _log_note(record, decision, note)
    asyncio.create_task(approval_store._fire(record, decision, note, result_text))
    return reply


async def cancel_pending(platform: str, peer_id: str) -> int:
    from py import approval_store
    return await approval_store.cancel_all(platform, peer_id)


async def resolve_by_id_web(aid: str, decision: str, note: str = "") -> Tuple[bool, str]:
    """S151 双向审批：通知中心面板批复 IM 挂起任务。

    与 resolve_and_resume 同构（摘除→执行→派发育续跑器），但操作者是
    本机 Web 主人，不走 IM approver 名录门禁；decision 用 approve/always/deny。
    """
    from py import approval_store
    if decision not in ("approve", "always", "deny", "turn", "session", "ttl"):
        return False, "decision 需为 approve/always/deny/turn/session/ttl"
    record, err = await approval_store.resolve_by_id(aid)
    if record is None:
        return False, err
    tool = record.get("tool_name", "?")
    result_text = ""
    if decision in ("approve", "always", "turn", "session", "ttl"):
        if _EXECUTOR is None:
            return False, "审批执行器未就绪（服务未完成初始化）"
        # S361: 同 resolve_and_resume——登记锚（面板批复任务无 chat 上下文）
        approval_store.set_current_im_ctx(record.get("platform") or "",
                                          record.get("peer_id") or "")
        from py import ephemeral as _eph_arm  # S383：同 resolve_and_resume（无痕批复工具台账）
        _eph_arm.arm_conv("im:%s:%s" % (record.get("platform") or "", record.get("peer_id") or ""))
        try:
            res = await _EXECUTOR(tool, record.get("tool_params") or {}, decision, None)
        except Exception as e:
            res = {"result": f"Error executing {tool}: {e}"}
        result_text = str((res or {}).get("result", res))
        if decision != "always":  # S330→S350: 同 resolve_and_resume（靶子绑定）
            approval_store.grant_oneshot(record.get("platform"),
                                         record.get("peer_id"), tool,
                                         record.get("tool_params") or {},
                                         record.get("cwd") or "")
    else:
        result_text = denied_text(tool, note)
    _log_note(record, decision, note, actor="web-panel")
    asyncio.create_task(approval_store._fire(record, decision, note, result_text))
    return True, "已批复，IM 侧任务继续"
