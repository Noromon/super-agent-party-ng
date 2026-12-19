# -*- coding: utf-8 -*-
"""S394：IM 渠道发送者白名单单点（审计 E5：九渠道曾全员可驱动 agent）。

语义（兼容优先、配置即收紧）：
  - settings.imPeerSettings.roster[platform] 为空 → 放行（旧行为），首次命中打
    一条 INFO 提醒「该平台未登记任何对端」；同时 record_seen 让主人能在
    deploy-bot「已见未登记」里一键登记。
  - 非空 → 仅 roster 成员放行；被拒者仍记 seen（主人可见其 id 后决定登记与否）。

各 bot manager 在消息入口取「发送者用户 id」（私聊=对方 user id；群聊=群内
发言人 user id，非群 id）调 sender_allowed；拒绝时按需回一行提示（回与不回
由渠道策略决定，静默拒绝是默认——不给探测者确认信号）。
"""
import logging
import threading

_log = logging.getLogger("app")
_warned = set()
_lock = threading.Lock()


def _roster_platform(settings, platform):
    roster = ((settings or {}).get("imPeerSettings") or {}).get("roster") or {}
    plat = roster.get(platform) or {}
    return plat if isinstance(plat, dict) else {}


def sender_allowed(platform: str, sender_id: str, settings: dict):
    """返回 (allowed, reason)。reason 仅内部日志用，是否回给对端由调用方决定。"""
    plat = _roster_platform(settings, platform)
    if not plat:
        with _lock:
            if platform not in _warned:
                _warned.add(platform)
                _log.warning(
                    "[IMAccess] 平台 %s 未登记任何对端（imPeerSettings.roster 为空）："
                    "当前任何知道 bot 的人都能驱动 agent。建议在 部署-Bot → IM 对端名录 "
                    "登记成员（seen 列表一键添加）。", platform)
        return True, ""
    if str(sender_id or "") in plat:
        return True, ""
    return False, f"sender {sender_id!r} not in roster[{platform}]"


def record_and_check(platform: str, sender_id: str, settings: dict):
    """record_seen + 白名单判定 一步式。seen 无论放行与否都记（主人可见才能管理）。"""
    try:
        from py.peer_identity import record_seen
        record_seen(platform, sender_id)
    except Exception:
        pass
    return sender_allowed(platform, sender_id, settings)
