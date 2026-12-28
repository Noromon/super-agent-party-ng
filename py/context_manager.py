# py/context_manager.py
# 上下文管理唯一权威点：token 估算 / L1 工具结果修剪 / tool 配对 sanitizer / 任务模式检测 / L2 LLM 摘要压缩。
# 设计前提：历史所有权在前端（全量重放），压缩结果以"摘要消息 + 近期原文"形式返回，由前端落账。


import logging
import copy
import json
import os
import threading
import time
from py import llm_gate

SUMMARY_HEADER = "【对话摘要·已压缩】"
SUMMARY_FOOTER = "（以上为本会话早前内容的压缩摘要，视为已发生且已确认的事实；不要重做其中已完成的动作，直接基于它继续当前任务。）"
PRUNED_STUB_FMT = "[pruned: {name}, {n} chars — 如需该结果请重新运行对应工具]"

_TOOL_SUMMARY_LIMIT = 300
_ARG_SUMMARY_LIMIT = 160
_MSG_SUMMARY_LIMIT = 700

_agent_summary_prompt = """You are a conversation compactor. Summarize the conversation segment below into a compact, information-dense checkpoint that lets another agent continue the work WITHOUT re-doing anything.

Required structure (in the conversation's own language):
## 原始任务 / Original task
## 已完成 / Completed (steps, files touched with paths, verified facts)
## 进行中 / In progress (what was being done when compacted)
## 未完成 / TODO
## 下一步 / Next step (concrete)
## 关键事实 / Key facts (paths, commands, config values, IDs — keep verbatim)
## 已知错误与坑 / Known errors & gotchas

Rules:
- Keep file paths, commands, identifiers and numbers EXACTLY.
- Never invent facts not present in the transcript.
- Be dense; drop politeness, filler and failed-attempt chatter (but keep their root causes).
- If the transcript contains an existing checkpoint (a message starting with 【对话摘要·已压缩】), MERGE it into the new summary instead of paraphrasing or dropping it: every path, command, ID and verified fact from it must remain recoverable in your output.
"""

_roleplay_summary_prompt = """You are a roleplay chronicle keeper. Compact the roleplay/chat segment below into a chronicle that preserves continuity of story, relationships and promises. Output in the conversation's own language.

Required structure:
## 情节时间线 / Timeline (beats in order, one line each)
## 人物与关系 / Characters & relationship state
## 情感与语气进展 / Emotional & tone progression (current mood between parties)
## 双方约定与承诺 / Promises & commitments made (keep verbatim quotes where important)
## 未兑现话题与悬念 / Unresolved topics & hooks
## 场景/道具/世界观要点 / Scene, props, world facts

Rules:
- Preserve character names, coined terms, inside jokes and quoted lines EXACTLY.
- Do not editorialize or add psychological analysis beyond what happened.
"""


def _role(m):
    if isinstance(m, dict):
        return m.get("role")
    return getattr(m, "role", None)


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", "") or "")
        return "\n".join(p for p in parts if p)
    return "" if content is None else str(content)


def _tcs(m):
    if _role(m) != "assistant":
        return None
    tcs = m.get("tool_calls") if isinstance(m, dict) else getattr(m, "tool_calls", None)
    return tcs or None


# ---------------------------------------------------------------- tokens

_tiktoken_enc = None
_tiktoken_tried = False


