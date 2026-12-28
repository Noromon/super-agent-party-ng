import asyncio
import json
import re
import time
import random
import logging
import datetime

import httpx

from py.get_setting import get_port, load_settings, save_settings
from py.internal_api import internal_auth_headers  # S394d: 自调用带真凭据
from py.diary_system import (append_diary_entry, get_recent_diary_entries, DEFAULT_BOOK_ID,
                             cn_clock_time, clip_for_quote)
from py.diary_chat_integration import summarize_and_save_buffers
from py.token_guard import neutralize as _neutralize
from py.agent_activity import is_agent_busy, last_activity_ts  # S232：非流式长任务繁忙信号（流式用 has_live_streams）；S345 last_activity_ts 空闲延迟


def has_live_streams() -> bool:
    """S173：存在在途（未 done/未 cancelled）流式请求 → 对话正忙，空闲判定应延迟。
    总结/日记自调用均为 stream:False 不注册 relay，不会自引用。"""
    try:
        from py.stream_relay import _active_streams
        return any(not e.get("done") and not e.get("cancelled")
                   for e in _active_streams.values())
    except Exception:
        return False

# 日记智能体「允许」使用的低权限只读工具（白名单）。
# 相比黑名单，白名单更安全也更易维护：新增任何高权限工具都不会被日记系统误用，
# 这里只放联网搜索、知识库、时间天气维基百科 / arxiv 等纯查询类工具。
# S369：补 Bing_search（searchEngine 默认值曾被名单漏掉→webSearch 被拦）等
# 搜索引擎与 S255/S269 网页阅读族；与前端 DIARY_TOOL_OPTIONS 有漂移钉。
DIARY_ALLOWED_TOOLS = [
    # 联网搜索 / 抓取
    "DDGsearch", "searxng", "bochaai_search", "Tavily_search", "Google_search",
    "Brave_search", "Exa_search", "Serper_search", "Bing_search", "youcom_search",
    "browser_lookup", "jina_crawler",
    "Crawl4Ai_search", "firecrawl_search", "simple_fetch", "markdown_new",
    # 时间 / 天气 / 百科 / 论文
    "time", "get_weather", "get_location_coordinates", "get_weather_by_city",
    "get_wikipedia_summary_and_sections", "get_wikipedia_section_content",
    "search_arxiv_papers",
    # 知识库（只读检索）
    "query_knowledge_base",
    # 日记查询
    "query_diary", "list_diary_books",
    # 浏览器控制（内部 CDP 工具）
    "list_pages", "new_page", "close_page", "select_page",
    "navigate_page", "take_snapshot", "click", "fill",
    "take_screenshot", "hover", "press_key", "wait_for", "fill_form",
    "drag", "handle_dialog",
    # S369：网页阅读族（S255/S269 注册过的只读工具，联网查资料的读页链路）
    "web_render", "get_page_markdown", "scroll_and_find", "collect_list",
    "network_watch", "check_redirect", "clean_dom", "remove_element",
    "stop_loading", "escape_back", "reset_page_state",
    "browser_policy_report", "approve_navigation",
]

ACTION_DEFAULT_PROMPTS = {
    "think": (
        "现在是你独处的时刻。请进行一次自我思考，写下一篇简短的日记。"
        "可以回顾最近和用户的互动、你的心情、对某件事的看法或新的想法。"
        "请用第一人称、自然真诚地书写，不要调用任何工具。"
    ),
    "webSearch": (
        "现在是你独处的时刻。请挑选一个你感兴趣或对用户可能有帮助的话题，"
        "使用联网搜索工具去了解一些新鲜资讯，然后把你的发现和感想写成一篇简短的日记。"
        "请用第一人称、自然真诚地书写。"
    ),
    "knowledge": (
        "现在是你独处的时刻。请回顾你所连接的知识库内容，"
        "整理或总结其中你觉得重要或有趣的信息，写成一篇简短的日记或备忘。"
        "请用第一人称、自然真诚地书写。"
    ),
    "imMessage": (
        "现在你忽然有点想念用户，想主动给 TA 发一条消息。"
        "请写一段简短、自然、口语化、第一人称的话，像是主动找用户聊天，"
        "可以是分享心情、关心近况或一个小想法。不要太长。"
    ),
    "browserControl": (
        "现在是你独处的时刻。你可以自由地打开浏览器查看任何你感兴趣的网页，"
        "比如新闻、技术文档、社交媒体或任何你好奇的内容。请浏览你想看的页面，"
        "然后把你的发现和感想写成一篇简短的日记。请用第一人称、自然真诚地书写。"
    ),
    "smartHome": (
        "现在是你独处的时刻。你可以查看当前连接的智能家居设备状态，"
        "了解各个设备的运行情况、传感器数据等。然后把你的观察和想法写成一篇简短的日记。"
        "请用第一人称、自然真诚地书写。"
    ),
}

# S83：自主触发的提示词是固定常量，长期记忆语义检索（m0.search query=该常量）
# 因此每次都命中同一批条目。追加「思绪种子」让每次 query 变化，召回随种子流动。
RECALL_SEEDS = [
    "最近和用户的某次互动里一个没聊完的话题",
    "今天天气或季节带来的一个小感受",
    "重读自己旧日记时冒出的新看法",
    "最近学到或看到的一个新东西",
    "此刻环境中一个细微的变化",
    "对用户近况的一点好奇或关心",
    "一个突发奇想的假设或想象",
    "对之前某个想法的复盘和修正",
    "一件想做但还没开始的小计划",
    "一种说不太清楚的心情",
    "用户某个习惯背后让你想到的事",
    "如果把今天当作一篇故事的开头会怎样",
]


# S208：日记首行时间头（「X月X日晚，快X点半了。」/「YYYY-MM-DD 星期X · 晨间独白」）。
# 种子引子曾把这类（可能写错的）时刻行喂回下一篇造成自复制——引子前剥离。
_TIME_HEAD_RE = re.compile(
    r"(凌晨|清晨|早上|上午|正午|中午|下午|傍晚|晚上|深夜|午夜|晨间|午后|夜间"
    r"|\d{1,2}月\d{1,2}日)")


