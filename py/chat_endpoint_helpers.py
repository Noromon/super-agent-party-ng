# -*- coding: utf-8 -*-
"""S356b: _chat_endpoint_impl 域拆分——纯决策 helper（无副作用/无全局态）。

fast 模型触发判定（主模型与 agent 两分支原本各有一份 25 行复制）、
IM 插话/审批 hold 的单发 SSE 回执（两处复制）、agent 配置按 id/name
查找（两处复制）。server.py 只留调用点——总行数锁死在 3193 的前提下
给巨函数瘦身。
"""
import json
import time

from fastapi.responses import StreamingResponse


def fast_model_condition_pass(fast_cfg, messages, has_files) -> bool:
    """conditional 触发判定：末条 user 文本/图片 + maxLen/noNewline/noFiles。"""
    from py.msg_utils import _extract_text_content  # 局部 import：避免 server 装配环
    last_user_text = ""
    has_image = False
    for msg in reversed(messages):
        if msg.get('role') == 'user':
            content = msg.get('content')
            if isinstance(content, list):
                has_image = any(isinstance(i, dict) and i.get('type') == 'image_url'
                                for i in content)
            last_user_text = _extract_text_content(content)
            break
    max_len = fast_cfg.get('conditionMaxLen', 0)
    if max_len > 0 and len(last_user_text) > max_len:
        return False
    if fast_cfg.get('conditionNoNewline', False) and '\n' in last_user_text:
        return False
    if fast_cfg.get('conditionNoFiles', True) and (has_image or has_files):
        return False
    return True


def fast_model_active(fast_cfg, messages, has_files) -> bool:
    """triggerMode 总判定：always / conditional / 其余=不启用。"""
    mode = fast_cfg.get('triggerMode')
    if mode == 'always':
        return True
    if mode == 'conditional':
        return fast_model_condition_pass(fast_cfg, messages, has_files)
    return False


def hold_reply_stream(rep) -> StreamingResponse:
    """单发 SSE 流（IM 插话回执/审批未决 hold 两处共用原嵌套生成器）。"""
    async def _hold():
        _c = {"id": "agentParty", "object": "chat.completion.chunk",
              "created": int(time.time()), "model": rep["model"],
              "choices": [{"index": 0, "finish_reason": None,
                           "delta": {"role": "assistant",
                                     "content": rep["choices"][0]["message"]["content"]}}]}
        yield f"data: {json.dumps(_c, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"
    return StreamingResponse(_hold(), media_type="text/event-stream")


def find_agent(agents_map, model):
    """按 id 或 name 查 agent 配置（存在性回落与 404 查找两处的唯一事实源）。"""
    agents_map = agents_map or {}
    cfg = agents_map.get(model)
    if cfg:
        return cfg
    for a in agents_map.values():
        if (a or {}).get('name') == model:
            return a
    return None
