# -*- coding: utf-8 -*-
"""S432 阶段2：sap_extract——两阶段记忆提取/维护管线（去 mem0 自研）。

 mem0 的两段 LLM（事实提取 + ADD/UPDATE/DELETE 决策）提示词本就是 fork
自写（S134/S231），此处只把「执行壳」也收回自管：
- 输出格式从 JSON 改为行协议（本地量化模型对大 JSON 极易碎，S134 的
  repair_loose_json 就是给这个坑打的补丁）；解析仍向下兼容 JSON 形状。
- 决策阶段的库内候选直接来自 sap_mem.search（同源同库，无 mem0 三表漂移）。
- 一轮操作经 SapMem.apply_ops 批量单事务落库。
两个提示词均保留 S231 归因铁律（用户/助手不得互换）。
"""
import json
import logging
import re

from py.mem_debug import memdbg, preview

FACT_PROMPT = """你是记忆提取器。阅读【用户消息】与【助手回复】，只提取值得跨会话长期记住的用户相关信息。
规则：
1. 最多 3 条，每条不超过 40 字；没有值得记的就只输出一行 NONE。
2. 主语分清「用户…」与「助手…」，不得互换：用户的偏好/约定/事实归用户，助手的承诺/设定归助手。
3. 寒暄、任务过程细节、一次性操作指令不要；偏好、约定、长期事实、环境信息要。
输出：每行一条事实原文，不要编号、不要 JSON、不要任何解释。

【用户消息】
{user}

【助手回复】
{reply}
"""

DECIDE_PROMPT = """你是记忆库维护器。库内已有相近记忆（每行 id|内容）：
{existing}

本轮新提取的事实（每行一条）：
{facts}

对每条事实输出一个操作，每行一个，格式严格如下，不要解释：
ADD|<新记忆内容>
UPDATE|<id>|<合并后的新内容>
DELETE|<id>
NONE
规则：与库内记忆重复用 NONE；相近就 UPDATE 合并（双方信息都不得丢失，
尤其原有约定的主语）；新事实明确否定库内旧记忆才 DELETE；全新才 ADD。
"""


def parse_facts(raw: str) -> list:
    """行协议为主、JSON 兼容的提取结果解析（去重、封顶由调用侧 limit 控制）。"""
    raw = str(raw or "").strip()
    if not raw or raw.upper() == "NONE":
        return []
    if raw.startswith("```"):
        raw = raw.strip("`").strip()
        if raw.lower().startswith("text"):
            raw = raw[4:].strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            facts = obj.get("facts") if isinstance(obj, dict) else None
            if isinstance(facts, list):
                return [str(f).strip() for f in facts if str(f).strip()]
        except Exception:  # noqa: BLE001
            pass
    out = []
    for ln in raw.splitlines():
        ln = ln.strip()
        if len(ln) >= 2 and (ln[0] in "-*•》「" or ln[0].isdigit()):
            ln = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", ln).strip()
        if not ln or ln.upper() == "NONE":
            continue
        if ln.startswith(("{", "[")):  # JSON 残片走 JSON 分支失败后不作事实收编
            continue
        if ln not in out:
            out.append(ln)
    return out


def parse_ops(raw: str) -> list:
    """决策输出 → ops 列表。行协议 ADD|text / UPDATE|id|text / DELETE|id；
    兼容 mem0 旧式 {"memory":[{"event":...,"data"/"text":...}]}。坏行丢弃。"""
    raw = str(raw or "").strip()
    if not raw or raw.upper() == "NONE":
        return []
    if raw.startswith("```"):
        raw = raw.strip("`").strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            mems = obj.get("memory") if isinstance(obj, dict) else None
            ops = []
            for m in mems or []:
                if not isinstance(m, dict):
                    continue
                ev = str(m.get("event") or "").upper()
                text = str(m.get("text") or m.get("data") or m.get("memory") or "").strip()
                mid = str(m.get("id") or "")
                if ev == "ADD" and text:
                    ops.append({"op": "ADD", "text": text})
                elif ev == "UPDATE" and mid and text:
                    ops.append({"op": "UPDATE", "id": mid, "text": text})
                elif ev == "DELETE" and mid:
                    ops.append({"op": "DELETE", "id": mid})
            return ops
        except Exception:  # noqa: BLE001
            return []
    ops = []
    for ln in raw.splitlines():
        ln = ln.strip()
        if not ln or ln.upper() == "NONE":
            continue
        parts = [p.strip() for p in ln.split("|")]
        head = parts[0].upper()
        if head == "ADD" and len(parts) >= 2 and parts[1]:
            ops.append({"op": "ADD", "text": "|".join(parts[1:])})
        elif head == "UPDATE" and len(parts) >= 3 and parts[1] and parts[2]:
            ops.append({"op": "UPDATE", "id": parts[1], "text": "|".join(parts[2:])})
        elif head == "DELETE" and len(parts) >= 2 and parts[1]:
            ops.append({"op": "DELETE", "id": parts[1]})
    return ops


