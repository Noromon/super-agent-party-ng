# -*- coding: utf-8 -*-
"""S188: 插话（interject）队列——连续生成期间用户消息不丢失、不并发打流。

语义（用户拍板）：
- 生成期间到达的用户消息：web 经 /v1/streams/{sid}/interject 入队、IM 在
  chat 入口拦截入队——当前最小推理单元（思考+回应/工具调用）结束后，在
  轮边界注入 request.messages，随下一轮推理一并处理；
- 审批挂起期间的 IM 消息进挂起区（_HELD），批复闭环（同意/拒绝/超时自动
  拒绝）时由 approval_store._fire 并入快照消息随重放续跑；
- 流自然结束/被用户停止而未消费的插话由前端兜底（自动补发/留待发区）；
- S389：IM 渠道（无待发区可用）流自然终结时未消费插话由后端自动补发新轮
  （各渠道 register_refire 注册补发函数）；用户主动取消=静默意愿，丢弃留痕。

本模块零业务依赖（仅标准库+仓内轻模块），不得反向 import server。
"""
import asyncio
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("app")

_IM_TARGETS: Dict[Tuple[str, str], str] = {}   # (platform, peer_id) -> stream_id
_HELD: Dict[Tuple[str, str], List[str]] = {}   # (platform, peer_id) -> [content]
_STREAM_IM: Dict[str, Tuple[str, str]] = {}    # S389: stream_id -> (platform, peer_id)
_REFIRE: Dict[str, Callable[[str, List[str]], Any]] = {}  # S389: platform -> async fn(peer, texts)

MAX_INTERJECT_LEN = 8000


def register_stream(request, stream_id: str, entry: Dict[str, Any]) -> None:
    """流启动登记：挂队列容器；IM 渠道会话登记 peer→stream 目标。"""
    try:
        entry.setdefault("_interjections", [])
        if (getattr(request, "is_app_bot", False) and getattr(request, "platform", "")
                and getattr(request, "peer_id", "")):
            _IM_TARGETS[(request.platform, request.peer_id)] = stream_id
            _STREAM_IM[stream_id] = (request.platform, request.peer_id)  # S389 终结补发反查
    except Exception as e:  # 登记失败不伤主流程
        logger.warning("[S188] register_stream 异常（忽略）: %r", e)


def register_refire(platform: str, fn: Callable[[str, List[str]], Any]) -> None:
    """S389：渠道注册补发函数 async fn(peer_id, texts)——流自然终结时未消费
    插话合并成一条用户消息重走正常轮（幂等覆盖；teardown 时 unregister）。"""
    _REFIRE[platform] = fn


def unregister_refire(platform: str, fn=None) -> None:
    if platform in _REFIRE and (fn is None or _REFIRE[platform] is fn):
        _REFIRE.pop(platform, None)


def schedule_im_refire(stream_id: str, entry: Dict[str, Any]) -> int:
    """S389：生产者终结兜底（stream_relay._stream_producer_wrapper finally 调用）。

    自然终结且队列有未消费插话 → 起任务经渠道补发函数自动开新轮；
    用户取消（cancelled）→ 静默意愿，丢弃留痕。返回补发条数。"""
    key = _STREAM_IM.pop(stream_id, None)
    texts = list((entry or {}).get("_interjections") or [])
    if isinstance(entry, dict):
        entry["_interjections"] = []
    if not key or not texts:
        return 0
    if entry.get("cancelled"):
        logger.info("[S389] 流已取消，%d 条 IM 插话丢弃（用户已要求停止）%s:%s",
                    len(texts), key[0], str(key[1])[:8])
        return 0
    fn = _REFIRE.get(key[0])
    if not fn:
        logger.info("[S389] 平台 %s 未注册补发渠道，%d 条 IM 插话丢弃", key[0], len(texts))
        return 0

    async def _run():
        try:
            await fn(key[1], texts)
            logger.info("[S389] IM 插话已自动补发新轮 %s:%s ×%d",
                        key[0], str(key[1])[:8], len(texts))
        except Exception as e:
            logger.warning("[S389] IM 插话补发新轮异常（丢弃）%s:%s: %r",
                           key[0], str(key[1])[:8], e)

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        logger.info("[S389] 事件循环不可用，%d 条 IM 插话丢弃", len(texts))
        return 0
    return len(texts)


def _alive(entry) -> bool:
    # S336：生产者任务已终结而账未清=尸体流——插话入队将永不被消费，判死
    if not entry or entry.get("done") or entry.get("cancelled"):
        return False
    _t = entry.get("task")
    return not (_t is not None and _t.done())


def _clean(content) -> str:
    return str(content or "").strip()[:MAX_INTERJECT_LEN]


async def web_interject(active_streams: Dict[str, Any], stream_id: str, content) -> bool:
    """web 插话入队。流不存在/已终结 → False（前端转兜底路径）。"""
    text = _clean(content)
    if not text:
        return False
    entry = active_streams.get(stream_id)
    if not _alive(entry):
        return False
    entry.setdefault("_interjections", []).append(text)
    logger.info("[S188] web 插话入队 stream=%s len=%d", str(stream_id)[:8], len(text))
    return True


def _last_user_content(request) -> str:
    for m in reversed(getattr(request, "messages", None) or []):
        if isinstance(m, dict) and m.get("role") == "user":
            return _clean(m.get("content"))
    return ""


