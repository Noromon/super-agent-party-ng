# -*- coding: utf-8 -*-
"""S337: 后台移交台账（bg_handoff ledger）。

马拉松任务事故面：agent 把长耗时抓取挂到后台进程后，框架对它零记忆——
用户只能人肉轮询"报一下现在的情况"；框架重启后进程彻底失联。本台账让
agent 在收尾前主动移交在途后台任务（label/进程/唤醒条件），框架监视并在
触发时把带状态摘要的 user 唤醒消息注入原会话继续处理（S344：原 system
注入被 strict jinja 模板「System message must be at the beginning」拒 500）：
  ①输出空闲（进程活着但 N 秒无日志）②进程退出（任意一个死亡，附退出码
  与末段日志）③agent 指定时刻 ④用户设置的默认心跳间隔（缺省 0=关）。
一次性触发（退出/定时）fire 即销票；周期告警（idle/心跳）保留票据但带
最小间隔防轰炸；TTL 72h 自动过期。票据落盘 bg_tasks.json，重启接管监视
（失联进程按退出唤醒一次——正是失联唤醒场景需要的提示）。
唤醒通道：平台注册 wake handler（xmpp=原位续流注入 user 唤醒轮）；无 handler
=主动消息通道发文本提示（用户可 /wake 手动触发真唤醒）。
"""
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import uuid

logger = logging.getLogger("app")

TICK_SECONDS = 15
WAKE_WARMUP_SECONDS = 45    # S341：启动后首 tick 延迟——等平台 wake handler（IM client 连接）就绪，防重启接管早于注册
TTL_SECONDS = 72 * 3600
MIN_WAKE_GAP = 60        # 自动唤醒最小间隔（同票）
MIN_MANUAL_GAP = 15      # 手动唤醒最小间隔（防连点）
AUTO_BLOCK_SECONDS = 1800  # 自动唤醒后的处理窗口（agent 销票前不叠加再唤）
MAX_TICKETS_PER_CONV = 8
CLOSED_SUPPRESS_SECONDS = 300  # S427：agent/user 主动关闭某进程票据后，抑制该进程待注入唤醒的窗口
WAKE_PREFIX = "[后台移交唤醒]"  # 唤醒消息固定标题（S344：task_anchor 按此排除伪 user）
BG_LAUNCH_REMEMBER_SECONDS = 6 * 3600  # S428：后台启动记录保留窗（超时不再催办，防陈旧记录长期打扰）

_TICKETS = {}            # id -> dict
_MONITOR_TASK = None
_WAKE_HANDLERS = {}      # platform -> async fn(ticket, wake_text) -> bool(已起推理)
_NOTIFIED_THIS_LOOP = 0  # 观测计数
_RECENT_CLOSED = {}      # S427：conv -> {pid_key(frozenset): closed_ts}，仅 agent/user 主动关闭时记录
_BG_LAUNCHED = {}        # S428：conv -> {os_pid: launch_ts}，框架启动后台进程即记一笔（收尾强制过目用；仅运行期，不落盘）

# ProcessManager 接线（cli_tool 在退出点调用）
_pm_exit_queue = set()   # 刚退出的 OS PID（tick 消费）


def _path() -> str:
    base = os.environ.get("SAP_DATA_DIR") or ""
    if not base:
        try:
            from py.get_setting import get_data_dir
            base = get_data_dir()
        except Exception:
            base = os.path.join(os.path.expanduser("~"), ".super-agent-party")
    return os.path.join(base, "bg_tasks.json")


def load():
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for tid, t in data.items():
                if isinstance(t, dict) and t.get("id") and t.get("state") == "watching":
                    t["restart_check_done"] = False
                    _TICKETS[tid] = t
        if _TICKETS:
            logger.info("[S337] 台账接管 %d 张在途后台移交票据", len(_TICKETS))
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning("[S337] 台账读取失败（按空台账起步）: %r", e)


def _save():
    try:
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_TICKETS, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception as e:
        logger.warning("[S337] 台账落盘失败: %r", e)


def register_wake_handler(platform, fn):
    _WAKE_HANDLERS[platform] = fn


# ---------------- ProcessManager 辅助 ----------------

