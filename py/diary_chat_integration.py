import json
import time
import logging
import datetime
import httpx

from py.get_setting import get_port
from py.internal_api import internal_auth_headers  # S394d: 自调用带真凭据
from py.diary_system import append_diary_entry, DEFAULT_BOOK_ID, cn_clock_time

_chat_buffers = {}


def get_chat_buffer(key: str):
    if key not in _chat_buffers:
        _chat_buffers[key] = {
            "messages": [],
            "last_user_msg_time": time.time(),
            "last_activity_time": time.time(),  # S173：assistant 回复也刷新（真空闲语义）
            "book_id": DEFAULT_BOOK_ID,
            "character_name": "",
        }
    return _chat_buffers[key]


def append_to_chat_buffer(key: str, role: str, content: str):
    buf = get_chat_buffer(key)
    buf["messages"].append({"role": role, "content": str(content)[:2000]})
    if len(buf["messages"]) > 200:
        buf["messages"] = buf["messages"][-200:]
    # S173：空闲=用户沉默 且 对话本身无产出。旧语义只随 user 消息重置，
    # agent 连续执行超过 idleMinutes 的长任务期间被误判「空闲」触发总结（事故实证）。
    buf["last_activity_time"] = time.time()
    if role == "user":
        buf["last_user_msg_time"] = time.time()


def update_buffer_identity(key: str, book_id: str = None, character_name: str = ""):
    buf = get_chat_buffer(key)
    if book_id:
        buf["book_id"] = book_id
    if character_name:
        buf["character_name"] = character_name


def get_idle_buffers(idle_minutes: int = 15):
    now = time.time()
    idle_threshold = now - idle_minutes * 60
    result = []
    for key, buf in list(_chat_buffers.items()):
        if not buf["messages"]:
            continue
        # S173：真空闲——用户最后消息 与 最后一次任何产出（含 assistant 回复）
        # 双双超过 idleMinutes 才算空闲；agent 忙（流在跑/刚回复完）一律不入选。
        _last_act = buf.get("last_activity_time") or buf.get("last_user_msg_time", 0)
        if buf["last_user_msg_time"] < idle_threshold and _last_act < idle_threshold:
            result.append((key, buf))
    return result


def clear_chat_buffer(key: str):
    buf = _chat_buffers.get(key)
    if buf:
        buf["messages"] = []
        buf["last_user_msg_time"] = time.time()
        buf["last_activity_time"] = time.time()


_RETRY_AFTER: dict = {}  # key -> 失败后下次允许重试的时间戳（S172：失败退避，防每分钟自调用风暴）
_RETRY_COOLDOWN = 300.0          # S181：默认重试间隔（秒）——可被角色设置 chatSummary.retrySeconds 覆盖
_DEFAULT_READ_TIMEOUT = 120.0    # S181：默认总结响应等待（秒）——可被角色设置 chatSummary.timeoutSeconds 覆盖
_CONNECT_TIMEOUT = 10.0          # 连接超时保持短：连不上就该快失败，慢只慢在"等模型生成"这一段


async def summarize_and_save_buffers(idle_minutes: int = 15, timeout_seconds=None, retry_cooldown=None):
    # S181：本地/慢模型场景下 120s 固定等待不够——超时与重试间隔交由角色设置，
    # 非法值回落默认并钳位（读超时 10~1800s，重试间隔 10~3600s）。
    try:
        read_timeout = float(timeout_seconds) if timeout_seconds else _DEFAULT_READ_TIMEOUT
    except (TypeError, ValueError):
        read_timeout = _DEFAULT_READ_TIMEOUT
    read_timeout = min(max(read_timeout, 10.0), 1800.0)
    try:
        retry_eff = float(retry_cooldown) if retry_cooldown else _RETRY_COOLDOWN
    except (TypeError, ValueError):
        retry_eff = _RETRY_COOLDOWN
    retry_eff = min(max(retry_eff, 10.0), 3600.0)
    http_cfg = httpx.Timeout(_CONNECT_TIMEOUT, read=read_timeout, write=read_timeout, pool=read_timeout)
    idle_list = get_idle_buffers(idle_minutes)
    if not idle_list:
        return
    _now = time.time()
    for key, buf in idle_list:
        if _now < _RETRY_AFTER.get(key, 0.0):
            continue
        try:
            messages_text = ""
            for m in buf["messages"][-50:]:
                role_label = "用户" if m["role"] == "user" else "助手"
                messages_text += f"[{role_label}]: {m['content']}\n"
            if not messages_text.strip():
                clear_chat_buffer(key)
                _RETRY_AFTER.pop(key, None)
                continue

            now_dt = datetime.datetime.now()
            now_str = now_dt.strftime("%Y-%m-%d %H:%M")
            sys_prompt = (
                f"当前时间：{now_str}（{cn_clock_time(now_dt)}）。用户已经 {idle_minutes} 分钟没有与你对话。"
                "请将下方最近的对话记录总结为一篇简短的日记，用第一人称、自然真诚地书写。"
                "只需要总结要点、用户的需求或情绪、以及你的想法，不需要逐条复述。"
                "这是一次纯文本写作任务：禁止调用任何工具/技能，不要操作文件或命令，直接输出日记正文。"
            )
            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"[最近的对话记录]:\n{messages_text}"},
            ]

            port = get_port()
            url = f"http://127.0.0.1:{port}/v1/chat/completions"
            # S391：流式消费——非流式下客户端超时放手后引擎无从 abort，僵尸生成
            # 烧到自然结束（旁观事故链）；SSE 断开即传导引擎中断。read timeout
            # 语义不变（=块间隔超时，卡住照样断）。
            payload = {
                "model": "super-model",
                "messages": messages,
                "stream": True,
                "is_app_bot": True,
                "platform": "diary",
                "enable_tools": [],
            }
            parts = []
            async with httpx.AsyncClient(timeout=http_cfg, headers=internal_auth_headers()) as client:
                async with client.stream("POST", url, json=payload) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        body = line[5:].strip()
                        if body == "[DONE]":
                            break
                        try:
                            obj = json.loads(body)
                        except ValueError:
                            continue
                        choices = obj.get("choices") or [{}]
                        c = (choices[0].get("delta") or {}).get("content")
                        if isinstance(c, str):
                            parts.append(c)
            summary = "".join(parts).strip()
            if summary:
                title = summary.strip().splitlines()[0][:24] if summary.strip() else ""
                await append_diary_entry("chatSummary", summary, title=title,
                                         book_id=buf["book_id"],
                                         character_id=buf["book_id"] if buf["book_id"] != DEFAULT_BOOK_ID else None,
                                         character_name=buf.get("character_name", ""))
                logging.info(f"[DiaryChat] 已自动总结对话到日记 [{buf['book_id']}]")
            clear_chat_buffer(key)
            _RETRY_AFTER.pop(key, None)
        except Exception as e:
            # S172：失败不再于下个 60s tick 立即重放——退避（S181：间隔可配置，默认 5 分钟）；异常打 repr 防空消息
            _RETRY_AFTER[key] = time.time() + retry_eff
            logging.error(f"[DiaryChat] 总结对话失败 [{key}]（{retry_eff:.0f}s 后重试）: {e!r}")
