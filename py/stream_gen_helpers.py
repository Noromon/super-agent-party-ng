# -*- coding: utf-8 -*-
"""S356b: stream_generator 装配/帧构造 helper（纯决策，无副作用）。

stream_response.py 总行顶格 658、生成器本体必须保编排余量——
参数组装/错误帧构造外置至此；调用点（stream_generator）为唯一事实源。
"""
import json
import re

from py.model_params import effective_main_params, effective_role_params
from py.token_guard import apply_eos_guard

# S393：ToolCall 日志敏感值打码——键名含 pass/pwd/secret/token/api_key/
# credential/authorization 的 JSON 字符串值一律替换为 ***（full 模式同样打码）。
_SENS_ARG_VAL_RE = re.compile(
    r'("(?:[^"\\]|\\.)*?(?:pass|pwd|secret|token|api[_-]?key|credential|authorization)'
    r'(?:[^"\\]|\\.)*?"\s*:\s*")((?:[^"\\]|\\.)*?)(")', re.I)


def build_stream_extras(request, settings, chat_vendor, reasoner_vendor, reasoner_client):
    """主/推理请求级输出参数（原 stream_generator 内联段）。

    返回 (extra, reasoner_extra, eff_main)——eff_main 供调用方后续采样判断复用。
    """
    extra = {}
    reasoner_extra = {}
    _eff_main = effective_main_params(settings)
    _eff_reasoner = effective_role_params(settings, settings.get('reasoner') or {})
    if chat_vendor == 'OpenAI':
        extra['max_completion_tokens'] = request.max_tokens or _eff_main.get('max_tokens') or 8192  # S391 兜底
    else:
        extra['max_tokens'] = request.max_tokens or _eff_main.get('max_tokens') or 8192  # S391 兜底
    if settings.get('enableOmniTTS', False) and not request.is_sub_agent:
        extra['modalities'] = ["text", "audio"]
        extra['audio'] = {"voice": settings.get('omniVoice', "Cherry"), "format": "wav"}
    if reasoner_vendor == 'OpenAI':
        reasoner_extra['max_completion_tokens'] = _eff_reasoner.get('max_tokens') or settings['reasoner']['max_tokens']
    else:
        reasoner_extra['max_tokens'] = _eff_reasoner.get('max_tokens') or settings['reasoner']['max_tokens']
    if request.reasoning_effort or _eff_main.get('reasoning_effort'):
        extra['reasoning_effort'] = request.reasoning_effort or _eff_main.get('reasoning_effort')
    if _eff_reasoner.get('reasoning_effort') is not None:
        reasoner_extra['reasoning_effort'] = _eff_reasoner.get('reasoning_effort')
    # S160 L0a：本地推理引擎软压制（eosGuard.enabled 且 base_url 为回环时生效）
    apply_eos_guard(reasoner_extra, settings, str(getattr(reasoner_client, "base_url", "") or ""))
    # S364：reasoner 六参数装配（原调用方 !=1 温度块废除；create(**reasoner_extra) 透传）
    apply_role_sampling(reasoner_extra, _eff_reasoner)
    return extra, reasoner_extra, _eff_main


def collect_enabled_kbs(settings):
    """启用且构建完成的知识库声明列表。"""
    if not settings["knowledgeBases"]:
        return []
    return [{"kb_id": kb["id"], "name": kb["name"], "introduction": kb["introduction"]}
            for kb in settings["knowledgeBases"]
            if kb["enabled"] and kb["processingStatus"] == "completed"]


# S364：OpenAI 标准采样键（具名下发）与事实扩展键（extra_body 顶层合并，
# llama.cpp/LM Studio API/vLLM/SGLang 接受；OpenAI 官方云拒绝未知键）
SAMPLING_STD = ("temperature", "top_p", "presence_penalty")
SAMPLING_EXT = ("top_k", "min_p", "repetition_penalty")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def apply_sampling_params(extra, request, eff_main, extra_body=None):
    """S364 v4：六参数装配（入口与每轮工具后两处共用）。
    数值=SAP 决定→显式下发（含 1.0）；null=引擎决定→键缺席（永不发 null）。
    请求级 temperature/top_p 数值优先；扩展键写 extra_body——开关 ON 覆盖用户
    手动同名 extra_params 条目（显式优先），OFF 时手动条目原样保留。"""
    for key in SAMPLING_STD:
        req_v = getattr(request, key, None)
        v = req_v if _num(req_v) else eff_main.get(key)
        if _num(v):
            extra[key] = v
    if extra_body is not None:
        for k in SAMPLING_EXT:
            v = eff_main.get(k)
            if _num(v):
                extra_body[k] = v


def apply_role_sampling(extra, eff_role):
    """角色层（reasoner/fast/vision）六参数装配：标准键具名；扩展键并入
    extra 自带的 "extra_body" 键（create(**extra) 透传给 SDK）。"""
    for k in SAMPLING_STD:
        v = eff_role.get(k)
        if _num(v):
            extra[k] = v
    ext = {k: eff_role[k] for k in SAMPLING_EXT if _num(eff_role.get(k))}
    if ext:
        eb = extra.setdefault("extra_body", {})
        if isinstance(eb, dict):
            eb.update(ext)


def toolcall_log_preview(arguments, full) -> str:
    """S368：后端工具调用日志的参数段——full=完整打印；否则截 200 字符防刷屏。

    stream_engine/complete_engine 的 [ToolCall] 行共用（settings.toolCallLogFull
    驱动；工具页开关热生效于下一轮）。None→""。
    S393：敏感键（password/token/secret/key 等）的值先打码再入账——
    实锤事故：fill_form 登录凭据明文进日志。
    """
    s = _SENS_ARG_VAL_RE.sub(r"\1***\3", arguments or "")
    return s if full else s[:200]


def error_frame(e) -> str:
    """结构化错误 SSE 帧（统一标题；S207 自动重试标注）。"""
    from py.llm_recovery import retry_suffix
    error_chunk = {
        "choices": [{
            "delta": {
                "tool_content": {
                    "title": "❎ Error",
                    "content": str(e) + retry_suffix(e),
                    "type": "error"
                }
            }
        }]
    }
    return f"data: {json.dumps(error_chunk)}\n\n"
