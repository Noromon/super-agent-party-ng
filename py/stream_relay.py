# -*- coding: utf-8 -*-
"""断点续传：活跃流缓存与生产者/消费者中继（批 1 自 server.py 迁出）。

纯 asyncio 模块：零 server 私产依赖。生产者（stream/complete 引擎）把每个
SSE chunk 写入 buffer；消费者（首次连接与 resume 端点）按下标读取并可从任意
下标重放；T-4 的释放计数、延迟清理与 TTL 兜底清扫都在本模块内闭环。
消费方：server.py 引擎与端点注册、py/routers/tasks.py（resume/cancel/status）。
"""
import asyncio
import contextlib
import contextvars
import logging
import time
from typing import Dict, Optional

logger = logging.getLogger("app")

# ==================== 断点续传：活跃流缓存 ====================
# 结构: {stream_id: {"buffer": [str, ...], "done": bool, "error": str|None, "new_data": asyncio.Event, "created_at": float, "consumer_count": int}}
_active_streams: Dict[str, dict] = {}
_active_streams_lock = asyncio.Lock()

# 生产者任务通过该 ContextVar 携带自身 stream entry，供 stream_generator
# 在每次工具调度/新一轮 LLM 调用前检查用户是否已点击停止（围栏：
# 取消后不得再产生任何工具副作用）
_current_stream_entry: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "_current_stream_entry", default=None
)


def _stream_cancelled() -> bool:
    entry = _current_stream_entry.get()
    return bool(entry and entry.get("cancelled"))


def _st_cancelled(_st) -> bool:
    """S131: 围栏判定优先用 _st 显式注入的 entry（端点直传对象，
    不依赖 ContextVar 跨任务传播——事故中围栏经
    contextvar 判定从未生效）；entry 缺失时回退 contextvar。"""
    entry = (_st or {}).get("_entry")
    if entry is None:
        entry = _current_stream_entry.get()
    return bool(entry and entry.get("cancelled"))


async def _stream_producer_wrapper(stream_id: str, gen):
    """
    包装原始 stream_generator，作为生产者：
    - 将每个 yield 的 SSE 字符串写入 buffer
    - 生成结束/出错时标记 done/error
    - 捕获 GeneratorExit，确保消费者断开不会终止生产者
    """
    entry = _active_streams[stream_id]
    _current_stream_entry.set(entry)
    try:
        async for sse_chunk in gen:
            # S131/F2: 取消后停止写入 buffer（消费者已退，写入只会无界堆积）
            if not entry.get("cancelled"):
                entry["buffer"].append(sse_chunk)
                entry["last_activity"] = time.time()  # S362: 活性打点（收割判据原料）
            await asyncio.sleep(0)
        entry["done"] = True
    except GeneratorExit:
        # 消费者断开不应终止生产者，标记完成即可
        entry["done"] = True
        logger.info(f"Stream producer {stream_id} received GeneratorExit, marking done")
    except asyncio.CancelledError:
        # 生产者被显式取消（如清理），标记完成
        entry["done"] = True
        raise
    except Exception as e:
        entry["error"] = str(e)
        entry["done"] = True
        logger.error(f"Stream producer {stream_id} error: {e}")
    finally:
        entry["done"] = True
        # S389: IM 流终结兜底——未消费插话自动补发新轮（取消轮丢弃留痕）
        try:
            from py import interject as _ij389
            _ij389.schedule_im_refire(stream_id, entry)
        except Exception as _re389:
            logger.warning("[S389] 补发兜底异常（忽略）: %r", _re389)
        # T-4: 生产者退出统一排程兜底（消费者已全退时 30s 后清理；仍有消费者则由
        # _release_consumer 归零时触发，TTL sweeper 为最终兜底）
        if entry.get("consumer_count", 0) <= 0:
            try:
                asyncio.create_task(_cleanup_stream(stream_id, delay=30.0))
            except RuntimeError:
                pass


async def _stream_consumer_generator(stream_id: str, from_index: int = 0):
    """
    消费者生成器：从 buffer[from_index] 开始读取并 yield。
    使用轮询方式等待生产者产出新数据，避免 Event 引用失效问题。
    在等待新数据时定期发送 SSE 心跳注释，保持连接活跃。
    """
    entry = _active_streams[stream_id]
    idx = from_index
    _heartbeat_counter = 0
    try:
        while True:
            buf = entry["buffer"]
            # 消费所有已缓存但未读的 chunk
            while idx < len(buf):
                yield buf[idx]
                idx += 1
                await asyncio.sleep(0)
            # 如果生产者已完成且无更多数据，退出
            if entry["done"]:
                break
            # 短暂等待后重新检查（轮询，50ms 间隔）
            await asyncio.sleep(0.05)
            # 每 3 秒发送一次 SSE 心跳注释，防止浏览器/代理超时关闭连接
            _heartbeat_counter += 1
            if _heartbeat_counter >= 60:  # 60 * 0.05s = 3s
                _heartbeat_counter = 0
                yield ": heartbeat\n\n"
        # 最终确保消费完所有
        buf = entry["buffer"]
        while idx < len(buf):
            yield buf[idx]
            idx += 1
    except asyncio.CancelledError:
        # 消费者被取消（客户端断开），不删除缓存，生产者继续
        pass
    finally:
        # T-4: 正常结束/断开/取消均释放本消费者的计数（初始 1 由此释放）
        _release_consumer(stream_id)



