# -*- coding: utf-8 -*-
"""S356b: stream_generator 装配/帧构造 helper（纯决策，无副作用）。

stream_response.py 总行顶格 658、生成器本体必须保编排余量——
参数组装/错误帧构造外置至此；调用点（stream_generator）为唯一事实源。
"""
import json

from py.model_params import effective_main_params, effective_role_params
from py.token_guard import apply_eos_guard


def build_stream_extras(request, settings, chat_vendor, reasoner_vendor, reasoner_client):
    """主/推理请求级输出参数（原 stream_generator 内联段）。

    返回 (extra, reasoner_extra, eff_main)——eff_main 供调用方后续采样判断复用。
    """
    extra = {}
    reasoner_extra = {}
    _eff_main = effective_main_params(settings)
    _eff_reasoner = effective_role_params(settings, settings.get('reasoner') or {})
    if chat_vendor == 'OpenAI':
        extra['max_completion_tokens'] = request.max_tokens or _eff_main.get('max_tokens')
    else:
        extra['max_tokens'] = request.max_tokens or _eff_main.get('max_tokens')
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
    return extra, reasoner_extra, _eff_main


def collect_enabled_kbs(settings):
    """启用且构建完成的知识库声明列表。"""
    if not settings["knowledgeBases"]:
        return []
    return [{"kb_id": kb["id"], "name": kb["name"], "introduction": kb["introduction"]}
            for kb in settings["knowledgeBases"]
            if kb["enabled"] and kb["processingStatus"] == "completed"]


def apply_sampling_params(extra, request, eff_main):
    """top_p/temperature 注入口（入口与每轮工具后两处共用）。"""
    if request.top_p != 1 or eff_main.get('top_p') != 1:
        extra['top_p'] = request.top_p or eff_main.get('top_p')
    if eff_main.get('temperature') != 1:
        extra['temperature'] = eff_main.get('temperature')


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