def _looks_like_time_head(line: str) -> bool:
    line = (line or "").strip()
    if not line or len(line) > 40:
        return False
    if line.endswith(("，", ",", "、", "；")):
        return False
    return bool(_TIME_HEAD_RE.search(line))


async def build_recall_seed(book_id: str = DEFAULT_BOOK_ID, prev_ratio: float = 0.5,
                            seed_clip: int = 40):
    """S83：生成本次日记的思绪种子（约半数概率引用上一篇开头作引子）。

    S447：引子摘录走句末对齐截断并显式声明「该篇已完整写完」——旧写法
    静默截半句，模型会把上一篇当成没写完的断稿接着续。"""
    if random.random() < prev_ratio:
        try:
            recent = await get_recent_diary_entries(book_id, n=1)
            if recent:
                raw = (recent[-1].get("content") or "").strip()
                _lines = raw.splitlines()
                if len(_lines) > 1 and _looks_like_time_head(_lines[0]):
                    raw = "\n".join(_lines[1:]).strip()  # S208
                head = _strip_injection_traces(raw.replace("\n", " "))
                if len(head) >= 8:  # S165：剥痕后残壳过短则退回词池种子，不引用残句
                    quote, clipped = clip_for_quote(head, seed_clip)
                    note = "（该篇已完整写完，引文只是开头摘录）" if clipped else ""
                    return (f"上一篇日记你写到「{quote}」{note}，可以顺着往下想，也可以彻底想点别的"
                            "（引子里若出现时刻，那是旧篇当时的记录，不是现在；此刻只以系统注入的当前时间为准）")
        except Exception as e:
            logging.debug(f"[DiaryEngine] 读取上一篇日记失败，退回词池种子: {e}")
    return random.choice(RECALL_SEEDS)


# S84：自主日记没有对话历史，模型会幻觉「用户今天还没找过我」。
# 把当天已发生的记录（日记条目+mem0 当天新增记忆）注入 system，纠正时间认知。
_TODAY_TYPE_CN = {
    "think": "自我思考", "webSearch": "联网搜索", "knowledge": "知识库",
    # S231：类型名直接标明互动语义——旧「主动消息/对话摘要」不分「谁在场」，
    # 模型会把单方面外发当互动、把摘要里的真实对话忽略掉。
    "imMessage": "你单方面发出的主动消息", "browserControl": "浏览器", "smartHome": "智能家居",
    "chatSummary": "对话记录（用户与你实际说过话）",
}


# S165：注入痕迹过滤器——旧的污染日记（把「当前与你交流的人的名字为…」等
# 系统配置行当冥想题材）会经【今日概况】条目头与思绪种子引子回灌新日记，
# 形成杜撰引文的自我强化链。入概况/引子前剥除这类句式，存量污染随时间脱敏。
_INJECTION_TRACE_RE = re.compile(
    r"(?:宇宙)?当前与你交流的人的名字[为是]?[：:]?[\u4e00-\u9fff\w]{0,10}"
    r"|用户正在使用\s*\S{0,12}\s*软件与你交流\S{0,30}"
    r"|【系统提示】[^\n]{0,60}")


def _strip_injection_traces(text):
    if not text:
        return text
    return _INJECTION_TRACE_RE.sub("", str(text)).strip()


async def _fetch_today_new_memories(limit: int = 5):
    """今天新加入 mem0 的长期记忆（多来自当天真实对话的提取）。失败返回空。"""
    settings = await load_settings()
    ms = (settings or {}).get("memorySettings", {}) or {}
    if not (ms.get("is_memory") and ms.get("selectedMemory")):
        return []
    memory_id = ms["selectedMemory"]
    cur = next((m for m in (settings.get("memories") or []) if m.get("id") == memory_id), None)
    if not cur:
        return []
    from py.llm_gate import get_memory_backend
    m0 = get_memory_backend(memory_id, cur, settings)
    if not m0:
        return []
    today = datetime.date.today().strftime("%Y-%m-%d")

    def _collect():
        data = m0.get_all(user_id=memory_id, limit=50)
        items = data.get("results", []) if isinstance(data, dict) else list(data or [])
        out = []
        for it in items:
            meta = it.get("metadata") or {}
            created = str(it.get("created_at") or meta.get("timetamp") or "")
            if created.startswith(today):
                text = (it.get("memory") or "").strip().replace("\n", " ")
                if text:
                    out.append(text[:60])
        return out[-limit:]
    return await asyncio.to_thread(_collect)


def _entry_head(text: str) -> str:
    """S231：取条目前置正文头——先剥掉开头的空行与 markdown 强调/日期时刻头行。
    旧实现把「**2026年11月16日 星期一 晴**」连同正文一起截 30 字，日期头吃掉预算后
    恰好截出「主人今天没让我…」这类半句，反而强化「用户缺席」错觉（误发事故链一环）。"""
    lines = (text or "").strip().splitlines()
    while lines:
        first = lines[0].strip()
        if not first:
            lines.pop(0)
            continue
        stripped = first.strip("*# ").strip()
        is_date_head = bool(re.search(r"\d{1,2}月\d{1,2}日|\d{4}[年\-]", first)) and len(first) <= 60
        is_bold_head = first.startswith("**") and bool(_TIME_HEAD_RE.search(stripped))
        if is_date_head or is_bold_head:
            lines.pop(0)
            continue
        break
    return " ".join(s.strip() for s in lines).strip()