def _release_consumer(stream_id: str) -> None:
    """T-4: 消费者退出统一释放（含 entry 创建时的初始计数）。
    done 且计数归零 → 排程延迟清理（留重连窗口）。"""
    entry = _active_streams.get(stream_id)
    if not entry:
        return
    entry["consumer_count"] = max(0, entry.get("consumer_count", 0) - 1)
    if entry.get("done") and entry["consumer_count"] <= 0:
        try:
            asyncio.create_task(_cleanup_stream(stream_id, delay=5.0))
        except RuntimeError:
            pass


# T-4: 流缓存 TTL 兜底（created_at 此前写了没人读 = 无 TTL，长挂机线性泄漏）
_STREAM_TTL_DONE = 1800.0
_STREAM_TTL_HARD = 21600.0
_STREAM_TTL_INTERVAL = 300.0
# S362: 硬龄只对持续静默的流生效——last_activity 距今超 idle_ttl 才够格收割；
# 事故定性（通宵任务）：旧判据按 created_at 龄一律杀，把正在生成
# 10,574 tok 的活流当 stale 强杀且全程静默（用户三"没"）。
_STREAM_TTL_IDLE = 1800.0

# S362: 收割告警表（conv_key -> alert dict），消耗式供下一条消息注入交代块
_REAP_ALERTS = {}


def pop_reap_alert(conv_key: str):
    """S362: 弹出式取回收告警（一次性，无则 None）。"""
    return _REAP_ALERTS.pop(conv_key, None)


def _reap_finalize(sid: str, entry: dict, reason: str) -> None:
    """S362 收割前收尾：围栏置位 → buffer 写中断收尾帧 → 通知中心 → 回收告警表。
    用户主动取消/已完成的流不写收尾文案（非异常终局）。整体容错，收割不因收尾失败而失败。"""
    if entry.get("done") or entry.get("cancelled"):
        return
    entry["cancelled"] = True  # 激活 _st_cancelled 围栏：cancel 传播到位前不再产生工具副作用
    entry["error"] = reason
    conv = entry.get("_conv336") or ""
    try:
        import json
        text = ("\u26a0\ufe0f 任务流因长时间无活动被系统回收（超过硬龄上限且窗口内无输出）。"
                "若有长任务在执行，其结果可能未落盘；重发消息即可继续。\n")
        entry["buffer"].append(
            f"data: {json.dumps({'choices': [{'delta': {'content': text}}]}, ensure_ascii=False)}\n\n")
        entry["buffer"].append("data: [DONE]\n\n")
    except Exception:
        pass
    if conv:
        _REAP_ALERTS[conv] = {"reason": reason, "ts": time.time(), "sid": sid}
    try:
        from py import notification_center
        notification_center.emit(
            "error",
            f"任务流被回收：会话 {conv or '未知'}（超硬龄且 {int(_STREAM_TTL_IDLE // 60)} 分钟无活动）",
            level="error", extra={"sid": sid, "conv": conv, "reason": reason})
    except Exception:
        pass


@contextlib.contextmanager
def tool_exec_exempt(_st=None):
    """S362: 工具执行期间豁免收割（含 dispatch_tool 栈内的审批等待）。

    entry 取用 _st["_entry"] 优先、contextvar 兜底（与 _st_cancelled 同规则）；
    无 entry 纯直通零副作用。进入/退出各打一次活性点。"""
    entry = (_st or {}).get("_entry") or _current_stream_entry.get()
    on = isinstance(entry, dict)
    if on:
        entry["tool_exec"] = entry.get("tool_exec", 0) + 1
        entry["last_activity"] = time.time()
    try:
        yield
    finally:
        if on:
            entry["tool_exec"] = max(0, entry.get("tool_exec", 1) - 1)
            entry["last_activity"] = time.time()


def _reap_kill(sid: str, entry: dict) -> None:
    task = entry.get("task")
    if task and not task.done():
        task.cancel()
    entry["done"] = True
    _active_streams.pop(sid, None)


