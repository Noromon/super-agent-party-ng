# -*- coding: utf-8 -*-
"""Media endpoints (TTS / ASR / audio assets) moved verbatim out of
server.py in the R1 router migration (audit 09 item 6).  S66/RA-14: the
original `_srv` server-module binding was dead here (no handler reads it)
and was removed;  shared library/stdlib names are imported here exactly as
server imported them.  server imports this module, never the other way
around.  Legacy complexity exemptions: see pyproject per-file-ignores
(retirement tracked as R3 tail item, see S66/BL-09).
"""

import logging

from py import app_state
from py.voice import funasr_recognize_offline, tts_manager
from py.file_utils import ALLOWED_AUDIO_EXTENSIONS
import asyncio
import json
import os
import re
import requests
import tempfile
import uuid
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from io import BytesIO
from openai import AsyncOpenAI
from py.get_setting import UPLOAD_FILES_DIR, load_settings
from py.routers import tts_engines
from py.vts_manager import vts_instance
from fastapi import APIRouter


logger = logging.getLogger("app")

router = APIRouter()

@router.post("/asr")
async def asr_transcription(
    audio: UploadFile = File(...),
    format: str = Form(default="auto")
):
    """
    HTTP版本的ASR接口
    支持多种音频格式，根据配置自动选择ASR引擎
    """
    # 声明使用全局缓存

    try:
        # 1. 读取上传的音频文件
        audio_bytes = await audio.read()
        logging.getLogger("app").info(f"Received audio file: {audio.filename}, size: {len(audio_bytes)} bytes")
        
        # 2. 自动检测格式
        if format == "auto":
            if audio.filename:
                file_ext = audio.filename.split('.')[-1].lower()
                format = file_ext if file_ext in ['wav', 'mp3', 'flac', 'ogg', 'm4a'] else 'wav'
            else:
                format = 'wav'
        
        # 3. 加载设置 (为了性能，可以直接使用全局变量 settings，或者重新加载)
        current_settings = await load_settings()
        asr_settings = current_settings.get('asrSettings', {})
        asr_engine = asr_settings.get('engine', 'openai')
        
        result = ""
        
        # ==========================================
        # ASR 引擎分支：OpenAI (Whisper)
        # ==========================================
        if asr_engine == "openai":
            api_key = asr_settings.get('api_key', '')
            base_url = asr_settings.get('base_url', '') or "https://api.openai.com/v1"
            
            if not api_key:
                raise HTTPException(status_code=400, detail="OpenAI ASR API密钥未配置")

            # --- 核心改进：使用缓存的客户端 ---
            cache_key = (api_key, base_url)
            if cache_key not in app_state.openai_asr_clients_cache:
                logging.getLogger("app").info(f"Initializing new OpenAI ASR Client for: {base_url}")
                app_state.openai_asr_clients_cache[cache_key] = AsyncOpenAI(
                    api_key=api_key,
                    base_url=base_url
                )
            client = app_state.openai_asr_clients_cache[cache_key]
            # --------------------------------

            logging.getLogger("app").info(f"Using OpenAI ASR engine ({asr_settings.get('model', 'whisper-1')})")
            
            # 包装音频数据
            audio_file = BytesIO(audio_bytes)
            # OpenAI SDK 要求文件必须有特定的名字后缀来判断类型
            audio_file.name = f"audio.{format}"
            
            response = await client.audio.transcriptions.create(
                file=audio_file,
                model=asr_settings.get('model', 'whisper-1'),
            )
            result = response.text
            
        # ==========================================
        # ASR 引擎分支：FunASR
        # ==========================================
        elif asr_engine == "funasr":
            logging.getLogger("app").info("Using FunASR engine (offline mode)")
            # 假设 funasr_recognize_offline 内部已处理好性能问题
            result = await funasr_recognize_offline(audio_bytes, asr_settings)
            
        # ==========================================
        # ASR 引擎分支：Sherpa (本地)
        # ==========================================
        elif asr_engine == "sherpa":
            from py.sherpa_asr import sherpa_recognize
            logging.getLogger("app").info("Using Sherpa ASR engine")
            # Sherpa 通常是本地模型推理，损耗在于 CPU/GPU，不在连接建立
            result = await sherpa_recognize(audio_bytes)
        

        else:
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": f"不支持的ASR引擎: {asr_engine}",
                    "text": ""
                }
            )
        
        # 4. 返回识别结果
        return JSONResponse(
            content={
                "success": True,
                "text": result.strip() if result else "",
                "engine": asr_engine,
                "format": format
            }
        )
        
    except Exception as e:
        logging.getLogger("app").info(f"ASR HTTP interface error: {e}")
        import traceback
        traceback.print_exc()
        
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": str(e),
                "text": ""
            }
        )