def _get_encoder():
    global _tiktoken_enc, _tiktoken_tried
    if _tiktoken_tried:
        return _tiktoken_enc
    _tiktoken_tried = True
    try:
        import tiktoken
        try:
            _tiktoken_enc = tiktoken.get_encoding("o200k_base")
        except Exception:
            _tiktoken_enc = tiktoken.get_encoding("cl100k_base")
    except Exception:
        _tiktoken_enc = None
    return _tiktoken_enc


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    enc = _get_encoder()
    if enc is not None:
        try:
            return len(enc.encode(text))
        except Exception:
            pass
    cjk = 0
    other = 0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef":
            cjk += 1
        else:
            other += 1
    return cjk + max(1, other // 4)


def estimate_tokens(messages, tools=None) -> int:
    total = 0
    for m in messages or []:
        total += 8
        total += estimate_text_tokens(_content_text(m.get("content") if isinstance(m, dict) else getattr(m, "content", None)))
        for tc in _tcs(m) or []:
            fn = tc.get("function") if isinstance(tc, dict) else getattr(tc, "function", None)
            if fn:
                total += estimate_text_tokens((fn.get("name", "") if isinstance(fn, dict) else getattr(fn, "name", "")) +
                                             (fn.get("arguments", "") if isinstance(fn, dict) else getattr(fn, "arguments", "")))
    if tools:
        try:
            total += estimate_text_tokens(json.dumps(tools, ensure_ascii=False)) // 2
        except Exception:
            pass
    return total


# ---------------- S335: usage 实测回灌校准 ----------------
# estimate_tokens 对本地引擎系统性低估 ~12%（ChatML 每消息控制 token、百级
# tools schema 模板渲染、JSON 密集文本 BPE 碎裂）。预算闸门按原估"假安全"，
# 物理窗口早已顶满：agent 长任务在轮中把 completion 挤死，静默断任务，
# 而 L2 自动摘要（est≤budget → return）永远轮不到触发。
# 引擎 usage 实测一到即校准系数，全部预算判定走 estimate_tokens_calibrated；
# 无 usage 场景（XMPP 等）用保守兜底因子。

_CALIB_LOCK = threading.Lock()
_CALIB = {"k": 1.0, "samples": 0}   # 全局兜底 EWM（无模型上下文/冷启动共用）
_CALIB_BUCKETS = {}                 # S354（对齐 opencode 锚点）：按主模型分桶——
_CALIB_LOADED = False               # 云端与本地 ChatML 模板差异大，单因子互相污染
_CALIB_FALLBACK = 1.15
_CALIB_CLAMP = (1.0, 1.6)


def main_model_key(settings) -> str:
    """当前主模型名（校准分桶键）；解析失败返回 ''（走全局兜底）。"""
    try:
        sel = (settings or {}).get("selectedProvider")
        for mp in (settings or {}).get("modelProviders", []):
            if mp.get("id") == sel:
                return str(mp.get("model") or "")
    except Exception:
        pass
    return ""


def _calib_file() -> str:
    from py.get_setting import USER_DATA_DIR
    return os.path.join(USER_DATA_DIR, "token_calib.json")


def _calib_load_locked():
    global _CALIB_LOADED
    _CALIB_LOADED = True
    try:
        with open(_calib_file(), encoding="utf-8") as f:
            d = json.load(f)
        g = d.get("global") or {}
        if g.get("s"):
            _CALIB["k"], _CALIB["samples"] = float(g["k"]), int(g["s"])
        for m, v in (d.get("buckets") or {}).items():
            try:
                _CALIB_BUCKETS[str(m)] = {"k": float(v["k"]), "s": int(v["s"])}
            except Exception:
                pass
    except Exception:
        pass


def _calib_save_locked():
    try:
        with open(_calib_file(), "w", encoding="utf-8") as f:
            json.dump({"global": {"k": _CALIB["k"], "s": _CALIB["samples"]},
                       "buckets": _CALIB_BUCKETS}, f, ensure_ascii=False)
    except Exception:
        pass


def update_token_calibration(est, actual, model=None) -> float:
    """引擎回传 prompt_tokens 时校准：k = EWM(clamp(actual/est))。
    S354 修实注释：双向 EWM（clamp [1.0,1.6]，可回落——旧注释"只上修不下修"
    与实现不符）；给出 model 时同步更新该模型独立桶并整体持久化，返回本次桶值。"""
    if not est or not actual or est <= 0 or actual <= 0:
        return effective_token_factor(model)
    raw = max(_CALIB_CLAMP[0], min(_CALIB_CLAMP[1], actual / est))
    with _CALIB_LOCK:
        if not _CALIB_LOADED:
            _calib_load_locked()
        prev = _CALIB["k"] if _CALIB["samples"] else 1.0
        _CALIB["k"] = round(0.6 * prev + 0.4 * raw, 4)
        _CALIB["samples"] += 1
        out = _CALIB["k"]
        if model:
            b = _CALIB_BUCKETS.setdefault(str(model), {"k": 1.0, "s": 0})
            b["k"] = round(0.6 * (b["k"] if b["s"] else 1.0) + 0.4 * raw, 4)
            b["s"] += 1
            out = b["k"]
        _calib_save_locked()
        return out


def effective_token_factor(model=None) -> float:
    with _CALIB_LOCK:
        if not _CALIB_LOADED:
            _calib_load_locked()
        if model:
            b = _CALIB_BUCKETS.get(str(model))
            if b and b.get("s"):
                return b["k"]
        return _CALIB["k"] if _CALIB["samples"] else _CALIB_FALLBACK


def estimate_tokens_calibrated(messages, tools=None, model=None) -> int:
    return int(estimate_tokens(messages, tools) * effective_token_factor(model))


def token_calibration_state() -> dict:
    with _CALIB_LOCK:
        if not _CALIB_LOADED:
            _calib_load_locked()
        return {"k": _CALIB["k"], "samples": _CALIB["samples"],
                "buckets": {m: dict(v) for m, v in _CALIB_BUCKETS.items()}}


def _reset_token_calibration() -> None:
    """测试隔离专用。"""
    global _CALIB_LOADED
    with _CALIB_LOCK:
        _CALIB["k"], _CALIB["samples"] = 1.0, 0
        _CALIB_BUCKETS.clear()
        _CALIB_LOADED = True  # 隔离态：不回读磁盘（防跨 run 文件污染测试）


# ---------------------------------------------------------------- L1 prune


def prune_tool_results(messages, keep_recent_tools: int = 8, tool_output_budget: int = 0):
    """把旧 tool 消息内容替换为存根。返回 (新messages, 修剪条数)。

    tool_output_budget>0（S192，对齐 opencode token 预算制）：从最新往旧累计，
    工具输出总估算超出预算的部分修剪；keep_recent_tools 退化为保底条数
    （最新 N 条永不剪，即使超预算）。budget=0 保持旧行为（只按条数保尾）。
    """
    msgs = list(messages)
    tool_idx = [i for i, m in enumerate(msgs) if _role(m) == "tool"]
    if tool_output_budget > 0:
        to_prune = []
        kept = 0
        seen = 0
        for i in reversed(tool_idx):
            seen += 1
            if seen <= keep_recent_tools:
                continue
            m = msgs[i]
            tok = estimate_text_tokens(_content_text(m.get("content")) if isinstance(m, dict) else "")
            if kept + tok <= tool_output_budget:
                kept += tok
            else:
                to_prune.append(i)
        to_prune.reverse()
    else:
        to_prune = tool_idx[:-keep_recent_tools] if keep_recent_tools > 0 else tool_idx
    pruned = 0
    for i in to_prune:
        m = msgs[i]
        if not isinstance(m, dict):
            continue
        text = _content_text(m.get("content"))
        stub = PRUNED_STUB_FMT.format(name=m.get("name") or "tool", n=len(text))
        if len(text) > len(stub):
            m = dict(m)
            m["content"] = stub
            msgs[i] = m
            pruned += 1
    return msgs, pruned


# ---------------------------------------------------------------- sanitizer (shared)


def sanitize_tool_pairs(messages):
    """tool 调用与结果配对合法性收敛：丢弃孤立 tool 结果；末尾悬空 tool_calls 清理。"""
    final = []
    pending = set()
    for msg in messages:
        role = _role(msg)
        if role == "tool":
            t_id = msg.get("tool_call_id") if isinstance(msg, dict) else getattr(msg, "tool_call_id", None)
            if t_id and t_id in pending:
                final.append(msg)
                pending.discard(t_id)
            else:
                logging.getLogger("app").info(f"[Sanitizer] 丢弃孤立的 tool 消息: {t_id}")
                continue
        elif role == "assistant":
            tcs = _tcs(msg)
            if tcs:
                for tc in tcs:
                    tid = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                    if tid:
                        pending.add(tid)
            final.append(msg)
        else:
            final.append(msg)

    while final:
        last = final[-1]
        tcs = _tcs(last)
        if tcs and any((tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)) in pending for tc in tcs):
            content = _content_text(last.get("content") if isinstance(last, dict) else getattr(last, "content", None))
            if content.strip():
                logging.getLogger("app").info("[Sanitizer] 清除末尾悬空 tool_calls（保留文本）")
                new_last = dict(last) if isinstance(last, dict) else last
                if isinstance(new_last, dict):
                    new_last.pop("tool_calls", None)
                    final[-1] = new_last
                    break
            else:
                logging.getLogger("app").info("[Sanitizer] 弹出末尾无内容的孤立 tool_call 发起消息")
                final.pop()
                continue
        else:
            break
    return final


