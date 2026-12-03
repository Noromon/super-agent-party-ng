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


def note_cap_turn(request) -> None:
    """S361: turn 延续窗锚点——身份归一化与 set_current_im_ctx 同步；本 peer
    turn 窗开启期间末用户消息变化=新任务开始=收回 turn 档时效授权。"""
    try:
        from py import cap_grants
        peer = (getattr(request, "peer_id", "")
                or getattr(request, "conversation_id", ""))
        cap_grants.note_turn_messages(
            getattr(request, "platform", "") or "web", peer,
            getattr(request, "messages", None))
        # S361b: 生效中的时效授权注入动态尾（模型与用户同见，防"静默授权"遗忘）
        items = cap_grants.list_active(peer=peer) if peer else []
        if items:
            from py.prompt_builders import append_dynamic_block
            lines = [f"- [{g['tier']}] {g['cap']} {g['kind']}:{g['target']}"
                     for g in items[:20]]
            append_dynamic_block(
                request,
                "\n[生效授权] 用户在时效窗内已批准以下动作（同动作同对象免弹窗）：\n"
                + "\n".join(lines))
    except Exception:
        pass


_STALE_NOTIFIED: set = set()


async def note_restart_leftover(request) -> None:
    """S359: 重启遗留软通知——该 peer 存在早于本进程启动的 #inflight 检查点
    （上一进程被重启打断的事实）时注入动态块，模型首条回复自然交代。

    每 peer 每进程至多注入一次（消耗式，DB 查询同样至多一次）；xmpp 跳过
    （bot 会话就绪已硬通知，避免双重交代）；容错——遗留扫描失败绝不阻塞
    聊天主流程。"""
    try:
        if not (getattr(request, "is_app_bot", False) and getattr(request, "platform", "")
                and getattr(request, "peer_id", "") and request.platform != "xmpp"):
            return
        key = (request.platform, str(request.peer_id))
        if key in _STALE_NOTIFIED:
            return
        _STALE_NOTIFIED.add(key)
        from py.get_setting import PROCESS_START_TS, list_stale_inflight
        stale = [s for s in await list_stale_inflight(PROCESS_START_TS)
                 if s[0] == request.platform and s[1] == str(request.peer_id)]
        if not stale:
            return
        n_steps = stale[0][2]
        from py.prompt_builders import append_dynamic_block
        note = "\n\n[重启遗留] 本会话上一轮曾被后端重启打断"
        if n_steps:
            note += f"（此前约 {n_steps} 步工具调用未完成收尾）"
        note += ("；本平台不自动恢复会话进度。请先简要告知用户上次中断情况，"
                 "再结合本条消息继续处理。\n")
        append_dynamic_block(request, note)
    except Exception:
        pass


def note_reap_alert(request) -> None:
    """S362: 进程内流回收交代——该会话上一条任务流被清道夫回收（超硬龄且持续
    无活动）时注入动态块，模型首条回复主动交代中断点并核对 todo。

    消耗式（pop）：每事故仅交代一次；全平台生效（xmpp 无重启硬通知覆盖此场景）。
    容错——交代失败绝不阻塞聊天主流程。"""
    try:
        from py import stream_relay
        from py.engine_gate import conv_key
        alert = stream_relay.pop_reap_alert(conv_key(request))
        if not alert:
            return
        from py.prompt_builders import append_dynamic_block
        append_dynamic_block(
            request,
            "\n\n[任务中断] 本会话上一条任务流因长时间无活动被系统回收"
            f"（原因：{alert.get('reason', 'unknown')}），执行中的工具副作用可能已中断。"
            "请先向用户简要说明中断情况并提醒核查进行中的操作，再根据本条消息继续；"
            "同时核对 todo 列表，如实交代未完成项。\n")
    except Exception:
        pass
