# -*- coding: utf-8 -*-
"""S337: 后台移交工具面（bg_handoff / bg_task_list / bg_task_close）。

agent 在「已把工作交给自动化工具后台执行、但 todo 未全部完成」的场合调用
bg_handoff_tool_local 登记移交并正常收尾本轮；框架（bg_task_ledger）监视
进程与条件，触发时把带状态摘要的 user 唤醒消息注入本会话继续处理。
"""
import time

from py import bg_task_ledger as _ledger


def _ctx():
    """当前请求上下文 (platform, peer_id, conv_key)。"""
    platform, peer = "", ""
    try:
        from py.approval_store import get_current_im_ctx
        platform, peer = (get_current_im_ctx() or ("", ""))
    except Exception:
        pass
    conv = None
    try:
        from py import engine_gate
        conv = engine_gate.current_tree()
    except Exception:
        pass
    return platform, peer, (conv or peer or "")


def _resolve_process_ids(process_ids):
    """list_processes_tool 的小 id → OS PID。"""
    out = []
    try:
        from py.cli_tool import process_manager
        for sid in process_ids or []:
            ent = process_manager._processes.get(str(sid).strip())
            if not ent:
                return None, ("process_ids 里 '%s' 不在 ProcessManager 账上"
                              "（用 list_processes_tool 查有效 id；框架外进程用 os_pids）" % sid)
            op = ent.get("os_pid")
            if not op:
                return None, "进程 '%s' 无 OS PID 记录" % sid
            out.append(int(op))
    except Exception as e:
        return None, "process_ids 解析失败: %r" % e
    return out, ""


async def bg_handoff_tool_local(label: str = "", process_ids: list = None, os_pids: list = None,
                                notify_on_exit: bool = True, idle_seconds: int = 0,
                                wake_after_seconds: int = 0, repeat_wake_minutes: int = 0,
                                todo_ref: str = "", note: str = "") -> str:
    platform, peer, conv = _ctx()
    pids, err = _resolve_process_ids(process_ids)
    if err:
        return "移交失败：" + err
    pids = list(pids or []) + [int(p) for p in (os_pids or []) if str(p).strip()]
    t, text = await _ledger.create_ticket(
        platform, peer, conv, label, todo_ref=todo_ref, note=note, os_pids=pids,
        idle_seconds=idle_seconds, wake_after_seconds=wake_after_seconds,
        repeat_wake_minutes=repeat_wake_minutes, on_exit=notify_on_exit)
    return text


async def bg_task_list_tool_local() -> str:
    _platform, _peer, conv = _ctx()
    ts = _ledger.list_tickets(conv=conv or None)
    if not ts:
        return "当前会话没有在途后台移交票据。"
    now = time.time()
    lines = ["在途后台移交（%d 张）：" % len(ts)]
    for t in ts:
        seg = ["- %s %s" % (t["id"], t.get("label", ""))]
        if t.get("todo_ref"):
            seg.append("｜待办:%s" % t["todo_ref"])
        if t.get("pids"):
            st = []
            for pid in t["pids"]:
                ent = _ledger._pm_find(pid)
                st.append("PID %s=%s" % (pid, (ent or {}).get("status",
                            "运行中(框架外)" if _ledger._pid_alive(pid) else "已退出")))
            seg.append("｜" + ",".join(st))
        conds = []
        if t.get("on_exit"):
            conds.append("退出唤醒")
        if t.get("idle_seconds"):
            conds.append("空闲%s秒" % t["idle_seconds"])
        if t.get("wake_at"):
            conds.append("定时+%.0f分" % max(0, (t["wake_at"] - now) / 60))
        if t.get("heartbeat_seconds"):
            conds.append("心跳%d分" % (t["heartbeat_seconds"] // 60))
        seg.append("｜监视:" + "/".join(conds) if conds else "｜无监视条件")
        seg.append("｜剩余%.0fh" % max(0, (t.get("expires_at", 0) - now) / 3600))
        lines.append("".join(seg))
    return "\n".join(lines)


async def bg_task_close_tool_local(task_id: str = "") -> str:
    tid = (task_id or "").strip()
    # S428：哨兵 disown=显式放行本会话未移交的后台启动（不建票、不杀进程），
    # 让收尾强制过目闸门放行。空 task_id 仍走 close_ticket 返回「未找到」。
    if tid.lower() in {"disown", "*", "all"}:
        conv = _ctx()[2]
        if not conv:
            return "放行失败：无会话上下文"
        n = _ledger.disown_launches(conv)
        return ("[已显式放行后台任务] 本会话 %d 个未移交的后台启动已记为无需框架接管"
                "（进程不受影响）。若其中仍有需完成的长任务，请改用 bg_handoff_tool_local 登记。" % n)
    ok, msg = _ledger.close_ticket(task_id, by="agent")
    return msg
