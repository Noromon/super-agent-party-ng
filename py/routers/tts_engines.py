# -*- coding: utf-8 -*-
"""S356b: TTS 引擎分支域拆分——原 media.text_to_speech 527 行（全仓第一巨体）。

按引擎一分支一函数（主体自原函数逐字迁入），media 端点变薄壳：解析请求 →
resolve_tts_settings（音色配置继承）→ dispatch。新增引擎=写 build_xxx(ctx)
并挂 dispatch；ctx 为 {"text","target_format","index","mobile_optimized",
"settings"}。分支行为与原实现一致（含移动端降速、opus 转换、错误码语义）。
"""
import asyncio
import base64
import json
import logging
import os
import platform
import subprocess
import uuid
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from openai import AsyncOpenAI

from py import app_state
from py.defaults import GSV_TTS_URL
from py.get_setting import TOOL_TEMP_DIR, UPLOAD_FILES_DIR, convert_to_opus_simple
from py.load_files import sanitize_url


def resolve_tts_settings(data):
    """音色配置继承（原 /tts 头部逻辑）：voice 级缺省字段回落到全局设置，
    selectedProvider 无显式 api_key 时从 modelProviders 补齐。"""
    new_voice = data.get('voice', 'default')
    tts_settings = data.get('ttsSettings', {})
    if new_voice in tts_settings.get('newtts', {}) and new_voice != 'default':
        voice_settings = tts_settings['newtts'][new_voice]
        parent_settings = tts_settings

        inherited_fields = ['api_key', 'base_url', 'model', 'selectedProvider', 'vendor']
        for field in inherited_fields:
            child_value = voice_settings.get(field, '')
            parent_value = parent_settings.get(field, '')
            if not child_value and parent_value:
                voice_settings[field] = parent_value

        selected_provider_id = voice_settings.get('selectedProvider')
        if selected_provider_id and not voice_settings.get('api_key'):
            model_providers = parent_settings.get('modelProviders', [])
            for provider in model_providers:
                if provider.get('id') == selected_provider_id:
                    voice_settings['api_key'] = provider.get('apiKey', '')
                    voice_settings['base_url'] = provider.get('url', '')
                    voice_settings['model'] = provider.get('modelId', '')
                    voice_settings['vendor'] = provider.get('vendor', '')
                    break
        tts_settings = voice_settings
    return tts_settings


def _chunk_stream(data, chunk_size=4096):
    for i in range(0, len(data), chunk_size):
        yield data[i:i + chunk_size]


