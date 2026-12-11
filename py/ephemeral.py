# -*- coding: utf-8 -*-
"""S382: 无痕对话基建——请求级 contextvar + 磁盘写台账（含 journal 抗崩溃）。

语义（用户裁决）：无痕会话的一切不落日记/记忆/会话库；期间工具产生的磁盘文件
登记进台账，/new 无痕销毁、删无痕会话、退出程序时定点删除；进程崩溃由下次
启动 sweep_journal() 补删。非无痕轮 ephemeral_track() 零开销直返。

云端 API 侧不归本地管（请求照发）；会话进行中文件本就在盘（"退出/new 后销毁"
语义，与用户需求逐字对齐）。
"""
import logging
import os
from contextvars import ContextVar

from py.get_setting import TOOL_TEMP_DIR

# 值=无痕会话 key；非空即处于无痕请求上下文
_EPHEMERAL: ContextVar[str] = ContextVar("ephemeral_conv", default="")
_LEDGER: dict = {}      # conv key -> set(abs path)
_CONV_IDS: set = set()  # 无痕会话 id 注册表（后端登记；ws 保存通道双保险）

_JOURNAL_NAME = "ephemeral_journal.log"


def _journal_path() -> str:
    return os.path.join(TOOL_TEMP_DIR, _JOURNAL_NAME)


def arm(request):
    """请求入口调用：ephemeral=True 时置 is_quarantined + 登记会话 id + 开
    contextvar，返回 reset token（结束可不调——任务上下文随任务消亡）。"""
    if not getattr(request, "ephemeral", False):
        return None
    request.is_quarantined = True
    cid = str(getattr(request, "conversation_id", "") or "anon")
    _CONV_IDS.add(cid)
    return _EPHEMERAL.set(cid)


def is_ephemeral() -> bool:
    return bool(_EPHEMERAL.get())


def arm_conv(conv_id):
    """审批/回调类请求：会话在无痕注册表内才开 contextvar（否则零开销）。"""
    if conv_id and str(conv_id) in _CONV_IDS:
        return _EPHEMERAL.set(str(conv_id))
    return None


def register_conv(conv_id) -> None:
    if conv_id:
        _CONV_IDS.add(str(conv_id))


def is_conv_ephemeral(conv_id) -> bool:
    return conv_id is not None and str(conv_id) in _CONV_IDS


def filter_rows(convs) -> list:
    """ws 保存通道双保险：剔除注册过的无痕会话行（幂等，非无痕零过滤）。"""
    if not _CONV_IDS:
        return list(convs or [])
    return [c for c in (convs or []) if not is_conv_ephemeral((c or {}).get("id"))]


def track(path) -> None:
    """工具写盘点标记：无痕轮把刚落盘文件登记台账+journal；非无痕零开销。"""
    cid = _EPHEMERAL.get()
    if cid:
        track_for(cid, path)


def track_for(conv_id, path) -> None:
    """S383：IM bot 线程无 contextvar——按会话键显式登记（同一台账+journal）。"""
    if not conv_id or not path:
        return
    cid = str(conv_id)
    try:
        p = os.path.abspath(str(path))
    except (TypeError, ValueError):
        return
    _LEDGER.setdefault(cid, set()).add(p)
    try:
        os.makedirs(TOOL_TEMP_DIR, exist_ok=True)
        with open(_journal_path(), "a", encoding="utf-8") as f:
            f.write(cid + "\t" + p + "\n")
    except OSError:
        pass


def _delete_paths(paths) -> int:
    n = 0
    for p in paths:
        try:
            os.remove(p)
            n += 1
        except OSError:
            pass  # 已不存在/无权限：尽力而为
    return n


def purge(conv_id) -> int:
    """删该无痕会话的全部台账文件（删会话/关无痕时调）；journal 同步剔除。"""
    cid = str(conv_id)
    paths = _LEDGER.pop(cid, set())
    try:
        _CONV_IDS.discard(cid)
    except Exception:  # noqa: BLE001
        pass
    n = _delete_paths(paths)
    _journal_rewrite(exclude={cid})
    if n:
        logging.getLogger("app").info(f"[Ephemeral] purge conv={cid[:8]} files={n}")
    return n


def purge_all() -> int:
    """退出程序时调用：清空一切无痕台账文件。"""
    allp = set()
    for k in list(_LEDGER.keys()):
        allp |= _LEDGER.pop(k, set())
    n = _delete_paths(allp)
    try:
        _journal_rewrite(exclude=None)  # 全清
    except Exception:  # noqa: BLE001
        pass
    if n:
        logging.getLogger("app").info(f"[Ephemeral] purge_all files={n}")
    return n


def _journal_rewrite(exclude) -> None:
    """exclude=None 删整个 journal；否则只保留不在 exclude 的行。"""
    jp = _journal_path()
    if exclude is None:
        try:
            os.remove(jp)
        except OSError:
            pass
        return
    try:
        with open(jp, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return
    keep = [ln for ln in lines if ln.split("\t", 1)[0] not in exclude]
    try:
        if keep:
            with open(jp, "w", encoding="utf-8") as f:
                f.write("\n".join(keep) + "\n")
        else:
            os.remove(jp)
    except OSError:
        pass


def sweep_journal() -> int:
    """启动补删：上次崩溃/强杀残留的无痕台账文件（journal 在盘=未销毁）。"""
    jp = _journal_path()
    try:
        with open(jp, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return 0
    paths = set()
    for ln in lines:
        parts = ln.split("\t", 1)
        if len(parts) == 2 and parts[1]:
            paths.add(parts[1])
    n = _delete_paths(paths)
    try:
        os.remove(jp)
    except OSError:
        pass
    if n:
        logging.getLogger("app").info(f"[Ephemeral] startup sweep removed={n}")
    return n