def _stream_ttl_sweep(now: float = None, done_ttl: float = _STREAM_TTL_DONE,
                      hard_ttl: float = _STREAM_TTL_HARD,
                      idle_ttl: float = _STREAM_TTL_IDLE) -> list:
    """TTL 清扫：done 超 done_ttl → 清理；活流超 hard_ttl 且无工具在执行
    （tool_exec==0，长工具/审批等待一律放过）且距最后活动超 idle_ttl →
    收割并留收尾（S362 活性制）。旧 entry 无新字段=按 created_at 兜底（行为兼容）。"""
    now = time.time() if now is None else now
    reaped = []
    for sid, entry in list(_active_streams.items()):
        age = now - entry.get("created_at", now)
        if entry.get("done"):
            if age > done_ttl:
                _reap_kill(sid, entry)
                reaped.append(sid)
            continue
        if age > hard_ttl and not entry.get("tool_exec") and \
                now - (entry.get("last_activity")
                       or entry.get("created_at", now)) > idle_ttl:
            _reap_finalize(sid, entry, "idle-timeout-reaped")
            _reap_kill(sid, entry)
            reaped.append(sid)
    return reaped


async def _stream_ttl_loop():
    while True:
        await asyncio.sleep(_STREAM_TTL_INTERVAL)
        try:
            reaped = _stream_ttl_sweep()
            if reaped:
                logger.warning(f"[T-4] TTL reaped {len(reaped)} stale streams: {reaped[:5]}")
        except Exception as e:
            logger.error(f"T-4 TTL sweep error: {e}")


async def _cleanup_stream(stream_id: str, delay: float = 30.0):
    """延迟清理已完成的流缓存，给客户端足够的重连时间"""
    await asyncio.sleep(delay)

    async with _active_streams_lock:
        entry = _active_streams.get(stream_id)
        if entry and entry.get("consumer_count", 0) <= 0:
            # 取消可能仍在运行的生产者任务
            task = entry.get("task")
            if task and not task.done():
                task.cancel()
            _active_streams.pop(stream_id, None)
            logger.info(f"Stream {stream_id} cache cleaned up")


async def cancel_all_streams_for_shutdown(timeout: float = 5.0):
    """S359: 优雅关停第一步——并发取消全部活跃生产者流。

    与 S185 cancel_all 同围栏语义（置 cancelled/done + task.cancel），差异：
    并发等待+总超时（关停不容忍逐条 1.5s 串行累加）；不调度延迟清理
    （进程将退，缓存随之自灭，反避 "Task was destroyed but it is pending"）。
    价值：引擎连接在循环内及时关闭 → LM Studio 立即 abort 推理，根治
    后端重启后孤儿推理对半开 TCP 黑洞空转；也消除流对象异步清理漏到
    loop 关闭之后的 Event loop is closed 残渣。"""
    async with _active_streams_lock:
        entries = list(_active_streams.items())
        for _sid, entry in entries:
            entry["cancelled"] = True
            entry["done"] = True
    tasks = [e.get("task") for _sid, e in entries
             if e.get("task") and not e["task"].done()]
    for _t in tasks:
        _t.cancel()
    if tasks:
        try:
            await asyncio.wait(tasks, timeout=timeout)
        except Exception as e:
            logger.warning("[S359] 关停等待流取消异常: %r", e)
    not_stopped = sum(1 for t in tasks if not t.done())
    if entries:
        logger.warning("[S359] 关停取消活跃流: total=%d not_stopped=%d",
                       len(entries), not_stopped)
    return len(entries), not_stopped


def note_stream_usage(usage_info, peak=None, request=None, tools=None) -> None:
    """S360b: 每次 LLM 请求 usage 挂账到现任流 entry（/ctx 在途真值）。

    挂点=accumulate_usage 两处（首轮+每工具轮）——每请求刷新（ts 前进=即时性
    契约；轮内 L1/L2 效果只有此处可见，memoryList 原料轮内会虚高）。
    S360c: provider 支持 stream_options.include_usage 时用实测 prompt_tokens；
    不回传（本地引擎等）则降级为 estimate_tokens(request.messages, tools)——
    与 [Context] 管线日志同一把尺的当次实际发送量估算（request.messages 此刻
    =本轮实发拷贝，L1/L2 已生效）。无 entry 静默跳过（观测面零侵入）。"""
    entry = _current_stream_entry.get()
    if not isinstance(entry, dict):
        return
    pt = (usage_info or {}).get("prompt_tokens")
    est = None
    if not pt:
        try:
            from py.context_manager import estimate_tokens
            if request is not None and getattr(request, "messages", None):
                est = estimate_tokens(request.messages, tools)
        except Exception:
            est = None
        if not est:
            return
    entry["last_usage"] = {"prompt_tokens": pt, "est": est,
                           "peak": peak, "ts": time.time()}