def build_edgetts(ctx):
    import edge_tts
    text, target_format, index = ctx["text"], ctx["target_format"], ctx["index"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    edgettsLanguage = tts_settings.get('edgettsLanguage', 'zh-CN')
    edgettsVoice = tts_settings.get('edgettsVoice', 'XiaoyiNeural')
    rate = tts_settings.get('edgettsRate', 1.0)
    full_voice_name = f"{edgettsLanguage}-{edgettsVoice}"

    if mobile_optimized:
        rate = min(rate * 0.95, 1.1)

    rate_text = "+0%"
    if rate >= 1.0:
        rate_text = f"+{int((rate - 1.0) * 100)}%"
    elif rate < 1.0:
        rate_text = f"-{int((1.0 - rate) * 100)}%"

    async def generate_audio():
        communicate = edge_tts.Communicate(text, full_voice_name, rate=rate_text)
        if target_format == "opus":
            audio_chunks = []
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_chunks.append(chunk["data"])

            full_audio = b''.join(audio_chunks)
            convert_result = await asyncio.to_thread(convert_to_opus_simple, full_audio)
            opus_audio = convert_result[0] if isinstance(convert_result, tuple) else convert_result
            for _c in _chunk_stream(opus_audio):
                yield _c
        else:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    yield chunk["data"]

    media_type = "audio/ogg" if target_format == "opus" else "audio/mpeg"
    filename = f"tts_{index}.opus" if target_format == "opus" else f"tts_{index}.mp3"

    return StreamingResponse(
        generate_audio(),
        media_type=media_type,
        headers={"Content-Disposition": f"inline; filename={filename}", "X-Audio-Index": str(index), "X-Audio-Format": target_format}
    )


def build_custom(ctx):
    text, target_format, index = ctx["text"], ctx["target_format"], ctx["index"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    key_text = tts_settings.get('customTTSKeyText', 'text')
    key_speaker = tts_settings.get('customTTSKeySpeaker', 'speaker')
    key_speed = tts_settings.get('customTTSKeySpeed', 'speed')
    speaker_value = tts_settings.get('customTTSspeaker', '')
    speed_value = tts_settings.get('customTTSspeed', 1.0)

    if mobile_optimized:
        speed_value = min(speed_value * 0.95, 1.2)

    params = {key_text: text, key_speaker: speaker_value, key_speed: speed_value}
    servers = [s for s in tts_settings.get('customTTSserver', GSV_TTS_URL).split('\n') if s.strip()]
    custom_tt_server = servers[index % len(servers)]
    custom_streaming = tts_settings.get('customStream', False)

    async def generate_audio():
        safe_url = sanitize_url(input_url=custom_tt_server, default_base=GSV_TTS_URL, endpoint="")
        try:
            # 使用全局客户端，无需 async with httpx.AsyncClient()
            async with app_state.global_http_client.stream("GET", safe_url, params=params) as response:
                response.raise_for_status()
                if custom_streaming:
                    async for chunk in response.aiter_bytes():
                        yield chunk
                else:
                    audio_data = await response.aread()
                    if target_format == "opus":
                        convert_result = await asyncio.to_thread(convert_to_opus_simple, audio_data)
                        audio_data = convert_result[0] if isinstance(convert_result, tuple) else convert_result
                    for _c in _chunk_stream(audio_data):
                        yield _c
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Custom TTS 连接失败: {str(e)}")

    media_type = "audio/ogg" if target_format == "opus" else "audio/wav"
    filename = f"tts_{index}.opus" if target_format == "opus" else f"tts_{index}.wav"
    return StreamingResponse(generate_audio(), media_type=media_type, headers={"Content-Disposition": f"inline; filename={filename}", "X-Audio-Index": str(index)})


def build_gsv(ctx):
    text, index = ctx["text"], ctx["index"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    audio_path = os.path.join(UPLOAD_FILES_DIR, tts_settings.get('gsvRefAudioPath', ''))
    if not os.path.exists(audio_path):
        audio_path = tts_settings.get('gsvRefAudioPath', '')

    gsv_params = {
        "text": text, "text_lang": tts_settings.get('gsvTextLang', 'zh'),
        "ref_audio_path": audio_path, "prompt_lang": tts_settings.get('gsvPromptLang', 'zh'),
        "prompt_text": tts_settings.get('gsvPromptText', ''), "speed_factor": tts_settings.get('gsvRate', 1.0),
        "sample_steps": tts_settings.get('gsvSample_steps', 4), "streaming_mode": True,
        "media_type": "ogg", "batch_size": 1, "seed": 42,
    }
    if mobile_optimized:
        gsv_params["speed_factor"] = min(gsv_params["speed_factor"] * 0.95, 1.1)

    servers = [s for s in tts_settings.get('gsvServer', GSV_TTS_URL).split('\n') if s.strip()]
    gsvServer = servers[index % len(servers)]

    async def generate_audio():
        safe_url = sanitize_url(input_url=gsvServer, default_base=GSV_TTS_URL, endpoint="/tts")
        try:
            async with app_state.global_http_client.stream("POST", safe_url, json=gsv_params) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    yield chunk
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"GSV服务错误: {str(e)}")

    return StreamingResponse(generate_audio(), media_type="audio/ogg", headers={"Content-Disposition": f"inline; filename=tts_{index}.opus"})


def build_volcengine(ctx):
    text, target_format = ctx["text"], ctx["target_format"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    volc_app_id = tts_settings.get('volcAppId', '')
    volc_access_key = tts_settings.get('volcAccessKey', '')
    volc_resource_id = tts_settings.get('volcResourceId', 'volc_tts_release')
    volc_voice = tts_settings.get('volcVoice', 'zh_female_cancan_mars_bigtts')
    volc_rate = float(tts_settings.get('volcRate', 1.0))
    if mobile_optimized:
        volc_rate = min(volc_rate * 0.95, 1.2)

    url = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"
    headers = {"X-Api-App-Id": volc_app_id, "X-Api-Access-Key": volc_access_key, "X-Api-Resource-Id": volc_resource_id, "Content-Type": "application/json"}
    payload = {
        "user": {"uid": "123456"},
        "req_params": {
            "text": text, "speaker": volc_voice, "speed_ratio": volc_rate,
            "audio_params": {"format": "mp3", "sample_rate": 24000},
            "additions": "{\"disable_markdown_filter\":true}"
        }
    }

    async def generate_audio():
        try:
            async with app_state.global_http_client.stream("POST", url, headers=headers, json=payload) as response:
                response.raise_for_status()
                collected_audio = bytearray()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("code", 0) != 0 and data.get("code", 0) != 20000000:
                        continue
                    if "data" in data and data["data"]:
                        chunk_audio = base64.b64decode(data["data"])
                        if target_format == "opus":
                            collected_audio.extend(chunk_audio)
                        else:
                            yield chunk_audio

                if target_format == "opus" and collected_audio:
                    res = await asyncio.to_thread(convert_to_opus_simple, bytes(collected_audio))
                    final = res[0] if isinstance(res, tuple) else res
                    for _c in _chunk_stream(final):
                        yield _c
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"火山引擎错误: {str(e)}")

    media_type = "audio/ogg" if target_format == "opus" else "audio/mpeg"
    return StreamingResponse(generate_audio(), media_type=media_type)


def build_openai(ctx):
    text, target_format = ctx["text"], ctx["target_format"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    api_key = tts_settings.get('api_key', '')
    base_url = tts_settings.get('base_url', 'https://api.openai.com/v1')
    if not api_key:
        raise HTTPException(status_code=400, detail="API密钥未配置")

    # 获取或创建缓存的客户端
    cache_key = (api_key, base_url)
    if cache_key not in app_state.openai_tts_clients_cache:
        app_state.openai_tts_clients_cache[cache_key] = AsyncOpenAI(api_key=api_key, base_url=base_url)
    client = app_state.openai_tts_clients_cache[cache_key]

    speed = float(tts_settings.get('openaiSpeed', 1.0))
    if mobile_optimized:
        speed = min(speed * 0.95, 1.2)

    async def generate_audio():
        response_format = target_format if target_format in ['mp3', 'opus', 'aac', 'flac', 'wav', 'pcm'] else 'mp3'
        params = {'model': tts_settings.get('model', 'tts-1'), 'input': text, 'speed': max(0.25, min(4.0, speed)), 'response_format': response_format}

        ref_audio = tts_settings.get('gsvRefAudioPath', '')
        if ref_audio:
            audio_file_path = os.path.join(UPLOAD_FILES_DIR, ref_audio)
            audio_base64 = base64.b64encode(open(audio_file_path, "rb").read()).decode('utf-8')
            params['extra_body'] = {"references": [{"text": tts_settings.get('gsvPromptText', ''), "audio": f"data:audio/{Path(audio_file_path).suffix[1:]};base64,{audio_base64}"}]}
        else:
            params['voice'] = tts_settings.get('openaiVoice', 'alloy')

        if tts_settings.get('openaiStream', False):
            async with client.audio.speech.with_streaming_response.create(**params) as response:
                async for chunk in response.iter_bytes(chunk_size=4096):
                    yield chunk
        else:
            response = await client.audio.speech.create(**params)
            content = await response.aread()
            for _c in _chunk_stream(content):
                yield _c

    media_map = {"opus": "audio/ogg", "wav": "audio/wav", "aac": "audio/aac", "flac": "audio/flac"}
    return StreamingResponse(generate_audio(), media_type=media_map.get(target_format, "audio/mpeg"))


def build_systemtts(ctx):
    text, target_format, index = ctx["text"], ctx["target_format"], ctx["index"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    system_voice_name = tts_settings.get('systemVoiceName', None)
    system_rate = int(tts_settings.get('systemRate', 200))
    if mobile_optimized:
        system_rate = int(system_rate * 0.95)

    def sync_generate_wav(input_text, voice_name, rate, req_index):
        temp_filename = os.path.join(TOOL_TEMP_DIR, f"temp_tts_{req_index}_{uuid.uuid4().hex[:8]}.wav")
        wav_data = b""
        try:
            if platform.system() == 'Darwin':
                cmd = ['say', '-o', temp_filename, '--data-format=LEI16@22050', input_text]
                if voice_name:
                    cmd.extend(['-v', voice_name])
                if rate:
                    cmd.extend(['-r', str(rate)])
                subprocess.run(cmd, check=True)
            else:
                import pyttsx3
                engine = pyttsx3.init()
                engine.setProperty('rate', rate)
                if voice_name:
                    for v in engine.getProperty('voices'):
                        if voice_name.lower() in v.name.lower() or voice_name == v.id:
                            engine.setProperty('voice', v.id)
                            break
                engine.save_to_file(input_text, temp_filename)
                engine.runAndWait()
            if os.path.exists(temp_filename):
                wav_data = open(temp_filename, 'rb').read()
        finally:
            if os.path.exists(temp_filename):
                os.remove(temp_filename)
        return wav_data

    async def generate_audio():
        wav_content = await asyncio.to_thread(sync_generate_wav, text, system_voice_name, system_rate, index)
        final = wav_content
        if target_format == "opus":
            res = await asyncio.to_thread(convert_to_opus_simple, wav_content)
            final = res[0] if isinstance(res, tuple) else res
        for _c in _chunk_stream(final):
            yield _c

    media_type = "audio/ogg" if target_format == "opus" else "audio/wav"
    return StreamingResponse(generate_audio(), media_type=media_type)


def _tetos_speaker(tts_engine, cache_key, selected_voice, tts_settings):
    """tetos 家族 Speaker 构造（实例缓存 miss 时；含 google 凭据临时文件）。"""
    if tts_engine == 'azure':
        from tetos.azure import AzureSpeaker
        return AzureSpeaker(speech_key=cache_key[1], speech_region=cache_key[2], voice=selected_voice)
    if tts_engine == 'baidu':
        from tetos.baidu import BaiduSpeaker
        return BaiduSpeaker(api_key=cache_key[1], secret_key=cache_key[2], voice=selected_voice)
    if tts_engine == 'minimax':
        from tetos.minimax import MinimaxSpeaker
        return MinimaxSpeaker(api_key=cache_key[1], group_id=cache_key[2], voice=selected_voice)
    if tts_engine == 'xunfei':
        from tetos.xunfei import XunfeiSpeaker
        return XunfeiSpeaker(app_id=cache_key[1], api_key=cache_key[2], api_secret=cache_key[3], voice=selected_voice)
    if tts_engine == 'fish':
        from tetos.fish import FishSpeaker
        return FishSpeaker(api_key=cache_key[1], voice=selected_voice)
    if tts_engine == 'google':
        import tempfile
        from tetos.google import GoogleSpeaker
        sa_json = tts_settings.get('googleServiceAccount', '')
        if sa_json:
            with tempfile.NamedTemporaryFile(mode='w+', suffix='.json', delete=False) as tmp:
                tmp.write(sa_json)
                os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = tmp.name
        return GoogleSpeaker(voice=selected_voice)
    return None


def _tetos_cache_key(tts_engine, tts_settings, selected_voice):
    """根据引擎生成缓存Key。"""
    if tts_engine == 'azure':
        return (tts_engine, tts_settings.get('azureSpeechKey'), tts_settings.get('azureRegion'), selected_voice)
    if tts_engine == 'baidu':
        return (tts_engine, tts_settings.get('baiduApiKey'), tts_settings.get('baiduSecretKey'), selected_voice)
    if tts_engine == 'minimax':
        return (tts_engine, tts_settings.get('minimaxApiKey'), tts_settings.get('minimaxGroupId'), selected_voice)
    if tts_engine == 'xunfei':
        return (tts_engine, tts_settings.get('xunfeiAppId'), tts_settings.get('xunfeiApiKey'), tts_settings.get('xunfeiApiSecret'), selected_voice)
    if tts_engine == 'fish':
        return (tts_engine, tts_settings.get('fishApiKey'), selected_voice)
    if tts_engine == 'google':
        return (tts_engine, hash(tts_settings.get('googleServiceAccount', '')), selected_voice)
    return None


async def build_tetos(ctx, tts_engine):
    """Tetos SDK（Azure/百度/MiniMax/讯飞/Fish/Google——同步 speaker 落盘后流式回传）。"""
    target_format, index = ctx["target_format"], ctx["index"]
    text, tts_settings = ctx["text"], ctx["settings"]

    selected_voice = tts_settings.get(f'{tts_engine}Voice', '') or None
    cache_key = _tetos_cache_key(tts_engine, tts_settings, selected_voice)

    temp_filename = os.path.join(TOOL_TEMP_DIR, f"temp_tetos_{index}_{uuid.uuid4().hex[:8]}.mp3")

    def run_tetos_sync():
        if cache_key in app_state.tetos_speakers_cache:
            speaker = app_state.tetos_speakers_cache[cache_key]
        else:
            speaker = _tetos_speaker(tts_engine, cache_key, selected_voice, tts_settings)
            app_state.tetos_speakers_cache[cache_key] = speaker
        speaker.say(text, temp_filename)

    await asyncio.to_thread(run_tetos_sync)

    async def generate_from_file():
        try:
            if os.path.exists(temp_filename):
                data = open(temp_filename, "rb").read()
                if target_format == "opus":
                    res = await asyncio.to_thread(convert_to_opus_simple, data)
                    data = res[0] if isinstance(res, tuple) else res
                for _c in _chunk_stream(data):
                    yield _c
        finally:
            if os.path.exists(temp_filename):
                os.remove(temp_filename)

    media_type = "audio/ogg" if target_format == "opus" else "audio/mpeg"
    return StreamingResponse(generate_from_file(), media_type=media_type)


async def build_elevenlabs(ctx):
    from elevenlabs.client import ElevenLabs as ElevenLabsClient
    text, target_format, index = ctx["text"], ctx["target_format"], ctx["index"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    api_key = tts_settings.get('elevenLabsApiKey', '')
    voice_id = tts_settings.get('elevenLabsVoice', '')
    model_id = tts_settings.get('elevenLabsModel', 'eleven_multilingual_v2')
    rate = float(tts_settings.get('elevenLabsRate', 1.0))

    if not api_key:
        raise HTTPException(status_code=400, detail="ElevenLabs API Key 未配置")
    if not voice_id:
        raise HTTPException(status_code=400, detail="ElevenLabs Voice ID 未配置")

    if mobile_optimized:
        rate = min(rate * 0.95, 1.2)

    client = ElevenLabsClient(api_key=api_key)

    # 1. 【修复关键点】提前建立连接和请求！如果 Voice ID 错误，这里会立即抛出异常
    # 此时因为还没有进入 StreamingResponse，抛出 HTTPException 状态码修改是完全合法的
    try:
        audio_stream = await asyncio.to_thread(
            client.text_to_speech.convert,
            text=text,
            voice_id=voice_id,
            model_id=model_id or 'eleven_multilingual_v2',
            output_format='mp3_44100_128'
        )
    except Exception as e:
        error_msg = str(e)
        if "API key" in error_msg.lower() or "authentication" in error_msg.lower():
            raise HTTPException(status_code=401, detail="ElevenLabs API Key 无效")
        elif "voice" in error_msg.lower() or "not found" in error_msg.lower():
            raise HTTPException(status_code=400, detail=f"Voice ID 无效: {voice_id}")
        elif "model" in error_msg.lower():
            raise HTTPException(status_code=400, detail=f"Model ID 无效: {model_id}")
        elif "credit" in error_msg.lower() or "quota" in error_msg.lower() or "characters" in error_msg.lower():
            raise HTTPException(status_code=429, detail="ElevenLabs 额度不足")
        else:
            raise HTTPException(status_code=502, detail=f"ElevenLabs 服务错误: {error_msg}")

    async def generate_audio():
        # 2. 【性能修复】利用线程池安全地拉取同步生成器的数据，避免阻塞并发循环
        def get_next_chunk():
            try:
                return next(audio_stream)
            except StopIteration:
                return None

        while True:
            try:
                chunk = await asyncio.to_thread(get_next_chunk)
                if chunk is None:
                    break
                if chunk:
                    yield chunk
            except Exception as e:
                # 注意：在这里如果流传输中断了，不能再 raise HTTPException 了，只需中断流即可
                logging.getLogger("app").info(f"ElevenLabs 传输中断: {str(e)}")
                break

    # 移动端：转换为 opus（需要先收集所有 chunk）
    if target_format == "opus":
        async def generate_opus():
            collected = bytearray()
            async for chunk in generate_audio():
                collected.extend(chunk)
            if collected:
                res = await asyncio.to_thread(convert_to_opus_simple, bytes(collected))
                final = res[0] if isinstance(res, tuple) else res
                for _c in _chunk_stream(final):
                    yield _c
        return StreamingResponse(
            generate_opus(),
            media_type="audio/ogg",
            headers={
                "Content-Disposition": f"inline; filename=tts_{index}.opus",
                "X-Audio-Index": str(index),
                "X-Audio-Format": "opus"
            }
        )
    else:
        # MP3 直接流式返回 generator
        return StreamingResponse(
            generate_audio(),
            media_type="audio/mpeg",
            headers={
                "Content-Disposition": f"inline; filename=tts_{index}.mp3",
                "X-Audio-Index": str(index),
                "X-Audio-Format": "mp3"
            }
        )


def build_moss(ctx):
    from py.moss_tts import moss_generate_audio
    text, target_format, index = ctx["text"], ctx["target_format"], ctx["index"]
    mobile_optimized = ctx["mobile_optimized"]
    tts_settings = ctx["settings"]

    # 读取 MOSS 参数设定
    moss_voice = tts_settings.get('mossVoice', 'Junhao')
    moss_speed = float(tts_settings.get('mossSpeed', 1.0))

    # 移动端语速安全降速
    if mobile_optimized:
        moss_speed = min(moss_speed * 0.95, 1.2)

    # 处理音色克隆：MOSS 复用已有的 gsvRefAudioPath 选择文件
    clone_audio_path = tts_settings.get('gsvRefAudioPath', '')
    abs_clone_path = ""
    if clone_audio_path:
        abs_clone_path = os.path.join(UPLOAD_FILES_DIR, clone_audio_path)
        if not os.path.exists(abs_clone_path):
            abs_clone_path = clone_audio_path  # 退避策略，万一传的是绝对路径

    async def generate_moss_audio():
        try:
            # 获取生成完的 WAV 字节流
            wav_data = await moss_generate_audio(
                text=text,
                voice=moss_voice,
                speed=moss_speed,
                prompt_audio_path=abs_clone_path
            )

            final_data = wav_data
            # 如果移动端要求 OPUS，调用已有的 converter
            if target_format == "opus":
                res = await asyncio.to_thread(convert_to_opus_simple, wav_data)
                final_data = res[0] if isinstance(res, tuple) else res

            for _c in _chunk_stream(final_data):
                yield _c

        except Exception as e:
            import traceback
            traceback.print_exc()
            logging.getLogger("app").info(f"MOSS TTS 生成错误: {e}")
            raise HTTPException(status_code=500, detail=f"MOSS TTS 错误: {str(e)}")

    # 根据返回格式决定响应头
    media_type = "audio/ogg" if target_format == "opus" else "audio/wav"
    filename = f"tts_{index}.opus" if target_format == "opus" else f"tts_{index}.wav"
    return StreamingResponse(
        generate_moss_audio(),
        media_type=media_type,
        headers={
            "Content-Disposition": f"inline; filename={filename}",
            "X-Audio-Index": str(index),
            "X-Audio-Format": target_format
        }
    )


async def dispatch(ctx):
    """引擎路由（原 if/elif 链）。未知名 → 400（原语义）。"""
    engine = ctx["engine"]
    if engine == 'edgetts':
        return build_edgetts(ctx)
    if engine == 'customTTS':
        return build_custom(ctx)
    if engine == 'GSV':
        return build_gsv(ctx)
    if engine == 'volcengine':
        return build_volcengine(ctx)
    if engine == 'openai':
        return build_openai(ctx)
    if engine == 'systemtts':
        return build_systemtts(ctx)
    if engine in ['azure', 'baidu', 'minimax', 'xunfei', 'fish', 'google']:
        return await build_tetos(ctx, engine)
    if engine == 'elevenlabs':
        return await build_elevenlabs(ctx)
    if engine == 'moss':
        return build_moss(ctx)
    raise HTTPException(status_code=400, detail="不支持的TTS引擎")
