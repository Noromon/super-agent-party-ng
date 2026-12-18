# -*- coding: utf-8 -*-
"""S336: 会话防幽灵（定向接管）+ 引擎全局并发硬闸。

事故（凌晨 marathon）：~430 条 / ≈175k token 的巨请求在引擎重启窗口被
openai SDK 自动重放成同体双副本；500 "Context size exceeded" 又被误判瞬断
继续重试；/stop 账本每 peer 只认一条流——两副本各占 ~175k token 把 262k 的
KV 池互挤至双 500；用户新消息被 S188 收进"半死流"队列永不自救。

三件事：
1) claim_turn —— 新消息入口是唯一的接管时刻（方向性：重试/复活的旧轮没有
   接管资格，只有自查退场义务——死人复活只会再死一次，不会反埋后继）；
2) check_alive —— 重试续命/轮边界自查（双保险；entry cancel 仍是主围栏）；
3) wrap_client + slot —— 回环引擎端点并发硬闸：限制同时活跃的"树"数
   （runtimeSettings.engineConcurrency，默认 1）。树=conversation key；
   等工具的轮不持槽（槽只围真实推理请求），故 agent_tool 循环调用的子代理
   不与等待中的父轮互锁；180s 等槽超时强制放行兜底，任何未知路径不死锁。
"""
import asyncio
import logging
import threading
import time

logger = logging.getLogger("app")

_L = threading.Lock()
_OWNER = {}              # conv_key -> {"sid": str, "ts": float} 现任持有者
_ENGINE_LIMIT = 1
_SLOTS = {}              # engine_key -> {"held": set, "waiters": list}

# context-overflow 系错误词表（确定性语义错=非瞬断；也用于触发压缩自救援）
_OVERFLOW_TOKENS = (
    "context size has been exceeded",
    "exceeds the available context",
    "prompt is too long",
    "context length exceeded",
    "maximum context length",
    "reduce the length",
)


def is_context_overflow(exc) -> bool:
    text = str(exc or "").lower()
    return any(tok in text for tok in _OVERFLOW_TOKENS)


def conv_key(request):
    try:
        from py.task_anchor import req_key
        return req_key(request) or None
    except Exception:
        cid = getattr(request, "conversation_id", None)
        return str(cid) if cid else None


# ---------------- 1) 定向接管 ----------------

def claim_turn(conv, cancel_prev=None):
    """新消息入口唯一调用：接管并登记。cancel_prev(prev_sid) 负责取消旧流
    （置 cancelled + task.cancel）并移植其未消费插话——由 server 接线方提供。
    方向性保证：本函数只被"真新消息"调用；任何重试/僵尸路径无接管资格。"""
    if not conv:
        return
    with _L:
        prev = _OWNER.pop(conv, None)
    if prev and prev.get("sid") and cancel_prev is not None:
        try:
            cancel_prev(prev.get("sid"))
        except Exception as e:
            logger.warning("[S336] 接管旧流清理异常（跳过）: %r", e)


def cancel_for_takeover(sid, request=None):
    """接管式取消：旧流终结（done/cancelled + task.cancel，entry 消失即
    stream_relay 消费端自然收尾）；未消费插话移植进新请求（插在最新用户
    消息之前，顺序保真）——幽灵不得吞掉用户的话。"""
    try:
        from py.stream_relay import _active_streams
        entry = _active_streams.get(sid) if sid else None
    except Exception:
        entry = None
    if not entry:
        return
    queue = list(entry.get("_interjections") or [])
    entry["_interjections"] = []
    entry["cancelled"] = True
    entry["done"] = True
    msgs = getattr(request, "messages", None)
    if queue and msgs is not None:
        pos = next((i for i in range(len(msgs) - 1, -1, -1)
                    if (msgs[i].get("role") if isinstance(msgs[i], dict)
                        else getattr(msgs[i], "role", "")) == "user"), len(msgs))
        for j, text in enumerate(queue):
            msgs.insert(pos + j, {"role": "user", "content": text})
        logger.info("[S336] 接管移植未消费插话 %d 条 -> 新轮", len(queue))
    task = entry.get("task")
    if task is not None and not task.done():
        task.cancel()