def on_process_exit(os_pid):
    """cli_tool.ProcessManager 退出点钩子（非阻塞：入队，tick 消费）。"""
    try:
        if os_pid:
            _pm_exit_queue.add(int(os_pid))
    except Exception:
        pass


def _pm_find(os_pid):
    """反查 ProcessManager 账：返回 entry dict 或 None（按 OS PID）。"""
    try:
        from py.cli_tool import process_manager
        for _sid, ent in list(process_manager._processes.items()):
            if ent.get("os_pid") == os_pid:
                return ent
    except Exception:
        pass
    return None


def _pid_alive(pid) -> bool:
    if sys.platform == "win32":
        try:
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                                 capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return str(pid) in (out.stdout or "")
        except Exception:
            return True  # 探测失败保守当活（下轮再判，不误杀监视）
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


def _kill_tree(pid) -> str:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.kill(pid, 15)
        return "已终止 PID %s" % pid
    except Exception as e:
        return "终止 PID %s 失败: %r" % (pid, e)


def _tail_log(entry, n=30) -> str:
    try:
        logs = list(entry.get("logs") or [])[-n:]
        return "\n".join(logs)
    except Exception:
        return ""


# ---------------- S427：按被监视进程去重 / 唤醒抑制（键=被监视 pid 集合，绝不按会话） ----------------

def _pid_key(pids):
    """被监视进程集合归一为 frozenset[int]；空→None（无 pid 票不参与 pid 去重/抑制）。"""
    try:
        s = frozenset(int(p) for p in (pids or []) if str(p).strip())
    except (TypeError, ValueError):
        return None
    return s or None


def _note_closed(conv, pids):
    """agent/user 主动关闭/取消：记录该 conv 下这组 pid 刚被处理，抑制其待注入唤醒。"""
    k = _pid_key(pids)
    if not conv or not k:
        return
    now = time.time()
    d = _RECENT_CLOSED.setdefault(conv, {})
    for kk, ts in list(d.items()):
        if now - ts > CLOSED_SUPPRESS_SECONDS:
            d.pop(kk, None)
    d[k] = now


def _recently_closed(conv, pids) -> bool:
    k = _pid_key(pids)
    if not conv or not k:
        return False
    ts = _RECENT_CLOSED.get(conv, {}).get(k)
    return ts is not None and (time.time() - ts) <= CLOSED_SUPPRESS_SECONDS


def _clear_closed(conv, pids):
    """新登记/合并同一 pid → 清除抑制（否则该进程未来的退出唤醒会被误抑）。"""
    k = _pid_key(pids)
    if conv and k:
        _RECENT_CLOSED.get(conv, {}).pop(k, None)


# ---------------- S428：收尾强制过目后台任务（launch 时刻记账，不依赖进程当前存活） ----------------

def record_bg_launch(conv, os_pid):
    """框架启动后台进程时记一笔（唯一汇聚点 cli_tool.register_process 调用）。
    仅运行期内存，不落盘；超时由 pending 侧 prune。孤儿/重启 churn 后进程即便
    已从 ProcessManager 消失，这笔记录仍在→收尾仍能强制过目（补 L1）。"""
    try:
        pid = int(os_pid)
    except (TypeError, ValueError):
        return
    if not conv:
        return
    now = time.time()
    d = _BG_LAUNCHED.setdefault(conv, {})
    for k, ts in list(d.items()):
        if now - ts > BG_LAUNCH_REMEMBER_SECONDS:
            d.pop(k, None)
    d[pid] = now


def _ticket_covers_pid(conv, pid) -> bool:
    for t in list_tickets(conv=conv):
        if pid in (t.get("pids") or []):
            return True
    return False


def pending_unhandled_launches(conv):
    """本会话启动过、但尚未被在途移交票据覆盖的后台进程 PID（过期项顺手 prune）。"""
    if not conv:
        return []
    now = time.time()
    d = _BG_LAUNCHED.get(conv) or {}
    out = []
    for pid, ts in list(d.items()):
        if now - ts > BG_LAUNCH_REMEMBER_SECONDS:
            d.pop(pid, None)
            continue
        if not _ticket_covers_pid(conv, pid):
            out.append(pid)
    return out