# ---------------------------------------------------------------- mode detect


def detect_task_mode(messages) -> str:
    """近窗（最后14条对话消息）存在 tool 活动 → agent，否则 roleplay。"""
    dialog = [m for m in messages or [] if _role(m) not in ("system",)]
    for m in dialog[-14:]:
        if _role(m) == "tool" or _tcs(m):
            return "agent"
    return "roleplay"


# ---------------------------------------------------------------- L2 compact


def _render_transcript(dialog_msgs) -> str:
    lines = []
    for m in dialog_msgs:
        role = _role(m)
        if role == "assistant":
            text = _content_text(m.get("content") if isinstance(m, dict) else getattr(m, "content", None))
            if text.strip():
                lines.append(f"assistant: {text[:_MSG_SUMMARY_LIMIT]}")
            for tc in _tcs(m) or []:
                fn = tc.get("function") if isinstance(tc, dict) else getattr(tc, "function", None)
                if fn:
                    name = fn.get("name", "") if isinstance(fn, dict) else getattr(fn, "name", "")
                    args = (fn.get("arguments", "") if isinstance(fn, dict) else getattr(fn, "arguments", "")) or ""
                    lines.append(f"assistant -> call {name}({args[:_ARG_SUMMARY_LIMIT]})")
        elif role == "tool":
            text = _content_text(m.get("content") if isinstance(m, dict) else getattr(m, "content", None))
            lines.append(f"tool_result: {text[:_TOOL_SUMMARY_LIMIT]}")
        elif role == "user":
            text = _content_text(m.get("content") if isinstance(m, dict) else getattr(m, "content", None))
            if text.strip():
                # S353（对齐 opencode checkpoint merge）：既有摘要头再摘时豁免截断，
                # 旧 checkpoint 的路径/命令/事实不随二次压缩蒸发
                if text.lstrip().startswith(SUMMARY_HEADER):
                    lines.append(f"user: {text}")
                else:
                    lines.append(f"user: {text[:_MSG_SUMMARY_LIMIT]}")
        elif role == "assistant":
            pass
    return "\n".join(lines)


