# -*- coding: utf-8 -*-
"""S361：能力分级(r/w/d/x) × 时间档(本轮/本会话/限时) 时效授权。

授权项 = (动作 cap, 作用对象, 时间档)——动作与对象成对，对象粒度与审批卡一致：
- dir  ：区外目录（PathScope 闸查询）
- cmd  ：shell 子命令前缀（S355 语义的时效版）
- tool ：工具级（区内 w/d/x 免工具名闸；区外仍由路径门独立把关）

档位生命周期（内存态，进程重启全失效）：
- turn   ：「单一连续生成任务」延续窗。开窗=批复登记；闭窗=本 peer 出现新的
           末用户消息（chat 入口 note_turn 以消息哈希判定）或 30min 硬顶。
           审批重放段消息尾部哈希不变=任务延续，T1 继续生效。
- session：peer 键锚定——新建/切换会话=换键自然失效；自动上下文压缩改写的是
           消息历史不是 conv/peer 身份=继承（用户需求）。
- ttl    ：systemSettings.approvalTtlMinutes（默认 10，1~240）；重启失效。

永续档（always）不在本模块——落 .party/config.json v2（agent.py）。
上下文复用 approval_store._CUR_IM_CTX（chat_endpoint wrapper 已注入）。
"""
import hashlib
import logging
import time
from typing import List, Optional

_TURN_HARD_CAP = 1800.0  # turn 窗硬顶（秒）：批复后任务无新消息延续的最长上限
_MAX_PER_PEER = 64

_GRANTS = {}          # (platform, peer) -> [entry]
_TURN_WINDOW = {}     # (platform, peer) -> {"hash": str|None, "until": monotonic}


def _peer_key():
    from py.approval_store import get_current_im_ctx
    ctx = get_current_im_ctx()
    if not ctx or not ctx[1]:
        return None
    return (ctx[0] or "", ctx[1])


def _ttl_minutes(settings) -> int:
    try:
        v = int(((settings or {}).get("systemSettings") or {}).get("approvalTtlMinutes", 10))
    except Exception:
        v = 10
    return max(1, min(240, v))


# ==================== 登记 ====================

def register_cap_grant(tool_name: str, tool_params: dict, cwd: str,
                       tier: str, settings: dict = None) -> List[str]:
    """批复登记（execute_approved_tool 的 turn/session/ttl 通道调用）。

    对象派生与审批卡靶子同源：shell=全部子命令前缀；fs 路径类=批复的区外目录
    （approved_call_grants，不存在/区内已剔除）；w/d/x 另加 tool 级项=区内免。
    返回人读描述列表（回执/日志）；能力域外工具返回空=与 once 等价。"""
    from py.tool_taxonomy import perm_cap
    cap = perm_cap(tool_name)
    if cap is None or tier not in ("turn", "session", "ttl"):
        return []
    key = _peer_key()
    if key is None:
        return []
    entries, descs = [], []
    params = tool_params if isinstance(tool_params, dict) else {}
    from py import shell_prefix
    if tool_name in shell_prefix.SHELL_TOOLS:
        prefixes = shell_prefix.command_prefixes_for(params.get("command", ""))
        if prefixes:
            entries = [{"kind": "cmd", "target": p, "cap": cap} for p in prefixes]
            descs = [f"x:cmd:{p}" for p in prefixes]
        else:
            entries = [{"kind": "tool", "target": tool_name, "cap": cap}]
            descs = [f"x:tool:{tool_name}"]
    else:
        from py import path_scope
        dirs = path_scope.approved_call_grants(tool_name, params, cwd)
        for d in dirs:
            entries.append({"kind": "dir", "target": d, "cap": cap})
            descs.append(f"{cap}:dir:{d}")
        if cap in ("w", "d", "x"):
            entries.append({"kind": "tool", "target": tool_name, "cap": cap})
            descs.append(f"{cap}:tool:{tool_name}")
        elif not dirs:
            return []  # r 类且无有效区外靶子（区内 r 本就免费）=空授权
    if tier == "turn":
        st = _TURN_WINDOW.get(key)
        if st is None:
            _TURN_WINDOW[key] = {"hash": None, "until": time.monotonic() + _TURN_HARD_CAP}
    expires = None
    if tier == "ttl":
        expires = time.monotonic() + _ttl_minutes(settings) * 60.0
    lst = _GRANTS.setdefault(key, [])
    for e in entries:
        e = dict(e, tier=tier, expires=expires)
        if any(g["tier"] == tier and g["kind"] == e["kind"]
               and g["target"] == e["target"] and g["cap"] == e["cap"] for g in lst):
            continue
        lst.append(e)
    if len(lst) > _MAX_PER_PEER:
        del lst[:len(lst) - _MAX_PER_PEER]
    logging.getLogger("app").info(
        "[CapGrant] S361 %s grant %s (%s)", tier, descs, key[1][:24])
    return descs