def disown_launches(conv):
    """显式放行（bg_task_close task_id='disown'）：清除本会话未移交的后台启动记录，
    不建票、不杀进程。返回清除数。"""
    if not conv:
        return 0
    n = len(_BG_LAUNCHED.get(conv) or {})
    _BG_LAUNCHED.pop(conv, None)
    return n


_BG_GUARD_MAX = 2  # B 档（硬拦）重试上限：超过则兜底放行并通知，防死循环


def _notify_owner(desc):
    """收尾时仍有未移交后台进程——通知主人知情（warn 卡片）。"""
    try:
        from py import notification_center
        notification_center.emit(
            "system", "会话收尾时存在未移交的后台进程（无 bg_handoff 票据）：%s" % desc,
            level="warn")
    except Exception:
        pass


async def review_before_close(_st, tools_now):
    """S428：收尾强制过目后台任务。本会话启动过后台进程（launch 时刻记账，孤儿/进程已消失
    也算）却无在途移交票据时拦下，逼模型登记 bg_handoff 或显式 disown。返回
    ("block"|"pass", payload) 即采纳；返回 None=不属本闸门，放行给完成闸门后续逻辑。
    开关 systemSettings.bgHandoffGuardHard：关=A=提醒一次后放行+通知；开=B=坚持收尾仍不放行，
    必须登记或显式 disown，受 _BG_GUARD_MAX 兜底。无工具收尾轮（tools_now 空，force_no_tools）
    模型无法调用工具，改为通知主人并放行——但仍先于完成闸门的 tools_now 短路执行，堵 L2 漏网。"""
    from py import engine_gate
    conv = engine_gate.current_tree()
    if not conv:
        return None
    pending = pending_unhandled_launches(conv)
    if not pending:
        return None
    desc = ", ".join("PID %s" % p for p in pending[:3])
    # 无工具收尾轮：这轮模型无法调用 bg_handoff → 通知主人并放行（不空转 block）
    if not tools_now:
        if not _st.get("bg_notified"):
            _st["bg_notified"] = True
            _notify_owner(desc)
            logger.info("[Gate] S428 无工具收尾轮遇未移交后台，通知主人并放行: %s", desc)
        return ("pass", None)
    hard = False
    try:
        from py.get_setting import load_settings
        settings = await load_settings() or {}
        hard = bool((settings.get("systemSettings") or {}).get("bgHandoffGuardHard", False))
    except Exception:
        hard = False
    note = ("【完成闸门】检测到本会话启动过后台进程（%s）却没有在途移交票据：若这是需长时间执行的"
            "任务，请调用 bg_handoff_tool_local 登记移交（框架保证完成后唤醒接手）；若确认无需框架接管"
            "（已完成/与本任务无关），调用 bg_task_close_tool_local 并把 task_id 传 \"disown\" 显式放行。" % desc)
    if not hard:
        if not _st.get("bg_guard_hit"):
            _st["bg_guard_hit"] = True
            logger.info("[Gate] S428 后台未移交，提醒过目(A): %s", desc)
            return ("block", note)
        _notify_owner(desc)
        logger.info("[Gate] S428 后台未移交但模型坚持收尾(A)，放行并通知: %s", desc)
        return ("pass", None)
    n = _st.get("bg_guard_retries", 0) + 1
    if n > _BG_GUARD_MAX:
        _notify_owner(desc)
        logger.warning("[Gate] S428 后台未移交但 B 档重试达上限，放行并通知: %s", desc)
        return ("pass", None)
    _st["bg_guard_retries"] = n
    logger.info("[Gate] S428 后台未移交，B 档强制登记/disown(%d/%d): %s", n, _BG_GUARD_MAX, desc)
    return ("block", note)


# ---------------- 票据生命周期 ----------------

async def _heartbeat_minutes() -> int:
    """用户设置的默认心跳间隔（分钟，0=关）。每 tick 热读。"""
    try:
        from py.get_setting import load_settings
        settings = await load_settings() or {}
        return max(0, int((settings.get("runtimeSettings") or {}).get("bgTaskWakeInterval", 0) or 0))
    except Exception:
        return 0