@router.get("/tts/status")
async def get_tts_status():
    return {
        "vrm_connections": len(tts_manager.vrm_connections),
        "vts_active": vts_instance.is_running, # 新增
        "overlay_connections": len(tts_manager.overlay_connections),
        "main_connections": len(tts_manager.main_connections)
    }


@router.post("/tts")
async def text_to_speech(request: Request):
    # S356b: ??????? py/routers/tts_engines.py?? 527 ?????????
    # ????????????????????????? 500 JSON??
    try:
        data = await request.json()
        text = data.get('text', '')
        if not text:
            return JSONResponse(status_code=400, content={"error": "Text is empty"})

        # 移动端专用：强制使用opus格式
        mobile_optimized = data.get('mobile_optimized', False)
        target_format = "opus" if mobile_optimized else data.get('format', 'mp3')
        tts_settings = tts_engines.resolve_tts_settings(data)
        index = data.get('index', 0)
        tts_engine = tts_settings.get('engine', 'edgetts')

        logging.getLogger("app").info(f"TTS请求 - 引擎: {tts_engine}, 格式: {target_format}, 移动端优化: {mobile_optimized}")

        return await tts_engines.dispatch({
            "engine": tts_engine, "text": text, "target_format": target_format,
            "index": index, "mobile_optimized": mobile_optimized, "settings": tts_settings,
        })
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"error": f"服务器内部错误: {str(e)}"})