def register(conv, sid):
    """流启动登记（stream_response register_stream 同点）。"""
    if conv and sid:
        with _L:
            _OWNER[conv] = {"sid": sid, "ts": time.time()}


def release(conv, sid):
    with _L:
        o = _OWNER.get(conv)
        if o and (not sid or o.get("sid") == sid):
            _OWNER.pop(conv, None)


def check_alive(conv, sid) -> bool:
    """现任自查：True=仍是现任/无账（放行）。被接管后 False → 调用方静默退场。"""
    if not conv:
        return True
    with _L:
        o = _OWNER.get(conv)
    return (not o) or (not sid) or o.get("sid") == sid


# ---------------- 2) 引擎并发硬闸 ----------------

def set_engine_limit(raw):
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return
    if n >= 1:
        _ENGINE_LIMIT = n


def _is_gated_engine(base_url) -> bool:
    """仅回环自建引擎（llama.cpp/LM Studio 等单机 KV 池）受闸；云端不限。
    SAP 自身端口（loopback IM 入口/agent_tool）不算引擎——由调用侧排除。
    S387：本机主机名字面量（DESKTOP-XXX:1234）同认——否则硬闸被旁路。"""
    u = str(base_url or "").lower()
    if "127.0.0.1" in u or "localhost" in u or "[::1]" in u:
        return True
    try:
        from urllib.parse import urlparse
        from py.proxy_util import host_is_self
        return host_is_self(urlparse(u).hostname)
    except Exception:
        return False


def _sap_base_marks():
    try:
        from py.get_setting import get_port
        p = str(get_port())
        return ("127.0.0.1:" + p, "localhost:" + p, "[::1]:" + p)
    except Exception:
        return ()


def _slot_state(engine_key):
    st = _SLOTS.get(engine_key)
    if st is None:
        st = {"held": set(), "waiters": []}
        _SLOTS[engine_key] = st
    return st


async def acquire(engine_key, tree):
    """获取引擎槽；返回 release 用 token（None=未限）。同树重入直接放行。
    活会话树插队首、匿名后台任务（mem0/日记/子代理）排队尾——保障主对话
    不被长摘要类任务饿死。"""
    anon = tree in (None, "")
    if anon:
        tree = "anon:%d" % id(asyncio.current_task())
    st = _slot_state(engine_key)
    if tree in st["held"]:
        return None  # 同树重入（理论上等工具的轮不持槽，防御性放行）
    if len(st["held"]) < _ENGINE_LIMIT and not st["waiters"]:
        st["held"].add(tree)
        return tree
    fut = asyncio.get_running_loop().create_future()
    if anon:
        st["waiters"].append((fut, tree))
    else:
        st["waiters"].insert(0, (fut, tree))
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(fut, timeout=180.0)
        return tree
    except asyncio.TimeoutError:
        try:
            st["waiters"].remove((fut, tree))
        except ValueError:
            # 已被 release 派发了槽但超时同刻：撤销派发
            st["held"].discard(tree)
        logger.warning("[S336] 引擎槽等待超时(180s)强制放行 engine=%s held=%d tree=%s",
                       engine_key[:48], len(st["held"]), str(tree)[:24])
        return "forced:" + str(tree)
    finally:
        if t0 and time.monotonic() - t0 > 2.0:
            # S345：带持有者归因——排长队时直接看出是谁压着槽（夺舍僵尸轮）
            logger.info("[S336] 引擎槽排队 %.1fs engine=%s held_by=%s",
                        time.monotonic() - t0, engine_key[:48],
                        ",".join(sorted(str(t)[:24] for t in st["held"])) or "-")


