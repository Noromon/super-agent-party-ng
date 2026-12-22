# -*- coding: utf-8 -*-
"""S162: IM /stop 真实停止——跨平台统一的生成流停止账本与回执编排。

各 IM bot 的流循环在 delta 帧上嗅探 stream_id（服务端流首帧 meta 携带，
与 Web 前端同源协议）记账到本模块；/stop 到达时复用 Web 停止键的同一
通道 POST /v1/streams/cancel/{stream_id}，服务端围栏（工具调度与后续
轮次前检查、批准后到达的工具执行拒绝、resume 410）与主会话界面停止键
完全一致地生效。

账本语义：
- track 幂等，新流首帧覆盖同 peer 旧账（异常路径漏 clear 时旧账无害：
  cancel 命中已结束流得 404 → False，且随即被 pop）。
- cancel 无论成败都 pop 账目，避免陈旧账目长期滞留。
"""
import logging

import aiohttp

from py.internal_api import internal_auth_headers  # S394d: 自调用带真凭据

logger = logging.getLogger("app")


def sniff_stream_id(delta) -> str:
    """从 delta 帧提取 stream_id（服务端首帧 meta；openai SDK 对未知字段
    的透传位置随版本有属性/model_extra 两种形态，双兜底）。"""
    if isinstance(delta, dict):  # qq 系：model_dump 后的 dict delta
        return str(delta.get("stream_id") or "")
    sid = getattr(delta, "stream_id", None) or ""
    if not sid:
        extra = getattr(delta, "model_extra", None) or {}
        if isinstance(extra, dict):
            sid = extra.get("stream_id") or ""
    return str(sid)


class StreamStopLedger:
    def __init__(self):
        # S336: (platform, peer) -> [stream_id...]——同会话多流并存（幽灵副本/
        # 接管残留）场景下旧实现只记最后一条，/stop 杀一漏余；改为有序账本。
        self._active = {}

    def track(self, platform: str, peer: str, delta) -> None:
        if not peer:
            return
        sid = sniff_stream_id(delta)
        if not sid:
            return
        key = (platform, peer)
        lst = self._active.setdefault(key, [])
        if sid not in lst:
            lst.append(sid)
            del lst[:-12]  # 有界：防异常路径无限增长
            # S346：首记 INFO——记账/清账全链路留痕，/stop 空账排障不再靠猜
            logger.info("[S162] 停止账本记账: %s stream=%s", key, sid[:8])

    def clear(self, platform: str, peer: str, sid: str = "") -> None:
        """轮末清账。S346：传 sid 只摘本段流——resume/审批续接轮与旧段循环
        收尾存在竞态（旧段 L 终 clear 曾把新段刚 track 的 sid 整键抹掉，
        /stop 空账根因）；不传 sid=整键清空（未迁移平台的旧语义）。"""
        key = (platform, peer)
        if not sid:
            self._active.pop(key, None)
            return
        lst = self._active.get(key) or []
        if sid in lst:
            lst.remove(sid)
        if not lst:
            self._active.pop(key, None)
        else:
            self._active[key] = lst

    def get(self, platform: str, peer: str) -> str:
        lst = self._active.get((platform, peer)) or []
        return lst[-1] if lst else ""

    def pop(self, platform: str, peer: str) -> str:
        lst = self._active.pop((platform, peer), []) or []
        return lst[-1] if lst else ""

    def pop_all(self, platform: str, peer: str) -> list:
        return self._active.pop((platform, peer), []) or []

    async def cancel(self, platform: str, peer: str) -> bool:
        """经 Web 停止键同一端点取消该 peer 的**全部**活跃生成流（S336：
        幽灵副本场景 /stop 必须一网打尽）。无账/全部失败返回 False。"""
        from py.get_setting import get_port
        ok = False
        for sid in self.pop_all(platform, peer):
            url = f"http://127.0.0.1:{get_port()}/v1/streams/cancel/{sid}"
            try:
                timeout = aiohttp.ClientTimeout(total=3)
                async with aiohttp.ClientSession(timeout=timeout, headers=internal_auth_headers()) as session:
                    async with session.post(url) as resp:
                        if resp.status == 200:
                            logger.info("IM /stop cancelled stream %s (%s/%s)", sid, platform, peer)
                            ok = True
                        else:
                            logger.info("stream cancel %s -> HTTP %s (%s/%s)", sid, resp.status, platform, peer)
            except Exception as exc:
                logger.warning("stream cancel failed (%s/%s): %s", platform, peer, exc)
        return ok