def default_llm_fn(settings: dict):
    """全局聊天模型（与 mem0 主路同源）；同步出口按 T-5 登记在飞量，
    认证走 sap_mem 的 x-api-key↔Bearer 协商客户端（T-5/parity 标记同源）。"""
    from py import llm_gate, sap_mem

    def fn(prompt: str) -> str:
        llm_gate.enter()
        try:
            resp = sap_mem.call_with_auth_fallback(
                settings.get("base_url"), settings.get("api_key"),
                lambda c: c.chat.completions.create(
                    model=settings.get("model"), temperature=0.1, max_tokens=1200,
                    messages=[{"role": "user", "content": prompt}]),
                timeout=120)
            return str(resp.choices[0].message.content or "")
        finally:
            llm_gate.leave()

    return fn


def run_round(sm, user_text: str, reply_text: str, llm_fn=None,
              max_facts: int = 3, per_fact: int = 5, max_existing: int = 15,
              settings: dict | None = None) -> dict:
    """一轮完整提取→决策→落库。返回 {"facts","applied","skipped","error"?}。

    S441：settings 仅用于 memorySettings.debug 观测（[MemDbg] extract_* ），
    关闭时零开销；不传不影响行为。"""
    log = logging.getLogger("app")
    if llm_fn is None:
        raise ValueError("run_round 需要 llm_fn（默认请用 default_llm_fn(settings)）")
    memdbg(settings, "extract_start", user=preview(user_text), reply=preview(reply_text))
    prompt = FACT_PROMPT.replace("{user}", str(user_text or "")[:2000]).replace(
        "{reply}", str(reply_text or "")[:4000])
    try:
        facts = parse_facts(llm_fn(prompt))[:max_facts]
    except Exception as e:
        memdbg(settings, "extract_error", stage="facts", err=str(e)[:200])
        raise
    memdbg(settings, "extract_facts", n=len(facts),
           detail="; ".join(preview(f, 40) for f in facts) or "NONE")
    if not facts:
        return {"facts": 0, "applied": 0, "skipped": []}
    seen, lines = set(), []
    for f in facts:
        for it in (sm.search(f, limit=per_fact).get("results") or []):
            mid = str(it.get("id") or "")
            if mid and mid not in seen:
                seen.add(mid)
                lines.append(f"{mid}|{str(it.get('memory') or '')[:120]}")
            if len(lines) >= max_existing:
                break
        if len(lines) >= max_existing:
            break
    memdbg(settings, "extract_candidates", existing=len(lines))
    decide = (DECIDE_PROMPT.replace("{existing}", "\n".join(lines) or "（空库）")
              .replace("{facts}", "\n".join(facts)))
    try:
        ops = parse_ops(llm_fn(decide))
    except Exception as e:
        memdbg(settings, "extract_error", stage="decide", err=str(e)[:200])
        raise
    memdbg(settings, "extract_ops", n=len(ops), detail="; ".join(
        f"{o['op']}|{preview(o.get('text', o.get('id', '')), 30)}" for o in ops) or "NONE")
    res = sm.apply_ops(ops, source="extract")
    memdbg(settings, "extract_done", facts=len(facts), ops=len(ops),
           applied=res["applied"], skipped=len(res["skipped"]))
    log.info(f"[SapExtract] facts={len(facts)} ops={len(ops)} "
             f"applied={res['applied']} skipped={len(res['skipped'])}")
    return {"facts": len(facts), "applied": res["applied"], "skipped": res["skipped"]}