def _split_for_compaction(messages, keep_recent_dialog: int):
    sys_msgs = [m for m in messages if _role(m) == "system"]
    dialog = [m for m in messages if _role(m) != "system"]
    keep_recent_dialog = max(4, keep_recent_dialog)
    if len(dialog) <= keep_recent_dialog + 2:
        return None
    # 避免把 assistant(tool_calls) 与 tool 结果对切开：从切点向前找到安全边界
    split = len(dialog) - keep_recent_dialog
    while split > 1:
        prev = dialog[split - 1]
        cur = dialog[split]
        if _tcs(prev) and _role(cur) == "tool":
            split -= 1
            continue
        if _role(prev) == "assistant" and _role(cur) == "user":
            break
        if _role(prev) == "tool" and _role(cur) in ("assistant", "user"):
            break
        split -= 1
    if split <= 1:
        return None
    return sys_msgs, dialog[:split], dialog[split:]


async def compact_messages(client, model, messages, task_mode=None, focus=None,
                          keep_recent_dialog: int = 12, extra_params=None,
                          reasoner_client=None, reasoner_model=None):
    """L2 摘要压缩。返回 {messages, summary, task_mode, compacted_count} 或 None（无需/无法压缩）。"""
    split = _split_for_compaction(messages, keep_recent_dialog)
    if split is None:
        return None
    sys_msgs, old_dialog, recent_dialog = split
    # S337 保尾：末条=system 时（后台移交唤醒等本轮指令）不参与头部归并，
    # 压完仍贴回尾部——唤醒/注入指令与生成点相邻，指令遵从才可靠。
    tail_sys = None
    if messages and _role(messages[-1]) == "system":
        for _i in range(len(sys_msgs) - 1, -1, -1):
            if sys_msgs[_i] is messages[-1]:
                tail_sys = sys_msgs.pop(_i)
                break

    task_mode = task_mode or detect_task_mode(messages)
    transcript = _render_transcript(old_dialog)
    if not transcript.strip():
        return None
    sys_prompt = _agent_summary_prompt if task_mode == "agent" else _roleplay_summary_prompt
    if focus:
        sys_prompt += f"\nExtra focus for this compaction (weigh these aspects MORE, but still cover all sections): {focus}\n"

    use_client = reasoner_client if (reasoner_client is not None and reasoner_model) else client
    use_model = reasoner_model if (reasoner_client is not None and reasoner_model) else model
    kwargs = {"model": use_model,
              "messages": [
                  {"role": "system", "content": sys_prompt},
                  {"role": "user", "content": f"Conversation segment to compact:\n\n{transcript}"},
              ],
              "stream": False}
    if extra_params:
        kwargs["extra_body"] = extra_params
    try:
        # T-5: compact 摘要调用入闸（/api/compact 独立调用场景是盲区；stream 内重入安全）
        async with llm_gate.gate():
            resp = await use_client.chat.completions.create(**kwargs)
        summary = (resp.choices[0].message.content or "").strip()
    except Exception as e:
        # S331: INFO→WARNING——L2 压缩静默失败=预算防线失效，必须显眼
        logging.getLogger("app").warning(f"[Compact] 摘要调用失败: {e}")
        return None
    if not summary:
        logging.getLogger("app").warning("[Compact] 摘要为空，本轮跳过压缩")
        return None

    summary_msg = {"role": "user", "content": f"{SUMMARY_HEADER}\n{summary}\n{SUMMARY_FOOTER}",
                   "reasoning_content": ""}
    new_messages = sys_msgs + [summary_msg] + recent_dialog
    if tail_sys is not None:
        new_messages.append(tail_sys)
    new_messages = sanitize_tool_pairs(new_messages)
    return {"messages": new_messages, "summary": summary, "task_mode": task_mode,
            "compacted_count": len(old_dialog)}