def slot_busy(engine_key: str) -> bool:
    """S391：该引擎当前是否被占用（背压只读判据；不建槽不排队）。"""
    with _L:
        st = _SLOTS.get((engine_key or "").rstrip("/"))
        return bool(st and st["held"])


def release_slot(engine_key, token):
    if not token:
        return
    st = _SLOTS.get(engine_key)
    if st is None:
        return
    if token.startswith("forced:"):
        return
    st["held"].discard(token)
    while st["waiters"]:
        fut, nxt = st["waiters"].pop(0)
        if fut.done():
            continue
        st["held"].add(nxt)
        fut.set_result(None)
        return


# ---------------- 3) client 包装 ----------------

_WATCH_AT = (30.0, 90.0)   # S387：无首响应哨兵档位（测试可调小）
_WATCH_REFS = set()        # 防 GC（loop 只持弱引用）


def _start_stall_watch(ek, kw, watch_at=None):
    """S387：静默哨兵——请求发出后 30s/90s 仍无首 chunk 打 INFO（含请求体
    量级，代理拖包/引擎长算一眼可辨）。ready 由首 chunk 消费或非流式返回
    置位。返回 (ready, task)。"""
    ready = asyncio.Event()

    async def _w():
        for limit in (watch_at or _WATCH_AT):
            try:
                await asyncio.wait_for(ready.wait(), timeout=limit)
                return
            except asyncio.TimeoutError:
                pass
            except Exception:
                return
            try:
                _mb = sum(len(str(m)) for m in (kw.get("messages") or [])) / 1048576.0
                extra = " 请求体≈%.1fMB" % _mb
            except Exception:
                extra = ""
            logger.info("[S387] 引擎请求发出 %ds 仍无响应（代理拖包/引擎计算中）%s engine=%s",
                        limit, extra, str(ek)[:48])

    t = asyncio.ensure_future(_w())
    _WATCH_REFS.add(t)
    t.add_done_callback(_WATCH_REFS.discard)
    return ready, t


def _touch_stream_activity():
    """S387：把引擎最近回包时刻记进本树活跃流 entry（/ctx 可显示）。"""
    try:
        tree = _CURRENT_TREE.get()
        if not tree:
            return None
        o = _OWNER.get(tree)
        if not o:
            return None
        from py.stream_relay import _active_streams
        return _active_streams.get(o.get("sid"))
    except Exception:
        return None


class _SlottedStream:
    """透明代理：槽的生命周期=流的实际消费期间（KV 占用真实窗口）。"""

    def __init__(self, stream, engine_key, token, ready=None, entry=None):
        self._s = stream
        self._ek = engine_key
        self._token = token
        self._released = False
        self._ready = ready
        self._entry = entry

    def _rel(self):
        if not self._released:
            self._released = True
            try:
                release_slot(self._ek, self._token)
            except Exception:
                pass

    async def __aiter__(self):
        try:
            async for chunk in self._s:
                if self._ready is not None:
                    self._ready.set()
                if self._entry is not None:
                    self._entry["last_activity"] = time.time()
                yield chunk
        finally:
            self._rel()

    async def aclose(self):
        try:
            await self._s.aclose()
        finally:
            self._rel()

    def close(self):
        try:
            r = self._s.close()
            if asyncio.iscoroutine(r):
                try:
                    _t = asyncio.ensure_future(r)
                    # S359：清理任务异常自吞（never-retrieved 噪音）；循环已关
                    # 则直接丢弃协程——槽释放走 finally 不受影响
                    _t.add_done_callback(lambda t: t.cancelled() or t.exception())
                except RuntimeError:
                    r.close()
        finally:
            self._rel()

    def __getattr__(self, k):
        return getattr(self._s, k)