async def _collect_today_evidence(book_id: str, now=None, max_entries: int = 6):
    """S231：返回 (【今日概况】文本, has_user_chat)。
    chatSummary = 今天用户与角色实际对话过的机证；think 只计数不展开（自证循环防护不变）。"""
    now = now or datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    interact = []
    think_n = 0
    has_user_chat = False
    try:
        entries = await get_recent_diary_entries(book_id, n=40)
        # S86：日记条目时间字段实为 time（diary_system 写入口径），created_at 仅兼容旧数据。
        todays = [e for e in entries
                  if str(e.get("time") or e.get("created_at") or "").startswith(today)]
        think_n = sum(1 for e in todays if e.get("type") == "think")
        has_user_chat = any(e.get("type") == "chatSummary" for e in todays)
        for e in [e for e in todays if e.get("type") != "think"][-max_entries:]:
            t = str(e.get("time") or e.get("created_at") or "")[11:16]
            # S447：句末对齐摘录（截断必带省略号），配合概况头的「均已写完」声明
            head = clip_for_quote(_strip_injection_traces(_entry_head(e.get("content") or "")), 30)[0]
            kind = _TODAY_TYPE_CN.get(e.get("type"), e.get("type") or "记录")
            interact.append(f"- {t} {kind}：{head}")
    except Exception as e:
        logging.debug(f"[DiaryEngine] 读取今日日记条目失败: {e}")
    _n_diary = len(interact)
    try:
        for m in await _fetch_today_new_memories():
            interact.append(f"- 新记忆：{m}")
    except Exception as e:
        logging.debug(f"[DiaryEngine] 读取今日新增记忆失败: {e}")
    logging.getLogger("app").info(
        f"[DiaryEngine] 今日概况：互动={len(interact)}（日记={_n_diary} "
        f"mem0={len(interact) - _n_diary}）思考={think_n} 用户对话={has_user_chat}")
    if interact:
        tail = f"\n（此外今天你已自行发呆写下 {think_n} 篇思考，非互动证据）" if think_n else ""
        hard = ""
        if has_user_chat:
            hard = ("\n（注：上文出现「对话记录」即表明用户今天确实与你说过话，任何输出"
                    "（尤其主动消息）严禁采用「今天还没联系/一整天没听见你说话/没人理你」"
                    "之类缺席预设；「你单方面发出的主动消息」只是你发过言，不代表用户在。）")
        return ("【今日概况】以下是今天已经发生的记录，据此认知时间线"
                "（每篇日记都是当时已写完并保存的摘录，省略号仅代表摘录）：\n"
                "切勿写出「用户今天还没找过我」之类与记录矛盾的话：\n"
                + _neutralize("\n".join(interact), store="diary-today") + tail + hard), has_user_chat
    if think_n:
        return ("【今日概况】到目前为止，今天还没有与用户交流的记录"
                f"（今天你自己已写过 {think_n} 篇思考，非互动）。"
                "若此刻确实还没有互动，可以照实写他还没来找你；"
                "但只要上下文或记忆中显示今天其实聊过，就绝不能那样写。"), False
    return "【今日概况】今天还没有与用户交流的任何记录——今天确实尚未互动。", False


async def build_today_context(book_id: str, now=None, max_entries: int = 6) -> str:
    """S84：【今日概况】块。两个数据源都异常/为空时明示「今天确实尚未交流」。"""
    block, _has = await _collect_today_evidence(book_id, now, max_entries)
    return block


async def has_today_user_interaction(book_id: str, now=None) -> bool:
    """S231：今天是否存在 chatSummary（真实对话）记录——主动消息事实校验的证据门控。"""
    now = now or datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    try:
        entries = await get_recent_diary_entries(book_id, n=40)
        return any(str(e.get("time") or e.get("created_at") or "").startswith(today)
                   and e.get("type") == "chatSummary" for e in entries)
    except Exception as e:
        logging.debug(f"[DiaryEngine] 判定今日对话证据失败: {e}")
        return False