# ---------------------------------------------------------------- settings helper


def get_context_settings(settings):
    cm = settings.get("contextManagement", {}) or {}
    raw_win = cm.get("contextWindow", 32000)
    # S206：每模型上下文窗口覆盖（卡片级数值优先；auto/缺失走角色默认解析）
    try:
        from py.model_params import provider_overrides
        ov_win = provider_overrides(settings, settings.get("selectedProvider")).get("contextWindow")
        if isinstance(ov_win, (int, float)):
            raw_win = int(ov_win)
    except Exception:
        pass
    if str(raw_win).strip().lower() == "auto":  # S192：引擎真实窗口探测（带缓存）
        from py.ctx_window_probe import resolve_auto_window
        window = resolve_auto_window(settings)
    else:
        try:
            window = int(raw_win or 32000)
        except (TypeError, ValueError):
            window = 32000
    return {
        "enabled": bool(cm.get("enabled", True)),
        "context_window": window,
        "compact_ratio": float(cm.get("compactRatio", 0.8) or 0.8),
        # S333：32k 窗口时代的 4 条保底在 262k 窗口下过紧（重工具轮同轮 stubbing）
        "keep_recent_tools": int(cm.get("keepRecentTools", 8) or 0),
        "keep_recent_dialog": int(cm.get("keepRecentDialog", 12) or 12),
        "auto_agent_compact": bool(cm.get("autoAgentCompact", True)),
        # S333：默认 40000→120000（用户明确要求 0=关闭预算制时 or 0 语义保留）
        "tool_output_budget": int(cm.get("toolOutputBudget", 120000) or 0),
        # S445：L1 触发后的裁剪目标水位比例（0=关；UI 约束 <compactRatio）。
        # 一次裁到位留出余量，避免贴线会话每轮微涨反复 stubbing 击穿 KV 前缀缓存。
        "prune_target_ratio": float(cm.get("pruneTargetRatio", 0.6) or 0),
        # S445：连续 n 次推理请求触发 L1 → 强制 L2（0=关）。
        "l1_streak_compact": int(cm.get("l1StreakCompact", 0) or 0),
    }


# ---------------------------------------------------------------- S445 L1 streak 账本
# 运行期内存（进程重启清零），TTL 防僵尸条目；L2 成功清零。/ctx 与测试 reset 钩子共用。
_L1_STREAK: dict = {}  # conv key -> (count, monotonic ts)
_L1_STREAK_TTL = 6 * 3600.0


def note_l1_trigger(conv_key, triggered):
    """per-conv「连续触发 L1」计数：触发 +1，未触发清零；返回更新后计数。"""
    now = time.monotonic()
    for k in [k for k, (_, ts) in _L1_STREAK.items() if now - ts > _L1_STREAK_TTL]:
        _L1_STREAK.pop(k, None)
    if not conv_key:
        return 0
    if not triggered:
        _L1_STREAK.pop(conv_key, None)
        return 0
    prev, _ = _L1_STREAK.get(conv_key, (0, now))
    cur = prev + 1
    _L1_STREAK[conv_key] = (cur, now)
    return cur


def clear_l1_streak(conv_key):
    _L1_STREAK.pop(conv_key, None)


def reset_l1_streaks():
    _L1_STREAK.clear()
