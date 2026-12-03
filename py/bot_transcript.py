# -*- coding: utf-8 -*-
"""S365 bot 完整记录影子表：append-only 的 bot 会话原始消息日志。

bot:* 活动行既是 xmpp 的 LLM 工作记忆又是设置页展示源，会被 S332 压缩
写回整行覆盖（11 月末记录毁灭根因）。bot_transcript 只追加新原始消息
（跳过压缩摘要条目），链缩短时永不回删，运维端始终能读到全程记录。
Best-effort by design：失败仅留痕，绝不影响会话主流程。
"""
import json
import time

import aiosqlite

from py.get_setting import COVS_PATH
from py.token_guard import neutralize_deep

_WINDOW = 4000  # 已见判定窗口：影子尾部的条数上限（正常会话量远小于此）


def _dump(msg):
    return json.dumps(neutralize_deep(msg, "bot-transcript"),
                      ensure_ascii=False, default=str)


def transcript_delta(stored_jsons, current_msgs):
    """纯函数：给出 current_msgs 中尚未记录的消息 JSON 列表。

    memoryList 只会尾部增长或被压缩缩短（老消息被摘要替换）。跳过
    「影子已含有」的最长前缀（压缩摘要条目一并跳过），自首条未记录
    消息起全部追加。重复度极高的完全相同消息可能被误判已记录而漏记
    ——best-effort，可接受。
    """
    seen = set(stored_jsons)
    out = []
    skipping = True
    for msg in current_msgs:
        if not isinstance(msg, dict) or msg.get("role") is None:
            continue
        if msg.get("is_compact_summary"):
            continue
        if skipping and _dump(msg) in seen:
            continue
        skipping = False
        out.append(_dump(msg))
    return out


async def maintain(conv_id, current_msgs, log=None):
    """xmpp _persist_conv 旁路：追加本轮新原始消息（seq 单调递增）。"""
    if not conv_id or not current_msgs:
        return 0
    try:
        async with aiosqlite.connect(COVS_PATH) as db:
            async with db.execute(
                    "SELECT msg FROM bot_transcript WHERE conv_id = ? "
                    "ORDER BY seq DESC LIMIT ?", (conv_id, _WINDOW)) as cur:
                stored = [r[0] for r in await cur.fetchall()][::-1]
            new_items = transcript_delta(stored, current_msgs)
            if not new_items:
                return 0
            async with db.execute(
                    "SELECT COALESCE(MAX(seq), -1) FROM bot_transcript WHERE conv_id = ?",
                    (conv_id,)) as cur:
                base = (await cur.fetchone())[0]
            now = time.time()
            await db.executemany(
                "INSERT OR REPLACE INTO bot_transcript "
                "(conv_id, seq, msg, created_at) VALUES (?, ?, ?, ?)",
                [(conv_id, base + 1 + i, item, now) for i, item in enumerate(new_items)])
            await db.commit()
            return len(new_items)
    except Exception as e:  # shadow must never kill the conversation
        if log:
            log(f"[BotTranscript] maintain failed: {e}")
        return 0


async def load_bot_transcript(conv_id):
    out = []
    try:
        async with aiosqlite.connect(COVS_PATH) as db:
            async with db.execute(
                    "SELECT msg FROM bot_transcript WHERE conv_id = ? ORDER BY seq",
                    (conv_id,)) as cur:
                for (raw,) in await cur.fetchall():
                    try:
                        out.append(json.loads(raw))
                    except Exception:
                        continue
    except Exception:  # 表尚未建立（老库）等：视为无记录
        return []
    return out