def wrap_client(client):
    """给引擎 client 的 chat.completions.create 装并发槽（幂等）。"""
    try:
        comp = client.chat.completions
        orig = comp.create
    except Exception:
        return client
    if getattr(orig, "_s336", False):
        return client

    async def create(*a, **kw):
        base = str(getattr(client, "base_url", "") or "")
        marks = _sap_base_marks()
        if not _is_gated_engine(base) or any(m in base for m in marks):
            return await orig(*a, **kw)
        tree = _CURRENT_TREE.get()
        ek = base.rstrip("/")
        token = await acquire(ek, tree)
        ready, _wt = _start_stall_watch(ek, kw)  # S387：静默哨兵
        if kw.get("stream"):
            try:
                stream = await orig(*a, **kw)
            except BaseException:
                ready.set()
                release_slot(ek, token)
                raise
            return _SlottedStream(stream, ek, token, ready, _touch_stream_activity())
        try:
            return await orig(*a, **kw)
        finally:
            ready.set()
            release_slot(ek, token)

    create._s336 = True
    comp.create = create
    return client


import contextvars  # noqa: E402  (低频，置底部避免噪音)
_CURRENT_TREE = contextvars.ContextVar("s336_tree", default=None)


def bind_tree(conv):
    _CURRENT_TREE.set(conv or None)


def current_tree():
    """当前请求绑定的会话树 key（S337 工具面读取移交目标会话）。"""
    return _CURRENT_TREE.get()


# ---------------- 4) 跨窗自救援：强制压缩一次 ----------------

async def force_compact(messages, settings, client, model, extra_params=None):
    """context-overflow 500 的自救援：无视 L1 预算判定，直接 L2 摘要压缩
    （保留近期对话+摘要头）。成功返回新 messages（调用方就地替换后重发）。"""
    try:
        from py.context_manager import get_context_settings, compact_messages, detect_task_mode
        cm = get_context_settings(settings)
        res = await compact_messages(client, model, messages,
                                     task_mode=detect_task_mode(messages) or "chat",
                                     keep_recent_dialog=cm["keep_recent_dialog"],
                                     extra_params=extra_params or {})
        if not res or not res.get("messages"):
            return None
        logger.warning("[S336] 跨窗自救援：已强制摘要压缩 %d 条消息，重发本请求",
                       res.get("compacted_count", 0))
        return res["messages"]
    except Exception as e:
        logger.warning("[S336] 跨窗自救援压缩失败（放弃救援）: %r", e)
        return None


def tail_trim_overflow(messages, settings):
    """S357b 跨窗第二档：L2 压缩失败/无效后的硬裁——保 system、从最旧
    非 system 起丢至 est 落回水位（上限 35%，防无限裁）。摘要丢失可接受：
    好于整链 500 死。本地 est 已合规仍被服务端判超时（窗口/token 口径差）
    时按 15% 保守试裁。无可裁返回 None（第三档=调用方终止报错）。"""
    from py.context_manager import estimate_tokens_calibrated, get_context_settings
    cm = get_context_settings(settings)
    budget = int(cm["context_window"] * cm["compact_ratio"])
    dropable = [i for i, m in enumerate(messages) if m.get("role") != "system"]
    if len(dropable) <= 4:
        return None
    est0 = estimate_tokens_calibrated(messages, None)
    dropped = set()
    est = est0
    cap = max(1, int(len(dropable) * 0.35))
    for i in dropable:
        if est <= budget or len(dropped) >= cap:
            break
        dropped.add(i)
        est = estimate_tokens_calibrated(
            [m for j, m in enumerate(messages) if j not in dropped], None)
    if not dropped:
        dropped.update(dropable[:max(1, int(len(dropable) * 0.15))])
        est = estimate_tokens_calibrated(
            [m for j, m in enumerate(messages) if j not in dropped], None)
    out = [m for j, m in enumerate(messages) if j not in dropped]
    logger.warning("[S357b] 跨窗第二档：尾窗硬裁 %d 条（est %d→%d，水位 %d）",
                   len(dropped), est0, est, budget)
    return out