@router.post("/tts/tetos/list_voices")
async def list_tetos_voices(request: Request):
    """
    通过 tetos 获取音色列表
    流程: 接收配置 -> 实例化 Speaker -> 调用 .list_voices()
    """
    try:
        data = await request.json()
        provider = data.get('provider', '').lower()
        config = data.get('config', {})  # 用户填写的鉴权信息

        if not provider:
            return JSONResponse(status_code=400, content={"error": "缺少 'provider' 参数"})

        # 定义同步执行函数（在线程池运行，避免阻塞）
        def _sync_fetch_voices():
            voices = []

            # ---------------------------
            # Azure TTS
            # ---------------------------
            if provider == 'azure':
                from tetos.azure import AzureSpeaker
                # 实例化
                speaker = AzureSpeaker(
                    speech_key=config.get('speech_key') or config.get('api_key'),
                    speech_region=config.get('speech_region') or config.get('region')
                )
                # 获取列表
                voices = speaker.list_voices()

            # ---------------------------
            # Baidu TTS
            # ---------------------------
            elif provider == 'baidu':
                from tetos.baidu import BaiduSpeaker
                speaker = BaiduSpeaker(
                    api_key=config.get('api_key'),
                    secret_key=config.get('secret_key')
                )
                voices = speaker.list_voices()

            # ---------------------------
            # Minimax TTS
            # ---------------------------
            elif provider == 'minimax':
                from tetos.minimax import MinimaxSpeaker
                speaker = MinimaxSpeaker(
                    api_key=config.get('api_key'),
                    group_id=config.get('group_id')
                )
                voices = speaker.list_voices()

            # ---------------------------
            # 讯飞 (Xunfei)
            # ---------------------------
            elif provider == 'xunfei':
                from tetos.xunfei import XunfeiSpeaker
                speaker = XunfeiSpeaker(
                    app_id=config.get('app_id'),
                    api_key=config.get('api_key'),
                    api_secret=config.get('api_secret')
                )
                voices = speaker.list_voices()

            elif provider == 'fish':
                api_key = config.get('api_key')
                if not api_key:
                    raise ValueError("Fish Audio 需要配置 API Key")

                # 请求 Fish Audio 官方 API
                # page_size 设置为 30 以获取更多热门音色
                url = "https://api.fish.audio/model?page_size=30&page_number=1&sort_by=score"
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "Mozilla/5.0" 
                }
                
                response = requests.get(url, headers=headers, timeout=60)
                response.raise_for_status() # 检查 HTTP 错误
                res_json = response.json()
                
                # 解析返回的数据结构
                items = res_json.get("items", [])
                
                for item in items:
                    # 将 Fish Audio 的数据结构转换为前端通用的结构
                    # 前端 getVoiceValue 优先找 id
                    # 前端 getVoiceLabel 优先找 DisplayName 或 name
                    # 前端 getVoiceDesc 优先找 Locale
                    voices.append({
                        "id": item.get("_id"),            # 关键：这是实际的 voice ID
                        "name": item.get("title"),        # 显示名称
                        "DisplayName": item.get("title"), # 兼容字段
                        "Locale": item.get("languages", ["Unknown"])[0] if item.get("languages") else "" # 语言标签
                    })


            # ---------------------------
            # Google TTS
            # ---------------------------
            elif provider == 'google':
                from tetos.google import GoogleSpeaker
                # Google 特殊处理：tetos 依赖 GOOGLE_APPLICATION_CREDENTIALS 环境变量
                # 如果 config 传了 service_account 的 json 对象，我们需要临时写入文件
                
                service_account_data = config.get('service_account')
                temp_path = None
                
                try:
                    if service_account_data:
                        # 创建临时文件
                        with tempfile.NamedTemporaryFile(mode='w+', suffix='.json', delete=False) as tmp:
                            if isinstance(service_account_data, dict):
                                json.dump(service_account_data, tmp)
                            else:
                                tmp.write(str(service_account_data))
                            temp_path = tmp.name
                        
                        # 设置环境变量
                        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = temp_path
                    
                    # GoogleSpeaker 初始化通常不需要参数，它自己去读环境变量
                    speaker = GoogleSpeaker()
                    voices = speaker.list_voices()
                    
                finally:
                    # 清理工作
                    if temp_path:
                        if os.path.exists(temp_path):
                            os.remove(temp_path)
                        # 如果是我们设置的环境变量，用完删除，以免影响其他请求
                        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") == temp_path:
                            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]

            else:
                pass

            return voices

        # 使用 asyncio.to_thread 放入线程池执行，防止阻塞 FastAPI 主循环
        voice_list = await asyncio.to_thread(_sync_fetch_voices)

        return JSONResponse(content={
            "status": "success",
            "provider": provider,
            "data": voice_list
        })

    except Exception as e:
        logging.getLogger("app").info(f"获取 {provider} 音色列表失败: {e}")
        # 捕获鉴权失败、网络错误等
        return JSONResponse(status_code=500, content={
            "status": "error", 
            "message": str(e),
            "detail": f"获取 {provider} 音色列表失败，请检查密钥配置是否正确。"
        })