# ==================== 查询 ====================

def _active_entries(key) -> List[dict]:
    """过滤+惰性回收过期项。"""
    lst = _GRANTS.get(key)
    if not lst:
        return []
    now = time.monotonic()
    st = _TURN_WINDOW.get(key)
    turn_ok = bool(st) and now < st["until"]
    keep = [e for e in lst
            if (e["tier"] == "session"
                or (e["tier"] == "ttl" and e["expires"] and now < e["expires"])
                or (e["tier"] == "turn" and turn_ok))]
    if len(keep) != len(lst):
        if keep:
            _GRANTS[key] = keep
        else:
            _GRANTS.pop(key, None)
    return keep


def dir_cap_active(target_dir: str, cap: str) -> bool:
    """PathScope 区外闸查询：本上下文存在 dir 授权且 path_within 覆盖。"""
    key = _peer_key()
    if not key or not target_dir:
        return False
    from py.path_scope import path_within
    for e in _active_entries(key):
        if e["kind"] == "dir" and e["cap"] == cap and path_within(target_dir, e["target"]):
            return True
    return False


def call_cap_active(tool_name: str, tool_params: dict, cwd: str) -> bool:
    """工具名闸（_sensitive_approval 规则 C4）查询。"""
    from py.tool_taxonomy import perm_cap
    cap = perm_cap(tool_name)
    if cap is None:
        return False
    key = _peer_key()
    if not key:
        return False
    ents = [e for e in _active_entries(key) if e["cap"] == cap]
    if not ents:
        return False
    if any(e["kind"] == "tool" and e["target"] == tool_name for e in ents):
        return True
    from py import shell_prefix
    if tool_name in shell_prefix.SHELL_TOOLS:
        prefixes = [e["target"] for e in ents if e["kind"] == "cmd"]
        if prefixes and shell_prefix.command_allowed(
                (tool_params or {}).get("command", ""), prefixes):
            return True
    return False


# ==================== turn 窗锚点（chat 入口） ====================

def note_turn_messages(platform: str, peer_id: str, messages) -> None:
    """chat_endpoint wrapper 每请求调用。turn 窗开启时，末用户消息哈希变化
    =新任务开始=收回全部 turn 档授权（session/ttl 不受影响）。"""
    key = (platform or "", peer_id or "")
    st = _TURN_WINDOW.get(key)
    if st is None or not key[1]:
        return
    h = _last_user_hash(messages)
    if st["hash"] is None:
        if h:
            st["hash"] = h
        return
    if h and h != st["hash"]:
        _TURN_WINDOW.pop(key, None)
        lst = _GRANTS.get(key)
        if lst:
            keep = [e for e in lst if e["tier"] != "turn"]
            if keep:
                _GRANTS[key] = keep
            else:
                _GRANTS.pop(key, None)
        logging.getLogger("app").info(
            "[CapGrant] S361 turn 窗关闭（新任务消息）peer=%s", key[1][:24])


def _last_user_hash(messages) -> Optional[str]:
    try:
        for m in reversed(messages or []):
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                if isinstance(c, list):
                    c = "".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
                c = str(c or "")
                if c.strip():
                    return hashlib.md5(c.encode("utf-8", "ignore")).hexdigest()[:12]
    except Exception:
        pass
    return None


# ==================== 管理（面板/测试） ====================

def list_active(peer: str = "") -> List[dict]:
    """peer 非空=只列该 peer（chat 提示词注入用）；空=全量（面板用）。"""
    out = []
    for (plat, peer_id), lst in list(_GRANTS.items()):
        if peer and peer_id != peer:
            continue
        for e in _active_entries((plat, peer_id)):
            out.append({"platform": plat, "peer": peer_id, "cap": e["cap"],
                        "kind": e["kind"], "target": e["target"], "tier": e["tier"]})
    return out


def clear_peer(platform: str, peer_id: str) -> int:
    key = (platform or "", peer_id or "")
    n = len(_GRANTS.pop(key, []) or [])
    _TURN_WINDOW.pop(key, None)
    return n


def clear_all() -> None:
    _GRANTS.clear()
    _TURN_WINDOW.clear()