def _merge_into_existing(t, label, todo_ref, note, idle_seconds, wake_at, hb,
                         hb_source, on_exit):
    """S427：同 pid 集合在途 → 用新参数刷新原票（复用 id），保留唤醒冷却。"""
    now = time.time()
    if label:
        t["label"] = str(label)[:160]
    if todo_ref:
        t["todo_ref"] = str(todo_ref)[:80]
    if note:
        t["note"] = str(note)[:500]
    t["idle_seconds"] = idle_seconds
    t["wake_at"] = wake_at
    t["heartbeat_seconds"] = hb
    t["hb_source"] = hb_source
    t["on_exit"] = bool(on_exit) if t.get("pids") else False
    t["next_heartbeat_at"] = (now + hb) if hb > 0 else None
    t["idle_reset_at"] = now
    t["expires_at"] = now + TTL_SECONDS
    t["restart_check_done"] = True


async def create_ticket(platform, peer_id, conv, label, todo_ref="", note="",
                        os_pids=None, idle_seconds=0, wake_after_seconds=0,
                        repeat_wake_minutes=0, on_exit=True):
    """agent 移交入口（工具调用）。返回 (ticket|None, 回执文本)。"""
    now = time.time()
    if not conv or not label:
        return None, "移交失败：label 与 conv 必填"
    same = [t for t in _TICKETS.values() if t.get("conv") == conv]
    if len(same) >= MAX_TICKETS_PER_CONV:
        return None, ("移交失败：本会话在途移交已达 %d 张上限"
                       "（先 bg_task_close_tool_local 销掉失效票据）" % MAX_TICKETS_PER_CONV)
    pids = []
    for p in os_pids or []:
        try:
            pids.append(int(p))
        except (TypeError, ValueError):
            return None, "移交失败：os_pids 需为整数 PID（list_processes_tool 输出或 echo $!）"
    idle_seconds = int(idle_seconds or 0)
    wake_at = None
    if int(wake_after_seconds or 0) > 0:
        wake_at = now + int(wake_after_seconds)
    hb_source = "agent"
    if int(repeat_wake_minutes or 0) > 0:
        hb = int(repeat_wake_minutes) * 60
    else:
        hb = await _heartbeat_minutes() * 60
        hb_source = "global"
    proc_watch = bool(pids) and (bool(on_exit) or idle_seconds > 0)  # 无 PID 时 on_exit 无意义
    if not proc_watch and not wake_at and hb <= 0:
        return None, "移交失败：没有注册任何唤醒条件（进程/定时/心跳至少其一）"
    if pids and idle_seconds > 0:
        for pid in pids:
            ent = _pm_find(pid)
            if ent is None:
                return None, ("移交失败：idle_seconds 需监视框架内进程日志，"
                              "PID %s 不在 ProcessManager 账上（去框架外进程请用"
                              " wake_after_seconds/心跳代替）" % pid)
    # S427：同 conv + 被监视 pid 集合相等 → 合并刷新在途票（复用 id），不新建；
    # 不同 pid 集合=不同任务各建各票（用集合相等而非交集，避免误合不同任务）。
    # 无 pid 票（纯定时/心跳）不参与 pid 去重，受 MAX_TICKETS_PER_CONV 上限兜底。
    key_pids = _pid_key(pids)
    _clear_closed(conv, pids)  # 新登记/合并=清除该进程抑制，确保其未来退出唤醒不被误抑
    if key_pids:
        for t0 in _TICKETS.values():
            if (t0.get("state") == "watching" and t0.get("conv") == conv
                    and _pid_key(t0.get("pids")) == key_pids):
                _merge_into_existing(t0, label, todo_ref, note, idle_seconds,
                                     wake_at, hb, hb_source, on_exit)
                _save()
                _emit("registered", t0, "已并入现有后台移交票据：%s" % t0["label"])
                return t0, ("[后台移交已并入现有票据 %s] %s\n同一被监视进程已在途，未新建"
                            "（监视条件已按本次刷新）。本轮可正常收尾。" % (t0["id"], t0["label"]))
    tid = "bg-" + uuid.uuid4().hex[:8]
    t = {
        "id": tid, "label": str(label)[:160], "todo_ref": str(todo_ref or "")[:80],
        "note": str(note or "")[:500],
        "platform": platform or "", "peer_id": peer_id or "", "conv": conv,
        "pids": pids, "on_exit": bool(on_exit) if pids else False,
        "idle_seconds": idle_seconds, "wake_at": wake_at,
        "heartbeat_seconds": hb, "hb_source": hb_source,
        "state": "watching",
        "created_at": now, "expires_at": now + TTL_SECONDS,
        "last_wake_at": 0.0, "block_until": 0.0,
        "next_heartbeat_at": (now + hb) if hb > 0 else None,
        "idle_reset_at": now, "restart_check_done": True,
    }
    _TICKETS[tid] = t
    _save()
    _emit("registered", t, "已登记后台移交：%s" % t["label"])
    lines = ["[后台移交已登记 %s] %s" % (tid, t["label"])]
    if t["todo_ref"]:
        lines.append("关联待办：%s" % t["todo_ref"])
    watch = []
    if t["pids"]:
        watch.append("进程 %s" % ",".join(map(str, t["pids"])))
        if t["on_exit"]:
            watch.append("退出唤醒")
        if idle_seconds > 0:
            watch.append("输出空闲 %ds 告警" % idle_seconds)
    if wake_at:
        watch.append("定时唤醒 +%.0f 分钟" % (int(wake_after_seconds) / 60))
    if hb > 0:
        watch.append("心跳 %d 分钟" % (hb // 60))
    lines.append(("监视：%s" % "；".join(watch)) if watch else "无监视条件")
    lines.append("本轮可正常收尾；框架将在触发时唤醒你继续（bg_task_list_tool_local 查票据）。")
    return t, "\n".join(lines)


def get_ticket(tid):
    return _TICKETS.get((tid or "").strip())


def list_tickets(conv=None):
    ts = [t for t in _TICKETS.values() if t.get("state") == "watching"]
    if conv:
        ts = [t for t in ts if t.get("conv") == conv]
    return sorted(ts, key=lambda t: t.get("created_at", 0))


def close_ticket(tid, by="agent"):
    t = _TICKETS.pop((tid or "").strip(), None)
    if not t:
        return False, "未找到票据 %s（可能已触发/已销）" % tid
    _note_closed(t.get("conv"), t.get("pids"))  # S427：记该进程刚被处理，抑制其待注入唤醒
    _save()
    _emit("closed", t, "后台移交票据已注销（%s）：%s" % (by, t["label"]))
    return True, "[已注销 %s] %s（进程不受影响，如需终止请显式终止）" % (t["id"], t["label"])


async def cancel_ticket(tid, by="user"):
    """取消=杀进程树+销票（用户拍板语义）。"""
    t = _TICKETS.get((tid or "").strip())
    if not t:
        return False, "未找到票据 %s（可能已触发/已销）" % tid
    killed = []
    for pid in t.get("pids") or []:
        if _pid_alive(pid):
            killed.append(_kill_tree(pid))
        else:
            killed.append("PID %s 已不在运行" % pid)
    _TICKETS.pop(t["id"], None)
    _note_closed(t.get("conv"), t.get("pids"))  # S427：取消=已处理，抑制该进程待注入唤醒
    _save()
    _emit("cancelled", t, "后台移交已取消（%s）：%s" % (by, t["label"]))
    return True, "[已取消 %s] %s\n%s" % (t["id"], t["label"], "\n".join(killed) or "无登记进程")


def _format_wake(t, reason, detail="") -> str:
    hb = int((t.get("heartbeat_seconds") or 0) // 60)
    lines = ["%s 票据 %s｜任务：%s" % (WAKE_PREFIX, t["id"], t["label"])]
    if t.get("todo_ref"):
        lines.append("关联待办：%s" % t["todo_ref"])
    lines.append("触发：%s" % reason)
    if detail:
        lines.append(detail)
    if t.get("note"):
        lines.append("移交备注：%s" % t["note"])
    lines.append("请检查后台输出与断点状态，按实际进展继续或收尾剩余待办；"
                 "本票处理完毕请用 bg_task_close_tool_local 注销（默认心跳 %d 分钟，0=关）。" % hb)
    return "\n".join(lines)


async def wake_ticket(tid, manual=False) -> str:
    """唤醒一张在途票据（手动 /wake 或通知中心按钮=manual=True，绕自动防重发）。"""
    t = get_ticket(tid)
    if not t or t.get("state") != "watching":
        return "未找到在途票据 %s" % tid
    now = time.time()
    gap = MIN_MANUAL_GAP if manual else MIN_WAKE_GAP
    if now - t.get("last_wake_at", 0) < gap:
        return "票据 %s 刚在 %.0f 秒前唤醒过（%.0fs 冷却）" % (
            t["id"], now - t.get("last_wake_at", 0), gap)
    if not manual and now < t.get("block_until", 0):
        return "票据 %s 上轮唤醒仍在处理窗口（%.0fs 后恢复自动唤醒）" % (
            t["id"], t.get("block_until", 0) - now)
    return await _fire_wake(t, "手动唤醒" if manual else "唤醒", manual=manual)


async def _fire_wake(t, reason, detail="", manual=False):
    # S427：agent/user 刚主动关闭/取消过「同一被监视进程」的票据 → 该进程的自动唤醒
    # 作废（agent 已自行处理，避免 wake-after-close 多余推理）。仅按 pid 集合判定，
    # 绝不按会话——不同 pid 的其它任务唤醒互不影响；手动 /wake 绕过。
    if not manual and _recently_closed(t.get("conv"), t.get("pids")):
        logger.info("[S337] 跳过自动唤醒 %s（%s）：同进程票据刚被处理关闭", t["id"], reason)
        return "已跳过（同进程刚被处理关闭）"
    t["last_wake_at"] = time.time()
    if not reason.startswith("手动"):
        t["block_until"] = t["last_wake_at"] + AUTO_BLOCK_SECONDS  # 处理窗口内不叠加
    _save()
    msg = _format_wake(t, reason, detail)
    _emit("woken", t, "唤醒后台移交（%s）：%s" % (reason, t["label"]))
    fn = _WAKE_HANDLERS.get(t.get("platform") or "")
    if fn is not None:
        try:
            ok = await fn(dict(t), msg)
            if ok:
                logger.info("[S337] 唤醒已起推理 %s（%s/%s）", t["id"], t.get("platform"), reason)
                return "已唤醒（%s）" % t["id"]
        except Exception as e:
            logger.warning("[S337] 唤醒 handler 异常（回落文本提示）: %r", e)
    await _fallback_notify(t, msg)
    return "已发送唤醒提示文本（该平台暂无自动续流 handler）"


async def _fallback_notify(t, msg):
    """无 wake handler：走平台主动消息通道发提示（用户 /wake 触发真唤醒）。"""
    try:
        from py import approval_store
        notify = approval_store._NOTIFY.get(t.get("platform") or "")
        if notify is None:
            logger.info("[S337] 无通知通道 %s，唤醒仅记通知中心", t.get("platform"))
            return
        r = notify(t.get("peer_id") or "", msg)
        if asyncio.iscoroutine(r):
            await r
    except Exception as e:
        logger.warning("[S337] 唤醒提示发送失败: %r", e)


def _emit(kind, t, msg):
    try:
        from py import notification_center
        extra = {"bg_task_id": t["id"], "label": t.get("label", ""),
                 "todo_ref": t.get("todo_ref", ""), "conv": t.get("conv", ""),
                 "platform": t.get("platform", ""), "peer_id": t.get("peer_id", ""),
                 "kind": kind, "actions": ["wake", "cancel"]}
        if kind == "woken":
            extra["wake_text"] = msg  # web 前端自动起轮直接引用这段 system 文本
        notification_center.emit("bg_task", msg, extra=extra)
    except Exception:
        pass


# ---------------- 监视循环 ----------------

async def _evaluate(t):
    """返回 (触发原因, 详情, 触发后动作: keep/close) 或 None。"""
    now = time.time()
    # 全局心跳热载：hb_source=global 的票据跟随设置变化（0=关即停）
    if t.get("hb_source") == "global":
        hb = await _heartbeat_minutes() * 60
        if hb != t.get("heartbeat_seconds"):
            t["heartbeat_seconds"] = hb
            t["next_heartbeat_at"] = (now + hb) if hb > 0 else None
    if now > t.get("expires_at", 0):
        return "TTL 过期", "移交超过 %d 小时自动注销" % (TTL_SECONDS // 3600), "close"
    # ②进程退出（一次性）
    if t.get("on_exit") and t.get("pids"):
        dead = []
        for pid in t["pids"]:
            exited_evt = pid in _pm_exit_queue
            if exited_evt or not _pid_alive(pid):
                dead.append(pid)
        if dead:
            det = []
            for pid in dead:
                ent = _pm_find(pid)
                st = (ent or {}).get("status", "")
                code = ("（%s）" % st) if st else ""
                det.append("进程 PID %s 已退出%s" % (pid, code))
                tl = _tail_log(ent) if ent else ""
                if tl:
                    det.append("末段输出：\n" + tl)
            return "进程退出", "\n".join(det), "close"
    # ①输出空闲（周期告警，触发后重置观察窗）
    if t.get("idle_seconds") and t.get("pids"):
        idle_now = []
        for pid in t["pids"]:
            ent = _pm_find(pid)
            if ent is None:
                continue
            last = max(float(ent.get("last_log_ts") or 0), t.get("idle_reset_at", 0))
            if ent.get("status") == "running" and now - last > t["idle_seconds"]:
                idle_now.append(pid)
        if idle_now and now - t.get("last_wake_at", 0) >= max(MIN_WAKE_GAP, t["idle_seconds"]):
            pid = idle_now[0]
            ent = _pm_find(pid)
            quiet = int(now - max(float((ent or {}).get("last_log_ts") or 0),
                                  t.get("idle_reset_at", 0)))
            t["idle_reset_at"] = now  # 重置观察窗：静默持续才会再报
            tl = _tail_log(ent, 15)
            return ("输出空闲", "PID %s 已 %d 秒无输出（进程仍在运行）——"
                    "可能卡住或已完成，请判断。%s" % (
                        pid, quiet, ("\n末段输出：\n" + tl) if tl else ""), "keep")
    # ③定时（一次性）
    if t.get("wake_at") and now >= t["wake_at"]:
        return "定时唤醒（agent 指定时点已到）", "", "close"
    # ④心跳（周期）
    if t.get("heartbeat_seconds") and t.get("next_heartbeat_at") and now >= t["next_heartbeat_at"]:
        t["next_heartbeat_at"] = now + t["heartbeat_seconds"]
        pstat = []
        for pid in t.get("pids") or []:
            ent = _pm_find(pid)
            pstat.append("PID %s: %s" % (pid, (ent or {}).get("status",
                         "运行中(框架外)" if _pid_alive(pid) else "已退出")))
        return "周期心跳", "\n".join(pstat) or "无登记进程", "keep"
    return None


async def _tick():
    global _NOTIFIED_THIS_LOOP
    _NOTIFIED_THIS_LOOP = 0
    for t in list(_TICKETS.values()):
        if t.get("state") != "watching":
            continue
        # 重启接管：先核对进程存活（失联按退出唤醒——唤醒场景）
        if not t.get("restart_check_done"):
            t["restart_check_done"] = True
            if t.get("pids") and all(not _pid_alive(p) for p in t["pids"]):
                await _fire_wake(t, "框架重启接管：登记进程已失联",
                                 "PID %s 均已不在运行（框架可能重启过）。" % t["pids"])
                if t.get("on_exit"):
                    _TICKETS.pop(t["id"], None)
                _save()
                continue
        try:
            r = await _evaluate(t)
        except Exception as e:
            logger.warning("[S337] 票据 %s 评估异常: %r", t["id"], e)
            continue
        if not r:
            continue
        reason, detail, act = r
        if act == "close":
            _TICKETS.pop(t["id"], None)
            _save()
            await _fire_wake(t, reason, detail)
        elif time.time() >= t.get("block_until", 0):
            await _fire_wake(t, reason, detail)  # 周期告警：处理窗口内不叠加
    _pm_exit_queue.clear()


async def _monitor_loop():
    first = True
    while True:
        try:
            await asyncio.sleep(WAKE_WARMUP_SECONDS if first else TICK_SECONDS)
            first = False
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[S337] 监视循环异常（继续）: %r", e)


def start_monitor():
    global _MONITOR_TASK
    if _MONITOR_TASK is None or _MONITOR_TASK.done():
        _MONITOR_TASK = asyncio.create_task(_monitor_loop())
        logger.info("[S337] 后台移交监视已启动（tick=%ds）", TICK_SECONDS)


def stop_monitor():
    global _MONITOR_TASK
    if _MONITOR_TASK is not None and not _MONITOR_TASK.done():
        _MONITOR_TASK.cancel()
    _MONITOR_TASK = None