def _static_reply(request, note: str) -> Dict[str, Any]:
    return {
        "id": "agentParty", "object": "chat.completion", "created": int(time.time()),
        "model": getattr(request, "model", "") or "super-model",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": note}}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


async def im_intercept(request) -> Optional[Dict[str, Any]]:
    """IM 入口拦截：活跃流→注入队列；审批挂起→挂起区；均无→None 走正常流程。

    返回静态回执 dict（OpenAI completion 形态）时调用方直接应答，不再起流。
    S346：首 token 为停止指令（逃逸过客户端指令分支的 /stop）→ 直接围栏
    取消+作废审批，指令文本一律吞掉不再起轮——插话队列只捎话不执行，
    控制指令必须在最后一道关卡有真执行兜底。"""
    try:
        key = (request.platform, request.peer_id)
        text = _last_user_content(request)
        if not text:
            return None
        from py import approval_store, shortcut_commands
        if shortcut_commands.parse_im_action(text) == "stop":
            return await _exec_stop(request, key)
        if approval_store.has_pending(request.platform, request.peer_id):
            _HELD.setdefault(key, []).append(text)
            logger.info("[S188] IM 插话挂起（审批未决）%s:%s len=%d",
                        request.platform, str(request.peer_id)[:8], len(text))
            return _static_reply(request, "[已排队] 你的消息将在审批闭环后合并处理。")
        from py.stream_relay import _active_streams
        sid = _IM_TARGETS.get(key)
        entry = _active_streams.get(sid) if sid else None
        if _alive(entry):
            entry.setdefault("_interjections", []).append(text)
            logger.info("[S188] IM 插话入队 %s:%s stream=%s len=%d",
                        request.platform, str(request.peer_id)[:8], str(sid)[:8], len(text))
            return _static_reply(request, "[已排队] 你的消息将在下一轮推理中一并处理。")
        _IM_TARGETS.pop(key, None)  # 陈旧目标清理
    except Exception as e:
        logger.warning("[S188] im_intercept 异常（放行原流程）: %r", e)
    return None


async def _exec_stop(request, key: Tuple[str, str]) -> Dict[str, Any]:
    """S346：停止指令执行兜底——作废待审批 + 现任活跃流围栏取消。
    复用 tasks.cancel_stream_endpoint 同一函数体（语义零漂移）。"""
    n_pending = 0
    try:
        from py import approval_im
        n_pending = await approval_im.cancel_pending(key[0], key[1])
    except Exception as e:
        logger.warning("[S188] stop 作废审批异常（跳过）: %r", e)
    stopped = False
    try:
        from py.routers.tasks import cancel_stream_endpoint
        from py.stream_relay import _active_streams
        sid = _IM_TARGETS.get(key)
        entry = _active_streams.get(sid) if sid else None
        if _alive(entry):
            resp = await cancel_stream_endpoint(sid)
            stopped = isinstance(resp, dict) and resp.get("cancelled") is True
        if sid and not stopped:
            _IM_TARGETS.pop(key, None)
    except Exception as e:
        logger.warning("[S188] stop 取消流异常（跳过）: %r", e)
    logger.info("[S188] 停止指令兜底执行 %s:%s -> stopped=%s pending=%d",
                key[0], str(key[1])[:8], stopped, n_pending)
    note = "已停止当前输出。" if stopped else "未找到进行中的生成（可能已结束）。"
    if n_pending:
        note += f"\n已作废 {n_pending} 个待审批。"
    return _static_reply(request, note)


def ctx_state(platform: str, peer: str) -> Dict[str, Any]:
    """S347：/ctx 实时状态——本会话现任生成流（sid+插话队列长度）与
    审批挂起区条数。无活流时 stream_id 置空（陈旧登记顺带清理）。"""
    key = (platform, peer)
    held = len(_HELD.get(key) or [])
    sid = _IM_TARGETS.get(key)
    if not sid:
        return {"stream_id": "", "queued": 0, "held": held}
    from py.stream_relay import _active_streams
    entry = _active_streams.get(sid)
    if not _alive(entry):
        _IM_TARGETS.pop(key, None)
        return {"stream_id": "", "queued": 0, "held": held}
    return {"stream_id": sid, "queued": len(entry.get("_interjections") or []),
            "held": held,
            # S360：引擎实测 usage（有则透传给 /ctx 渲染在途真值）
            "last_usage": entry.get("last_usage"),
            # S387：引擎最近回包时刻（区分「在途计算」与「无流量假死」）
            "last_activity": entry.get("last_activity")}


def take_held(key: Tuple[str, str]) -> List[str]:
    """批复闭环时取出挂起消息（approval_store._fire 调用，并入重放快照）。"""
    items = _HELD.pop(key, [])
    if items:
        logger.info("[S188] IM 挂起插话释放 %s:%s ×%d", key[0], str(key[1])[:8], len(items))
    return items


def drain_inject(_st: Dict[str, Any], request) -> List[str]:
    """轮边界注入口：弹空队列，逐条以 role=user 追加进 request.messages，
    返回注入确认（ack）SSE 帧列表（前端据此气泡转正/清待发区）。"""
    entry = _st.get("_entry") if isinstance(_st, dict) else None
    if not isinstance(entry, dict):
        return []
    queue = entry.get("_interjections") or []
    if not queue:
        return []
    frames: List[str] = []
    for text in queue:
        try:
            request.messages.append({"role": "user", "content": text})
        except Exception:
            continue
        frames.append("data: " + json.dumps(
            {"choices": [{"delta": {"interject": {"content": text}}}]},
            ensure_ascii=False) + "\n\n")
    entry["_interjections"] = []
    if frames:
        logger.info("[S188] 轮边界注入插话 ×%d（随下一轮推理处理）", len(frames))
    return frames