class DiaryEngine:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(DiaryEngine, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True

        self.config = {}
        self.is_running = False
        self._stop_event = None
        self.next_run = 0.0
        self._busy = False
        self._last_chat_summary_check = 0.0
        self._chat_summary_task = None  # S172：总结任务单飞，防积压并发

    # ---------------- 配置 ----------------

    def update_config(self, diary_settings):
        """热更新配置并重置下一次触发时间"""
        self.config = diary_settings or {}
        self._schedule_next()
        logging.debug(f"[DiaryEngine] 配置已更新, enabled={self.config.get('enabled', False)}")

    def get_actions_that_need_tool(self):
        """返回需要自动开启工具的日记动作类型列表"""
        return ["webSearch", "knowledge", "browserControl", "smartHome"]

    async def enable_action_tool(self, action: str):
        """用户手动开启某个日记动作时，自动开启对应的底层工具

        think / imMessage 不需要额外工具，跳过。
        """
        if action == "webSearch":
            return await self._try_enable_web_search()
        elif action == "knowledge":
            return await self._try_enable_knowledge_base()
        elif action == "browserControl":
            return await self._try_enable_browser()
        elif action == "smartHome":
            return await self._try_enable_smart_home()
        return True

    def _enabled(self) -> bool:
        return bool(self.config.get("enabled", False))

    def _pause_on_busy(self) -> bool:
        """S232：对话/长任务进行中是否暂停日记触发计时器（默认开）。"""
        return bool(self.config.get("pauseOnBusy", True))

    def _schedule_next(self):
        """根据随机区间排下一次触发时间"""
        min_m = max(1, int(self.config.get("minMinutes", 10) or 10))
        max_m = max(min_m, int(self.config.get("maxMinutes", 60) or 60))
        delay = random.randint(min_m, max_m) * 60
        self.next_run = time.time() + delay
        logging.debug(f"[DiaryEngine] 下一次日记触发约在 {delay // 60} 分钟后")

    def _in_quiet_window(self, dt) -> bool:
        """是否处于夜间静默时间段（默认 0-8 点，支持跨夜如 22-8）"""
        try:
            start = int(self.config.get("quietStart", 0))
            end = int(self.config.get("quietEnd", 8))
        except Exception:
            start, end = 0, 8
        if start == end:
            return False
        hour = dt.hour
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    # ---------------- 生命周期 ----------------

    async def start(self):
        self._stop_event = asyncio.Event()
        self.is_running = True
        self._schedule_next()
        logging.info("[DiaryEngine] 日记引擎已启动")
        try:
            while not self._stop_event.is_set():
                try:
                    await self._tick()
                except Exception as e:
                    logging.error(f"[DiaryEngine] tick 异常: {e}")
                await asyncio.sleep(5)
        finally:
            self.is_running = False
            logging.info("[DiaryEngine] 日记引擎已退出")

    def stop(self):
        self.is_running = False
        if self._stop_event:
            self._stop_event.set()

    async def _tick(self):
        if not self._enabled():
            return

        # 聊天总结检查（每 60 秒检查一次）
        now_ts = time.time()
        if now_ts - self._last_chat_summary_check > 60:
            self._last_chat_summary_check = now_ts
            summary_cfg = self.config.get("chatSummary", {}) or {}
            if summary_cfg.get("enabled", True):
                idle_min = max(1, int(summary_cfg.get("idleMinutes", 15) or 15))
                # S181：总结响应超时与失败重试间隔可配置（非法值交由下游回落默认）
                def _cfg_num(name):
                    try:
                        return int(summary_cfg.get(name, 0) or 0)
                    except (TypeError, ValueError):
                        return 0
                summary_timeout = _cfg_num("timeoutSeconds")
                summary_retry = _cfg_num("retrySeconds")
                # S172：单飞——上一个总结未落地就不再叠任务（曾每分钟积压自调用打满引擎）
                # S173：在途流=对话正忙（agent 长任务执行中），本 tick 跳过，下个 60s 再查
                # S232：开关开启时在途非流式请求（IM bot/子代理）同样算忙
                # S317：审批/提问卡挂起中=对话等待用户决策，同样推迟总结（防半截对话被当"空闲"总结）
                try:
                    from py.approval_store import pending_count as _apc
                    _appr_held = bool(_apc())
                except Exception:
                    _appr_held = False
                _busy_now = has_live_streams() or _appr_held or (self._pause_on_busy() and is_agent_busy())
                if ((self._chat_summary_task is None or self._chat_summary_task.done())
                        and not _busy_now):
                    self._chat_summary_task = asyncio.create_task(
                        summarize_and_save_buffers(idle_min, summary_timeout, summary_retry))

        if self._busy:
            return
        now = time.time()
        if now < self.next_run:
            return

        # S232：对话/长任务进行中 → 计时挂起（不消费排程、不跳过本轮），60s 后重试
        if self._pause_on_busy() and (has_live_streams() or is_agent_busy()):
            self.next_run = now + 60
            logging.info("[DiaryEngine] 对话/长任务进行中，日记计时挂起，60 秒后重试")
            return

        # S345：会话空闲未满延迟 → 继续等待（日记不得紧贴对话收尾触发；
        # 刚结束的会话若含长任务历史，夺舍风险最高的就是这第一枪）
        try:
            _idle_min = int(self.config.get("idleDelayMinutes", 10) or 0)
        except (TypeError, ValueError):
            _idle_min = 10
        if _idle_min > 0:
            _idle_for = now - last_activity_ts()
            if _idle_for < _idle_min * 60:
                self.next_run = now + 60
                logging.info("[DiaryEngine] 距最后会话活动仅 %.0fs（需≥%d 分钟），"
                             "日记延后 60 秒重查", _idle_for, _idle_min)
                return

        # 命中触发点：先排下一次，避免阻塞期间重复触发
        self._schedule_next()

        # 夜间静默：跳过本次
        if self._in_quiet_window(datetime.datetime.now()):
            logging.info("[DiaryEngine] 处于夜间静默时段，跳过本次日记")
            return

        action = self._pick_action()
        if not action:
            logging.info("[DiaryEngine] 未启用任何日记动作，跳过")
            return

        asyncio.create_task(self._run_action(action))

    # ---------------- 动作 ----------------

    def _pick_action(self):
        """按权重随机选择一个已启用的动作"""
        actions = self.config.get("actions", {}) or {}
        pool = []
        weights = []
        for key in ["think", "webSearch", "knowledge", "imMessage", "browserControl", "smartHome"]:
            cfg = actions.get(key, {}) or {}
            if cfg.get("enabled", False):
                w = max(1, int(cfg.get("weight", 1) or 1))
                pool.append(key)
                weights.append(w)
        if not pool:
            return None
        return random.choices(pool, weights=weights, k=1)[0]

    async def _resolve_active_book(self):
        """根据当前启用的角色卡，决定这篇日记写进哪个日记本。

        返回 (book_id, character_id, character_name)。
        未启用角色卡 / 无选中角色时落到默认兜底日记本。
        """
        try:
            settings = await load_settings()
            ms = (settings or {}).get("memorySettings", {}) or {}
            if ms.get("is_memory") and ms.get("selectedMemory"):
                mem_id = ms.get("selectedMemory")
                for mem in (settings.get("memories", []) or []):
                    if mem.get("id") == mem_id:
                        return mem_id, mem_id, (mem.get("name") or "")
        except Exception as e:
            logging.error(f"[DiaryEngine] 解析当前角色失败: {e}")
        return DEFAULT_BOOK_ID, None, ""

    async def _broadcast_settings(self, settings):
        """保存设置后推送给所有前端，让 UI 即时反映变更"""
        try:
            from py.ws_manager import ws_manager
            await ws_manager.broadcast_settings_update(settings)
        except Exception as e:
            logging.error(f"[DiaryEngine] 广播设置失败: {e}")

    async def _try_enable_web_search(self) -> bool:
        """尝试开启联网搜索功能，返回是否成功"""
        try:
            settings = await load_settings()
            ws = (settings or {}).get("webSearch", {}) or {}
            if ws.get("enabled", False):
                return True
            ws["enabled"] = True
            settings["webSearch"] = ws
            await save_settings(settings)
            await self._broadcast_settings(settings)
            logging.info("[DiaryEngine] 已自动开启联网搜索功能")
            return True
        except Exception as e:
            logging.error(f"[DiaryEngine] 尝试开启联网搜索失败: {e}")
            return False

    async def _try_enable_knowledge_base(self) -> bool:
        """尝试开启知识库功能，返回是否成功（至少有一个知识库被启用）"""
        try:
            settings = await load_settings()
            kb_list = (settings or {}).get("knowledgeBases", []) or []
            if any(kb.get("enabled", False) for kb in kb_list if isinstance(kb, dict)):
                return True
            settings["KBSettings"] = (settings or {}).get("KBSettings", {}) or {}
            settings["KBSettings"]["enabled"] = True
            await save_settings(settings)
            await self._broadcast_settings(settings)
            logging.info("[DiaryEngine] 已自动开启知识库功能")
            return True
        except Exception as e:
            logging.error(f"[DiaryEngine] 尝试开启知识库失败: {e}")
            return False

    async def _try_enable_browser(self) -> bool:
        """尝试开启浏览器控制（内建 CDP），返回是否成功

        使用 internal 模式：直接通过 Chrome DevTools Protocol 连接本地 Chrome，
        无需启动外部 MCP 服务器。工具由 all_cdp_tools 提供。
        """
        try:
            settings = await load_settings()
            cdp = (settings or {}).get("chromeMCPSettings", {}) or {}
            if cdp.get("enabled", False) and cdp.get("type") == "internal":
                return True
            cdp["enabled"] = True
            cdp["type"] = "internal"
            settings["chromeMCPSettings"] = cdp
            await save_settings(settings)
            await self._broadcast_settings(settings)
            logging.info("[DiaryEngine] 已自动开启浏览器控制功能（内建 CDP）")
            return True
        except Exception as e:
            logging.error(f"[DiaryEngine] 尝试开启浏览器控制失败: {e}")
            return False

    async def _try_enable_smart_home(self) -> bool:
        """尝试开启智能家居（Home Assistant）并初始化 HA_client，返回是否成功"""
        try:
            settings = await load_settings()
            ha = (settings or {}).get("HASettings", {}) or {}
            if ha.get("enabled", False):
                # 检查 HA_client 是否已实际初始化
                try:
                    import server
                    if server.HA_client is not None:
                        return True
                except Exception:
                    pass

            api_key = (ha.get("api_key") or "").strip()
            ha_url = (ha.get("url") or "http://127.0.0.1:8123").strip()
            if not api_key:
                await self._notify_user(
                    "智能家居开启失败",
                    "未配置 Home Assistant API Key，请先在设置中填写 api_key 和 url 后再启用。"
                )
                return False

            ha["enabled"] = True
            settings["HASettings"] = ha
            await save_settings(settings)
            await self._broadcast_settings(settings)

            # 通过 HTTP 调用服务器的 /start_HA 端点来真正初始化 HA_client
            port = get_port()
            url = f"http://127.0.0.1:{port}/start_HA"
            payload = {"data": {"api_key": api_key, "url": ha_url}}
            async with httpx.AsyncClient(timeout=15.0, headers=internal_auth_headers()) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code == 200:
                    logging.info("[DiaryEngine] 智能家居 MCP 客户端已初始化")
                    return True
                else:
                    detail = ""
                    try:
                        detail = resp.json().get("error", "")
                    except Exception:
                        detail = resp.text[:200]
                    logging.error(f"[DiaryEngine] 初始化 HA 客户端失败: {resp.status_code} {detail}")
                    # 回退 settings
                    try:
                        settings2 = await load_settings()
                        settings2["HASettings"]["enabled"] = False
                        await save_settings(settings2)
                        await self._broadcast_settings(settings2)
                    except Exception:
                        pass
                    return False
        except Exception as e:
            logging.error(f"[DiaryEngine] 尝试开启智能家居失败: {e}")
            try:
                settings2 = await load_settings()
                settings2["HASettings"]["enabled"] = False
                await save_settings(settings2)
                await self._broadcast_settings(settings2)
            except Exception:
                pass
            return False

    async def _notify_user(self, title: str, message: str):
        """向用户发送通知消息"""
        try:
            from py.ws_manager import ws_manager
            await ws_manager.broadcast({
                "type": "diary_entry",
                "data": {
                    "actionType": "system_notify",
                    "title": title,
                    "content": message,
                    "characterName": "",
                }
            })
        except Exception as e:
            logging.error(f"[DiaryEngine] 通知用户失败: {e}")

    async def _run_action(self, action: str):
        self._busy = True
        try:
            # 执行前尝试开启对应功能
            if action == "webSearch":
                ok = await self._try_enable_web_search()
                if not ok:
                    await self._notify_user(
                        "联网搜索开启失败",
                        "日记系统尝试开启联网搜索功能失败，本次将退回到纯思考模式。"
                    )
                    action = "think"
            elif action == "knowledge":
                ok = await self._try_enable_knowledge_base()
                if not ok:
                    await self._notify_user(
                        "知识库开启失败",
                        "日记系统尝试开启知识库功能失败，请检查是否有已配置的知识库。本次将退回到纯思考模式。"
                    )
                    action = "think"
            elif action == "browserControl":
                ok = await self._try_enable_browser()
                if not ok:
                    await self._notify_user(
                        "浏览器控制开启失败",
                        "日记系统尝试开启浏览器控制功能失败，本次将退回到纯思考模式。"
                    )
                    action = "think"
            elif action == "smartHome":
                ok = await self._try_enable_smart_home()
                if not ok:
                    await self._notify_user(
                        "智能家居开启失败",
                        "日记系统尝试开启智能家居功能失败，本次将退回到纯思考模式。"
                    )
                    action = "think"

            content = await self._invoke_agent(action)
            if not content:
                logging.warning(f"[DiaryEngine] 动作 {action} 未生成内容")
                return

            book_id, character_id, character_name = await self._resolve_active_book()
            pushed_to = []

            # S231：imMessage 事实校验——今天存在对话证据(chatSummary)时做一次性语义校对，
            # 防「今天一整天都没听见你说话」这类与当日记录矛盾的消息直达用户。
            # 校验器故障 fail-open（原文照发+日志），只有判矛盾且无有效改写才丢弃归档 think。
            if action == "imMessage" and content:
                try:
                    if await has_today_user_interaction(book_id):
                        _tb = await build_today_context(book_id)
                        reviewed = await self._truthful_review_im(content, _tb)
                        if reviewed == "":
                            await append_diary_entry(
                                "think", content,
                                title="【校对丢弃】" + content.strip().splitlines()[0][:16],
                                book_id=book_id, character_id=character_id,
                                character_name=character_name)
                            logging.getLogger("app").info(
                                "[DiaryTruth] 主动消息与当日对话证据矛盾且无可用改写，已丢弃（归档 think）")
                            return
                        content = reviewed
                except Exception as e:
                    logging.warning(f"[DiaryEngine] 主动消息事实校验异常，原文放行: {e}")

            # imMessage 动作：随机选择一个渠道发送（S71：按平台去重后随机；
            # 同平台勾选了多个显式目标时全发，字典条目 {platform, chatId} 与旧字符串条目兼容）
            if action == "imMessage":
                im_targets = self.config.get("imTargets", []) or []
                if im_targets:
                    from collections import OrderedDict
                    by_platform = OrderedDict()
                    for tgt in im_targets:
                        if isinstance(tgt, dict):
                            p = tgt.get("platform", "")
                            if p:
                                by_platform.setdefault(p, []).append(tgt.get("chatId"))
                        elif tgt:
                            by_platform.setdefault(tgt, []).append(None)
                    # S71：imTargetMap {platform: [chat_id...]} 覆盖显式目标（仅作用已勾选渠道；
                    # 空/未配置 = 保持自动=触发时解析当前激活主会话）
                    target_map = self.config.get("imTargetMap", {}) or {}
                    for _p in list(by_platform.keys()):
                        if _p == "chat":
                            continue
                        _ids = [str(c) for c in (target_map.get(_p) or []) if c]
                        if _ids:
                            by_platform[_p] = _ids
                    platform = random.choice(list(by_platform.keys())) if by_platform else ""
                    chat_ids = [c for c in by_platform.get(platform, []) if c]
                    if platform == "chat":
                        await self._push_to_chat(action, content, character_name)
                        pushed_to.append("chat")
                    elif platform and await self._push_to_im(
                            platform, chat_ids or None, content):
                        pushed_to.append(platform)

            # 持久化日记（写进对应角色的日记本）
            title = content.strip().splitlines()[0][:24] if content.strip() else ""
            await append_diary_entry(action, content, title=title, pushed_to=pushed_to,
                                     book_id=book_id, character_id=character_id,
                                     character_name=character_name)
        except Exception as e:
            logging.error(f"[DiaryEngine] 执行动作 {action} 失败: {e}")
        finally:
            self._busy = False

    async def _build_past_recall_block(self, book_id: str, now=None) -> str:
        """S447：既往回忆注入——从旧条目随机抽样做句末对齐摘录，另随机 n 篇
        全文展开（超长保险截断并声明原文完整保存）。上一篇与当日条目不抽。
        段头显式声明：省略号仅代表摘录，不代表当时没写完。"""
        try:
            clip_n = max(0, int(self.config.get("recallClipCount", 3)))
            full_n = max(0, int(self.config.get("recallFullCount", 1)))
        except (TypeError, ValueError):
            clip_n, full_n = 3, 1
        if clip_n == 0 and full_n == 0:
            return ""
        try:
            pool = await get_recent_diary_entries(book_id, n=200)
        except Exception as e:
            logging.debug(f"[DiaryEngine] 既往回忆读取失败: {e}")
            return ""
        if not pool:
            return ""
        now = now or datetime.datetime.now()
        today = now.strftime("%Y-%m-%d")
        prev_id = pool[-1].get("id")
        cands = [e for e in pool
                 if not str(e.get("time") or e.get("created_at") or "").startswith(today)
                 and e.get("id") != prev_id]
        if not cands:
            return ""
        lines = ["【既往回忆】以下都是你过去写下的日记（每篇都已完整写完并保存；"
                 "省略号仅代表此处摘录，不代表当时没写完）："]
        if clip_n:
            clip_chars = int(self.config.get("recallClipChars", 120) or 120)
            for e in random.sample(cands, min(clip_n, len(cands))):
                t = str(e.get("time") or e.get("created_at") or "")[11:16]
                body = clip_for_quote(_strip_injection_traces(str(e.get("content") or "")),
                                      clip_chars)[0]
                kind = _TODAY_TYPE_CN.get(e.get("type"), e.get("type") or "记录")
                if body:
                    lines.append(f"- {t} {kind}：{body}")
        if full_n:
            try:
                full_max = max(100, int(self.config.get("recallFullMaxChars", 2000) or 2000))
            except (TypeError, ValueError):
                full_max = 2000
            for e in random.sample(cands, min(full_n, len(cands))):
                d = str(e.get("time") or e.get("created_at") or "")[:10]
                body = str(e.get("content") or "").strip()
                if len(body) > full_max:
                    body = clip_for_quote(body, full_max)[0] + "（保险截断，原文完整已保存）"
                if body:
                    lines.append(f"- 全文回读（{d}）：{body}")
        return "\n".join(lines) if len(lines) > 1 else ""

    async def _build_messages(self, action: str):
        persona = self.config.get("prompt", "") or ""
        now = datetime.datetime.now()
        now_str = now.strftime("%Y-%m-%d %H:%M")
        weekday = "一二三四五六日"[now.weekday()]
        sys_parts = []
        if persona:
            sys_parts.append(persona)
        sys_parts.append(f"当前时间：{now_str}（星期{weekday}，{cn_clock_time(now)}）。这是一次系统自动触发的「自主日记」时刻，用户并没有主动与你说话。日夜晨昏的判断只以当前时间为准，旧日记或记忆里的夜晚场景与此刻无关。写具体时刻请沿用括号内的中文时刻表述，不要自行换算。")
        # S204 通道语义：本通道输出文本本身即被归档/转达的内容——「写日记/发消息」的正确
        # 动作是写正文，不是发起调用（历史事故：正文尸块 write_diary/mimic_human 直落日记与 IM）
        sys_parts.append(
            "本通道语义：你直接输出的文本本身就是要归档的日记正文、或要转达给用户的话。"
            "想记录或转达什么，写进正文即可。可调用能力以系统注入的「当前能力索引」为准，"
            "索引之外的工具在本轮不存在；严禁在正文书写任何形式的调用标记。")
        system_prompt = "\n\n".join(sys_parts)
        user_prompt = ACTION_DEFAULT_PROMPTS.get(action, ACTION_DEFAULT_PROMPTS["think"])
        # S83：思绪种子——让每次检索 query 变化，长期记忆召回不再恒为同一条
        # S84：同一 book 顺带拼【今日概况】，纠正「今天还没说过话」类时间幻觉
        book_id, _cid, _cname = await self._resolve_active_book()
        today_block = await build_today_context(book_id, now)
        system_prompt = system_prompt + "\n\n" + today_block
        # S447：既往回忆块（随机摘录+随机全文）——让模型看见并确认旧日记都存在且均已写完
        try:
            _recall_block = await self._build_past_recall_block(book_id, now)
            if _recall_block:
                system_prompt = system_prompt + "\n\n" + _neutralize(_recall_block, store="diary-recall")
        except Exception as e:
            logging.debug(f"[DiaryEngine] 既往回忆注入失败: {e}")
        try:
            _seed_clip = max(10, int(self.config.get("recallSeedClip", 40) or 40))
        except (TypeError, ValueError):
            _seed_clip = 40
        seed = await build_recall_seed(book_id, seed_clip=_seed_clip)
        user_prompt = f"{user_prompt}\n\n（本次思绪不妨从以下内容开始：{seed}。）"
        if action == "imMessage":
            # S231：防重复骚扰——事故里角色刚问过「吃饭了没」又发「有没有好好吃饭」。
            try:
                _recent = await get_recent_diary_entries(book_id, n=20)
                _cut = (now - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M")
                prevs = [e for e in _recent if e.get("type") == "imMessage"
                         and str(e.get("time") or e.get("created_at") or "")[:16] >= _cut]
                if prevs:
                    # S447：引用上一条主动消息走句末对齐截断+完结声明，防「话没说完」误读
                    prev_txt = clip_for_quote(
                        _strip_injection_traces((prevs[-1].get("content") or "").strip()), 120)[0]
                    if prev_txt:
                        user_prompt += ("\n（提醒：你 24 小时内上一条主动消息是「" + prev_txt + "」。"
                                        "该条已完整发出，引文仅为摘录。"
                                        "这次别重复相近的问候或重复提问，换一个全新的由头。）")
            except Exception as e:
                logging.debug(f"[DiaryEngine] 主动消息防重复提示失败: {e}")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"[system]: {user_prompt}"},
        ]
        # S133b：固定常量提示词会稀释检索 query，记忆召回仍偏向同一批条目；
        # 把思绪种子单独作为长期记忆检索 query 传给 server（recall_query）
        return messages, seed

    async def _get_enable_tools_for_action(self, action: str):
        """S74：每动作工具策略（diarySettings.actions.<key>.tools_mode）。

        lowpriv（默认=现状）= 只读低权限白名单；none = 0 工具；
        inherit = 继承角色全部工具（返回 None，不发名单）；
        custom = 用户自填 tools_list。
        """
        cfg = ((self.config.get("actions", {}) or {}).get(action) or {})
        mode = str(cfg.get("tools_mode") or "lowpriv").lower()
        if mode == "none":
            return []
        if mode == "inherit":
            return None
        if mode == "custom":
            return [t for t in (cfg.get("tools_list") or []) if t]
        tools = list(DIARY_ALLOWED_TOOLS)
        if action == "smartHome":
            try:
                from server import HA_client
                if HA_client and HA_client._tools:
                    for t in HA_client._tools:
                        name = t.get("name") or (t.get("function", {}) or {}).get("name", "")
                        if name and name not in tools:
                            tools.append(name)
            except Exception:
                pass
        return tools

    async def _invoke_agent(self, action: str) -> str:
        """调用本地主智能体生成日记内容（按 S74 每动作工具策略限制）"""
        port = get_port()
        url = f"http://127.0.0.1:{port}/v1/chat/completions"
        enable_tools = await self._get_enable_tools_for_action(action)
        messages, recall_seed = await self._build_messages(action)
        payload = {
            "model": "super-model",
            "messages": messages,
            "stream": False,
            "is_app_bot": True,
            "platform": "diary",
            "sanitize_plain_output": True,  # S204：正文尸块端点剥除（纯块→空→未生成内容出口）
            "enable_web_search": action == "webSearch",
            "recall_query": recall_seed,
        }
        if enable_tools is not None:
            # None 必须整个省略（server 模型 List[str]=None 不接受显式 null）
            payload["enable_tools"] = enable_tools
        try:
            async with httpx.AsyncClient(timeout=300.0, headers=internal_auth_headers()) as client:
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                return (data.get("choices", [{}])[0]
                            .get("message", {})
                            .get("content", "") or "").strip()
        except Exception as e:
            logging.error(f"[DiaryEngine] 调用智能体失败: {e}")
            return ""

    async def _truthful_review_im(self, draft: str, today_block: str) -> str:
        """S231：主动消息事实校对 pass（仅在今日有对话证据时被调用）。

        返回：改写文本 / 原文（无矛盾或任何解析、调用故障 fail-open）/ ""（判矛盾但改写为空→丢弃）。
        走与生成同一条本机网关链路（platform=diary；S231 起 diary 自调用不入 mem0 与对话摘要缓冲）。
        """
        port = get_port()
        url = f"http://127.0.0.1:{port}/v1/chat/completions"
        sys_txt = (
            "你是事实校对器。给定【今日概况】与一条将要发给用户的『主动消息』草稿，"
            "检查草稿是否含有与今日记录矛盾的说法（例如声称用户整天没来找你、一整天没听见你说话、"
            "没人理你，而记录里其实出现了『对话记录』）。有矛盾则只把这些句子改写为与记录一致、"
            "自然口语化的表达，其余内容与个人风格原样保留；无矛盾则原样返回。"
            '只输出一个 JSON 对象：第一个字符是 { ，最后一个字符是 } ，结构为 '
            '{"fixed": true或false, "text": "最终文本"}。'
            "fixed=是否做了改写；text=最终文本。禁止 markdown 代码块、解释、额外键。"
        )
        payload = {
            "model": "super-model",
            "messages": [
                {"role": "system", "content": sys_txt},
                {"role": "user", "content": today_block + "\n\n【草稿】\n" + draft},
            ],
            "stream": False,
            "is_app_bot": True,
            "platform": "diary",
        }
        try:
            async with httpx.AsyncClient(timeout=120.0, headers=internal_auth_headers()) as client:
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
                out = (resp.json().get("choices", [{}])[0]
                           .get("message", {}).get("content", "") or "").strip()
        except Exception as e:
            logging.warning(f"[DiaryTruth] 校对调用失败，原文放行: {e}")
            return draft
        parsed = self._parse_review_json(out)
        if not isinstance(parsed, dict):
            logging.warning(f"[DiaryTruth] 校对输出不可解析，原文放行: {out[:120]!r}")
            return draft
        if parsed.get("fixed") is True:
            txt = str(parsed.get("text") or "").strip()
            if txt:
                logging.getLogger("app").info(
                    "[DiaryTruth] 主动消息与当日对话记录矛盾，已按证据改写后发送")
                return txt
            logging.getLogger("app").info("[DiaryTruth] 校对判矛盾但改写为空")
            return ""
        return draft

    @staticmethod
    def _parse_review_json(out: str):
        """剥 ``` 围栏后严格 json.loads，失败退 repair_loose_json（S134 同款兜底）。"""
        cand = (out or "").strip()
        if cand.startswith("```"):
            cand = cand.split("\n", 1)[-1]
            if cand.rstrip().endswith("```"):
                cand = cand.rstrip()[:-3]
            cand = cand.strip()
        try:
            return json.loads(cand)
        except Exception:
            pass
        try:
            from py.memory_store import repair_loose_json
            repaired = repair_loose_json(cand)
            if repaired:
                return json.loads(repaired)
        except Exception:
            pass
        return None

    async def _push_to_chat(self, action: str, content: str, character_name: str = ""):
        """通过 WebSocket 广播日记给网页端，由前端直接展示"""
        try:
            from py.ws_manager import ws_manager
            await ws_manager.broadcast({
                "type": "diary_entry",
                "data": {
                    "actionType": action,
                    "content": content,
                    "characterName": character_name or "",
                }
            })
        except Exception as e:
            logging.error(f"[DiaryEngine] 推送到网页端失败: {e}")

    async def _push_to_im(self, platform: str, chat_id, content: str) -> bool:
        """复用已连接 IM 机器人的行为引擎 handler，把日记内容原样转达给用户"""
        if not platform:
            return False
        try:  # S166：主动外发登记观战线（HUD/通知中心可见）
            from py import notification_center as _nc
            _nc.emit("bot", "日记主动转达（" + str(platform) + "）：" + content[:80])
        except Exception:
            pass
        try:
            from py.behavior_engine import (
                global_behavior_engine, BehaviorItem, BehaviorAction,
                BehaviorTrigger, BehaviorTriggerTime, BehaviorTriggerNoInput, BehaviorTriggerCycle,
            )
            handler = global_behavior_engine.handlers.get(platform)
            if not handler:
                logging.getLogger("app").warning(f"[DiaryEngine] IM 平台 {platform} 未注册或未启动，跳过")
                return False

            relay_prompt = (
                "你刚刚想主动给用户说一段话，请把下面这段内容自然地发送给用户"
                "（保持原意，可微调语气，不要解释、不要加前后缀）：\n\n" + content
            )
            trigger = BehaviorTrigger(
                type="cycle",
                time=BehaviorTriggerTime(timeValue="00:00:00", days=[]),
                noInput=BehaviorTriggerNoInput(latency=30),
                cycle=BehaviorTriggerCycle(cycleValue="00:00:30", repeatNumber=1, isInfiniteLoop=False),
            )
            behavior = BehaviorItem(
                enabled=True,
                trigger=trigger,
                action=BehaviorAction(type="prompt", prompt=relay_prompt),
                platform=platform,
                platforms=[platform],
            )

            # S71 目标解析序：显式指定(单个或列表) > 当前激活主会话(最近活跃对端) > 已配置行为目标
            if chat_id:
                targets = list(dict.fromkeys(
                    chat_id if isinstance(chat_id, (list, tuple, set)) else [chat_id]))
            else:
                activity = global_behavior_engine.platform_activity.get(platform) or {}
                if activity:
                    targets = [max(activity, key=activity.get)]
                else:
                    targets = list(global_behavior_engine.platform_targets.get(platform, []))
            if not targets:
                logging.getLogger("app").warning(
                    f"[DiaryEngine] 平台 {platform} 无可用会话对端（无活跃记录且未配置行为目标），跳过本次推送")
                return False
            for cid in set(targets):
                asyncio.create_task(handler(cid, behavior))
            return True
        except Exception as e:
            logging.error(f"[DiaryEngine] 推送到 IM({platform}) 失败: {e}")
            return False


# 全局单例
global_diary_engine = DiaryEngine()