@router.get("/system/voices")
async def get_system_voices():
    """
    获取系统可用的 pyttsx3 音色列表。
    优化版：
    1. 优先展示 Siri/Premium 高质量音色
    2. 自动从 ID 中补全缺失的语言标识
    3. 为高质量音色添加 [Siri] 前缀
    """
    import pyttsx3
    import sys
    import re

    def fetch_voices_sync():
        try:
            # 1. 仍然保留怪诞音色黑名单 (这些声音确实没法用)
            mac_novelty_voices = {
                'Albert', 'Bad News', 'Bahh', 'Bells', 'Boing', 'Bubbles', 'Cellos',
                'Deranged', 'Good News', 'Hysterical', 'Pipe Organ', 'Trinoids', 
                'Whisper', 'Zarvox', 'Organ'
            }

            engine = pyttsx3.init()
            voices = engine.getProperty('voices')
            
            processed_voices = []

            for v in voices:
                voice_name = v.name
                voice_id = str(v.id) # 确保是字符串
                lower_id = voice_id.lower()

                # --- 过滤逻辑 ---
                if sys.platform == 'darwin':
                    if voice_name in mac_novelty_voices:
                        continue
                    
                    # 【重要修改】不要再过滤 'siri' 了！
                    # 我们只过滤那些完全无法使用的（通常 id 极其简短或是无效引用）
                    # 但保留包含 'siri', 'premium', 'compact' 的 ID

                # --- 语言解析逻辑 (增强版) ---
                lang = "Unknown"
                
                # 优先尝试从 pyttsx3 属性获取
                if hasattr(v, 'languages') and v.languages:
                    raw_lang = v.languages[0] if isinstance(v.languages, list) else v.languages
                    if isinstance(raw_lang, bytes):
                        try:
                            lang = raw_lang.decode('utf-8', errors='ignore').replace('\x05', '')
                        except:
                            lang = str(raw_lang)
                    else:
                        lang = str(raw_lang)

                # 【补全逻辑】如果属性里读不到语言，尝试从 ID 里正则提取
                # macOS 的 ID 通常长这样: com.apple.speech.synthesis.voice.zh_CN.ting-ting.premium
                if lang == "Unknown" or lang == "":
                    # 匹配 .zh_CN. 或 .en_US. 这种模式
                    match = re.search(r'\.([a-z]{2}[_-][A-Z]{2})\.', voice_id)
                    if match:
                        lang = match.group(1).replace('_', '-') # 统一格式为 zh-CN

                # --- 判断是否为 Siri/高质量音色 ---
                # 关键词：siri, premium (高品质), compact (压缩的高品质，通常是系统默认下载的)
                is_high_quality = False
                quality_tag = ""
                
                if any(k in lower_id for k in ['siri', 'premium', 'compact']):
                    is_high_quality = True
                    quality_tag = "[Siri/Premium] "
                
                # 有些系统直接在名字里就叫 "Siri Voice 1"
                if "siri" in voice_name.lower():
                    is_high_quality = True
                    quality_tag = "[Siri] "

                # 组装数据
                processed_voices.append({
                    "id": voice_id,
                    "name": f"{quality_tag}{voice_name}", # 在名字前加上标识，方便前端展示
                    "original_name": voice_name,
                    "lang": lang,
                    "gender": getattr(v, 'gender', 'Unknown'),
                    "is_siri": is_high_quality # 用于排序的标记
                })

            # --- 排序逻辑 ---
            # Python 的 sort 是稳定的。
            # key 解释: (not x['is_siri']) -> True(1) 排后面, False(0) 排前面
            # 所以 is_siri=True 的会排在最前面
            processed_voices.sort(key=lambda x: (not x['is_siri'], x['lang'], x['name']))

            return processed_voices
            
        except ImportError:
            logging.getLogger("app").info("错误: 未找到 pyttsx3 驱动")
            return []
        except Exception as e:
            logging.getLogger("app").info(f"获取系统音色错误: {str(e)}")
            return []

    try:
        available_voices = await asyncio.to_thread(fetch_voices_sync)
        return {
            "count": len(available_voices),
            "voices": available_voices
        }
    except Exception as e:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/upload_gsv_ref_audio")
async def upload_gsv_ref_audio(
    request: Request,
    file: UploadFile = File(...),
):
    fastapi_base_url = str(request.base_url)
    
    # 检查文件扩展名
    file_extension = file.filename.split('.')[-1].lower()
    if file_extension not in ALLOWED_AUDIO_EXTENSIONS:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": f"不支持的文件类型: {file_extension}"}
        )
    
    # 生成唯一文件名
    unique_filename = f"{uuid.uuid4()}.{file_extension}"
    destination = os.path.join(UPLOAD_FILES_DIR, unique_filename)
    
    try:
        # 保存文件
        with open(destination, "wb") as buffer:
            content = await file.read()
            buffer.write(content)
        
        # 构建响应
        file_link = f"{fastapi_base_url}uploaded_files/{unique_filename}"
        
        return JSONResponse(content={
            "success": True,
            "message": "参考音频上传成功",
            "file": {
                "path": file_link,
                "name": file.filename,
                "unique_filename": unique_filename
            }
        })
    
    except Exception as e:
        logger.error(f"参考音频上传失败: {str(e)}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "message": f"文件保存失败: {str(e)}"}
        )


@router.delete("/delete_audio/{filename}")
async def delete_audio(filename: str):
    try:
        file_path = os.path.join(UPLOAD_FILES_DIR, filename)
        
        # 安全检查：确保文件名是UUID格式，防止路径遍历攻击
        if not re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.\w+$", filename):
            return JSONResponse(
                status_code=400,
                content={"success": False, "message": "Invalid filename"}
            )
        
        if os.path.exists(file_path):
            os.remove(file_path)
            return JSONResponse(content={
                "success": True,
                "message": "音频文件已删除"
            })
        else:
            return JSONResponse(
                status_code=404,
                content={"success": False, "message": "文件不存在"}
            )
            
    except Exception as e:
        logger.error(f"删除音频失败: {str(e)}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "message": f"删除失败: {str(e)}"}
        )

