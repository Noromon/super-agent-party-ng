# -*- coding: utf-8 -*-
"""S436：记忆调试观测开关（memorySettings.debug）。

debug=true 时在检索/写入链路输出 [MemDbg] 前缀结构化日志（后端、query 预览、
命中数、top 分数、耗时、写入意图），用于定位"记忆为什么没被召回/为什么写歪"。
关闭时 memdbg 零开销直接返回；日志只进 app logger，不落盘新文件。
"""
import logging


def memory_debug_on(settings) -> bool:
    return bool(((settings or {}).get("memorySettings") or {}).get("debug"))


def preview(text, n: int = 80) -> str:
    t = " ".join(str(text or "").split())
    return (t[:n] + "…") if len(t) > n else t


def backend_name(settings) -> str:
    return str(((settings or {}).get("memorySettings") or {}).get("backend") or "mem0")


def memdbg(settings, op: str, **fields) -> None:
    if not memory_debug_on(settings):
        return
    parts = " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)
    logging.getLogger("app").info(f"[MemDbg] {op} {parts}".rstrip())


def top_score(payload):
    """search 返回结构里第一条的 score（无则 None）。"""
    try:
        results = payload.get("results") if isinstance(payload, dict) else payload
        if results:
            s = results[0].get("score")
            return round(float(s), 4) if s is not None else None
    except Exception:
        pass
    return None