registry = StreamStopLedger()


async def cancel_by_peer(platform: str, peer: str) -> bool:
    """S346 权威取消：服务端经 interject._IM_TARGETS（流注册时的 peer→sid
    映射，插话路由同源）定位该会话现任生成流并执行围栏取消——不依赖
    IM 客户端记账（xmpp 侧 track 曾静默失效，/stop 名存实亡）。"""
    from py.get_setting import get_port
    url = f"http://127.0.0.1:{get_port()}/v1/streams/cancel_by_peer"
    try:
        timeout = aiohttp.ClientTimeout(total=4)
        # S405：S394d 只补了 sid-cancel 与 import，此处变量形态 URL 的自调用漏带
        # 鉴权头 → S394a 后 /v1 默认需 token 必 401 → 权威取消静默降级到 ledger。
        async with aiohttp.ClientSession(timeout=timeout, headers=internal_auth_headers()) as session:
            async with session.post(url, json={"platform": platform,
                                               "peer": str(peer)}) as resp:
                if resp.status == 200:
                    logger.info("IM /stop 权威取消 %s/%s", platform, str(peer)[:24])
                    return True
                logger.info("IM /stop 权威取消未命中 %s/%s -> HTTP %s",
                            platform, str(peer)[:24], resp.status)
    except Exception as exc:
        logger.warning("cancel_by_peer failed (%s/%s): %s", platform, peer, exc)
    return False


async def stop_trace_enabled() -> bool:
    """S357d：/stop 会话史回写开关（systemSettings.stopTraceWriteback，默认开）。
    IM 端无法撤销痕迹，故提供设置页回退；读取失败按默认开处理。"""
    try:
        from py.get_setting import load_settings
        settings = await load_settings()
        return bool((settings or {}).get("systemSettings", {}).get("stopTraceWriteback", True))
    except Exception:
        return True


def build_stop_trace(reply_text: str) -> list:
    """S357d：/stop 会话史痕迹（user+assistant 成对，配对窗/交替约束安全）。
    assistant 内容=用户实际收到的回执，下一轮模型由此知道上一轮是
    用户主动叫停而非自己答完。"""
    return [
        {"role": "user", "content": "/stop"},
        {"role": "assistant", "content": reply_text},
    ]


async def handle_im_stop(platform: str, peer: str, lang: str = "zh") -> tuple:
    """/stop 统一处置：作废待审批（S150 语义）+ 取消活跃生成流。
    S346：权威映射优先（_IM_TARGETS），客户端账本兜底（幽灵多流）；
    回执诚实——无实际动作不再谎报"已停止"（00:39 事故：空账本三连
    "已停止当前输出。"而 LMS 仍在生成）。
    S357d：返回 (reply_text, trace_or_None)——trace 仅在确有实际动作且
    stopTraceWriteback 开关开启时给出（成对消息），由调用方（bot manager）
    写回本平台会话记忆；无动作/开关关 → None。"""
    from py import approval_im, shortcut_commands
    n_pending = 0
    try:
        n_pending = await approval_im.cancel_pending(platform, peer)
    except Exception as exc:
        logger.warning("cancel_pending failed (%s/%s): %s", platform, peer, exc)
    stopped_auth = await cancel_by_peer(platform, peer)
    stopped_ledger = await registry.cancel(platform, peer)
    stopped = stopped_auth or stopped_ledger
    logger.info("[S162] IM /stop %s/%s -> auth=%s ledger=%s pending=%d",
                platform, str(peer)[:24], stopped_auth, stopped_ledger, n_pending)
    parts = []
    if stopped:
        parts.append("已停止正在进行的生成。" if lang != "en" else "Stopped ongoing generation.")
    if n_pending:
        parts.append(f"已作废 {n_pending} 个待审批。" if lang != "en"
                     else f"Discarded {n_pending} pending approval(s).")
    if not parts:
        _none_text = (shortcut_commands.STOP_NONE_EN if lang == "en"
                      else shortcut_commands.STOP_NONE_ZH)
        return _none_text, None
    base = shortcut_commands.STOP_MSG_EN if lang == "en" else shortcut_commands.STOP_MSG_ZH
    reply = base + "".join(f"\n{p}" for p in parts)
    trace = build_stop_trace(reply) if await stop_trace_enabled() else None
    return reply, trace
