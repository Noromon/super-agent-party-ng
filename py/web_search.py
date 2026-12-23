
import logging
import asyncio
import json
import os
import time
from bs4 import BeautifulSoup
import requests
from tavily import TavilyClient
from ddgs import DDGS
from py.get_setting import load_settings
from py.load_files import check_robots_txt, is_private_ip
from py.proxy_util import http_ua, tool_egress, tool_requests_proxies
from urllib.parse import urlparse

def _apply_ddg_ua(settings):
    """S88：配置了全局 UA 时覆盖 ddgs 引擎 headers_update（未配置保持 primp
    impersonate 随机浏览器指纹）。引擎实例每次 text() 时按类属性读取，
    DDGS() 每轮新建 → 类级 patch 即时生效。"""
    _ua = http_ua(settings, "")
    if not _ua:
        return False
    try:
        from ddgs.engines import ENGINES
        for _cls in ENGINES.get("text", {}).values():
            _cls.headers_update = {**dict(_cls.headers_update or {}),
                                   "User-Agent": _ua}
        return True
    except Exception as _ua_e:
        logging.getLogger("app").info(f"[UA] DDG 引擎 UA 注入失败: {_ua_e}")
        return False


async def DDGsearch(query, use_proxy: bool = False):
    settings = await load_settings()
    # S85-D：统一 normalize（支持 http/socks5/socks5h 与裸 host:port；
    # system 模式探测 env/WinINET）。垃圾输入 → None 直连，绝不抛异常。
    # S424：出口走 agent 工具代理挡位（默认直连，use_proxy 单次走代理）
    proxy_url = tool_egress(settings, use_proxy)
    if proxy_url and proxy_url.split("://", 1)[0] in ("socks4", "socks4a"):
        return ("[Error] DuckDuckGo 引擎（primp 内核）不支持 SOCKS4 代理，"
                "请在 设置→系统→代理 改用 socks5h:// 或 http:// 代理。")
    # S88：全局 UA 注入（详见 _apply_ddg_ua）
    _apply_ddg_ua(settings)
    def sync_search():
        max_results = settings['webSearch']['duckduckgo_max_results'] or 10
        try:
            # S69：钉死 backend="duckduckgo"。此前经 langchain 包装的默认 backend="auto"
            # 会让 ddgs 库遍历 wikipedia/google/yahoo/bing 等全部引擎兜底，违背用户指定 DDG 的语义。
            with DDGS(proxy=proxy_url, timeout=30) as ddgs:
                raw = ddgs.text(query, max_results=max_results, backend="duckduckgo")
            results = [{
                'title': item.get('title', ''),
                'link': item.get('href', ''),
                'snippet': item.get('body', ''),
            } for item in raw]
            return json.dumps(results, indent=2, ensure_ascii=False)
        except Exception as e:
            logging.getLogger("app").info(f"An error occurred: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        # 使用默认executor在单独线程中执行同步操作
        return await asyncio.get_event_loop().run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Event loop error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."
    
duckduckgo_tool = {
    "type": "function",
    "function": {
        "name": "DDGsearch",
        "description": f"通过关键词获得DuckDuckGo搜索上的信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词，可以是多个词语，多个词语之间用空格隔开。",
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                },
            },
            "required": ["query"],
        },
    },
}

async def searxng(query, categories="general", use_proxy: bool = False):
    settings = await load_settings()
    def sync_search(query):
        max_results = settings['webSearch']['searxng_max_results'] or 10
        api_url = settings['webSearch']['searxng_url'] or "http://127.0.0.1:8080"
        engines = settings['webSearch']['searxng_engines'] or None
        is_select = settings['webSearch']['searxng_is_select'] or False
        headers = {"User-Agent": http_ua(settings, "Mozilla/5.0")}
        params = {
            "q": query, 
            "categories": categories,
            "count": max_results
        }
        if engines and is_select:
            params["engines"] = engines

        try:
            response = requests.get(api_url + "/search", headers=headers, params=params,
                                    proxies=tool_requests_proxies(settings, api_url, use_proxy))
            html_content = response.text

            soup = BeautifulSoup(html_content, 'html.parser')
            results = []

            for result in soup.find_all('article', class_='result'):
                title = result.find('h3').get_text() if result.find('h3') else 'No title'
                
                # 修复：使用正确的选择器
                link_elem = result.find('a', class_='url_header')
                if not link_elem:
                    # 备用方案：从h3内的链接获取
                    h3 = result.find('h3')
                    link_elem = h3.find('a') if h3 else None
                
                link = link_elem['href'] if link_elem and link_elem.get('href') else 'No link'
                
                # S356c：单次 find（原三元两侧各 find 一次=重复解析）
                snippet_elem = result.find('p', class_='content')
                snippet = snippet_elem.get_text() if snippet_elem else 'No snippet'
                
                results.append({
                    'title': title,
                    'link': link,
                    'snippet': snippet
                })

            return json.dumps(results, indent=2, ensure_ascii=False)
            
        except Exception as e:
            logging.getLogger("app").info(f"Search error: {e}")
            return f"Search error: {e}"

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search, query)
    except Exception as e:
        logging.getLogger("app").info(f"Async error: {e}")
        return f"Async error: {e}"

searxng_tool = {
    "type": "function",
    "function": {
        "name": "searxng",
        "description": "通过SearXNG开源元搜索引擎获取网络信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "搜索关键词，支持自然语言和多关键词组合查询",
                },
                "categories": {
                    "type": "string",
                    "description": "搜索类别，请根据用户意图选择最合适的分类。可选值：'general'(综合/默认，适合大部分百科与常识查询), 'news'(新闻，适合搜近期发生的事件), 'images'(图片，适合找图), 'videos'(视频，适合找视频资源), 'it'(IT技术，适合搜代码报错、编程开发相关), 'science'(科学，适合搜学术论文与科学资料)。",
                    "enum": ["general", "news", "images", "videos", "it", "science"],
                    "default": "general"
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                },
            },
            "required": ["query"],
        },
    },
}

async def bochaai_search(query, use_proxy: bool = False):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['bochaai_max_results'] or 10
        api_key = settings['webSearch'].get('bochaai_api_key', "")
        
        if not api_key:
            return "[Error] This search engine is not configured by the user. Choose a different search tool - the missing API key is not your failure."

        url = "https://api.bochaai.com/v1/web-search"
        headers = {
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json'
        }
        _ua = http_ua(settings, "")
        if _ua:
            headers["User-Agent"] = _ua
        payload = json.dumps({
            "query": query,
            "summary": True,
            "count": max_results
        })

        try:
            response = requests.post(url, headers=headers, data=payload, timeout=30,
                                     proxies=tool_requests_proxies(settings, url, use_proxy))
            if response.status_code == 200:
                result_data = response.json()
                
                # 解析新版API返回格式
                formatted_results = []
                search_results = result_data.get('data', {}).get('webPages', {}).get('value', [])
                
                for item in search_results:
                    # 构建更丰富的结果信息
                    formatted_item = {
                        'title': item.get('name', '无标题'),
                        'link': item.get('url', ''),
                        'displayUrl': item.get('displayUrl', ''),
                        'snippet': item.get('snippet', '无内容摘要'),
                        'siteName': item.get('siteName', '未知来源'),
                    }
                    # 自动生成简洁的来源名称
                    if not formatted_item['siteName']:
                        formatted_item['siteName'] = formatted_item['displayUrl'].split('//')[-1].split('/')[0]
                    formatted_results.append(formatted_item)
                
                return json.dumps(formatted_results, indent=2, ensure_ascii=False)
            else:
                return f"[Error] Request failed (status {response.status_code}): {response.text[:200]}. Retry with a shorter query or try another search tool."
        except Exception as e:
            logging.getLogger("app").info(f"博查得搜索错误: {str(e)}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"异步执行错误: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

bochaai_tool = {
    "type": "function",
    "function": {
        "name": "bochaai_search",
        "description": "通过博查得智能搜索API获取网络信息，支持深度语义理解。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的自然语言查询语句，支持复杂语义和长句（示例：阿里巴巴最新财报要点）",
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                }
            },
            "required": ["query"],
        },
    }
}

async def Tavily_search(query):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['tavily_max_results'] or 10
        try:
            api_key = settings['webSearch'].get('tavily_api_key', "")
            client = TavilyClient(api_key)
            response = client.search(
                query=query,
                max_results=max_results
            )
            return json.dumps(response, indent=2, ensure_ascii=False)
        except Exception as e:
            logging.getLogger("app").info(f"Tavily search error: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

tavily_tool = {
    "type": "function",
    "function": {
        "name": "Tavily_search",
        "description": "通过Tavily专业搜索API获取高质量的网络信息，特别适合获取实时数据和专业分析。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句",
                }
            },
            "required": ["query"],
        },
    },
}

from langchain_community.utilities import BingSearchAPIWrapper

async def Bing_search(query):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['bing_max_results'] or 10
        try:
            api_key = settings['webSearch'].get('bing_api_key', "")
            bing_search_url = settings['webSearch'].get('bing_search_url', "")
            client = BingSearchAPIWrapper(bing_subscription_key=api_key,bing_search_url=bing_search_url)
            response = client.results(query=query,num_results=max_results)
            return json.dumps(response, indent=2, ensure_ascii=False)
        except Exception as e:
            logging.getLogger("app").info(f"Bing search error: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."


bing_tool = {
    "type": "function",
    "function": {
        "name": "Bing_search",
        "description": "通过Bing搜索API获取网络信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句",
                }
            },
            "required": ["query"],
        },
    }
}

from langchain_google_community import GoogleSearchAPIWrapper

async def Google_search(query):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['google_max_results'] or 10
        try:
            api_key = settings['webSearch'].get('google_api_key', "")
            google_cse_id = settings['webSearch'].get('google_cse_id', "")
            client = GoogleSearchAPIWrapper(google_api_key=api_key,google_cse_id=google_cse_id)
            response = client.results(query=query,num_results=max_results)
            return json.dumps(response, indent=2, ensure_ascii=False)
        except Exception as e:
            logging.getLogger("app").info(f"Google search error: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."


google_tool = {
    "type": "function",
    "function": {
        "name": "Google_search",
        "description": "通过Google搜索API获取网络信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句",
                }
            },
            "required": ["query"],
        }
    }
}

from langchain_community.tools import BraveSearch

async def Brave_search(query):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['brave_max_results'] or 10
        try:
            api_key = settings['webSearch'].get('brave_api_key', "")
            client = BraveSearch.from_api_key(api_key=api_key, search_kwargs={"count": max_results})
            response = client.run(query)
            return response
        except Exception as e:
            logging.getLogger("app").info(f"Brave search error: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."
    
brave_tool = {
    "type": "function",
    "function": {
        "name": "Brave_search",
        "description": "通过Brave搜索API获取网络信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句",
                }
            },
            "required": ["query"],
        },
    }
}

from langchain_exa import ExaSearchResults
async def Exa_search(query):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['exa_max_results'] or 10
        try:
            api_key = settings['webSearch'].get('exa_api_key', "")
            client = ExaSearchResults(exa_api_key=api_key)
            response = client._run(
                query=query,
                num_results=max_results,
            )
            # 判断repose的类型
            if type(response) == list or type(response) == dict:
                return json.dumps(response, indent=2, ensure_ascii=False)
            elif type(response) == str:
                return response
        except Exception as e:
            logging.getLogger("app").info(f"Exa search error: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

exa_tool = {
    "type": "function", 
    "function": {
        "name": "Exa_search",
        "description": "通过Exa搜索API获取网络信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句",
                }
            },
            "required": ["query"],
            }
    }
}

from langchain_community.utilities import GoogleSerperAPIWrapper

async def Serper_search(query):
    settings = await load_settings()
    def sync_search():
        max_results = settings['webSearch']['serper_max_results'] or 10
        try:
            api_key = settings['webSearch'].get('serper_api_key', "")
            client = GoogleSerperAPIWrapper(serper_api_key=api_key,k=max_results)
            response = client.results(query)
            return json.dumps(response, indent=2, ensure_ascii=False)
        except Exception as e:
            logging.getLogger("app").info(f"Serper search error: {e}")
            return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return "[Error] This search/fetch attempt failed (details in the server log). It did NOT run successfully - retry with a shorter keyword query, or try another search/fetch tool. An empty response here is NOT evidence that no information exists."
    
serper_tool = {
    "type": "function",
    "function": {
        "name": "Serper_search",
        "description": "通过Serper搜索API获取网络信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句",
                }
            },
            "required": ["query"],
        },
    }
}

async def jina_crawler(original_url, use_proxy: bool = False):
    settings = await load_settings()
    def sync_crawler():
        detail_url = "https://r.jina.ai/"
        url = f"{detail_url}{original_url}"
        try:
            jina_api_key = settings['webSearch'].get('jina_api_key', "")
            _ua = http_ua(settings, "")
            if jina_api_key:
                headers = {
                    'Authorization': f'Bearer {jina_api_key}',
                }
                if _ua:
                    headers['User-Agent'] = _ua
                response = requests.get(url, headers=headers,
                                        proxies=tool_requests_proxies(settings, url, use_proxy))
            else:
                response = requests.get(url, headers=({"User-Agent": _ua} if _ua else None),
                                        proxies=tool_requests_proxies(settings, url, use_proxy))
            if response.status_code == 200:
                return response.text
            else:
                return f"[Fetch failed] Could not fetch {original_url} (status {response.status_code}). The page may be blocked or moved - try another source or fetcher; do not retry the identical URL."
        except requests.RequestException as e:
            return f"[Fetch failed] Could not fetch {original_url}: {e}. A local crawler service being unreachable is not your task failing - fall back to another fetcher/source."

    try:
        if not await check_robots_txt(original_url):
            raise PermissionError(f"[Blocked] robots.txt forbids crawling this URL. Pick a different source; do not retry this URL.")
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_crawler)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return str(e)

jina_crawler_tool = {
    "type": "function",
    "function": {
        "name": "jina_crawler",
        "description": "通过Jina AI的网页爬取API获取指定URL的网页内容。指定URL可以为其他搜索引擎搜索出来的网页链接，也可以是用户给出的网站链接。但不要将本机地址或内网地址开头的URL作为参数传入，因为jina将无法访问到这些URL。",
        "parameters": {
            "type": "object",
            "properties": {
                "original_url": {
                    "type": "string",
                    "description": "需要爬取的原始URL地址。",
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                },
            },
            "required": ["original_url"],
        },
    },
}

class Crawl4AiTester:
    def __init__(self, base_url: str = "http://localhost:11235"):
        self.base_url = base_url

    def submit_and_wait(self, request_data: dict,headers: dict = None, timeout: int = 300) -> dict:
        # Submit crawl job
        response = requests.post(f"{self.base_url}/crawl", json=request_data,headers=headers)
        task_id = response.json()["task_id"]
        logging.getLogger("app").info(f"Task ID: {task_id}")

        # Poll for result
        start_time = time.time()
        while True:
            if time.time() - start_time > timeout:
                raise TimeoutError(f"Task {task_id} timeout")

            result = requests.get(f"{self.base_url}/task/{task_id}",headers=headers)
            status = result.json()

            if status["status"] == "completed":
                return status

            time.sleep(2)

async def Crawl4Ai_search(original_url):
    settings = await load_settings()
    def sync_search():
        try:
            tester = Crawl4AiTester()
            api_key = settings['webSearch'].get('Crawl4Ai_api_key', "test_api_code")
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
            request = {
                "urls": original_url,
                "priority": 10
            }
            result = tester.submit_and_wait(request, headers=headers)
            return result['result']['markdown']
        except Exception as e:
            return f"[Fetch failed] Could not fetch {original_url}: {e}. A local crawler service being unreachable is not your task failing - fall back to another fetcher/source."

    try:
        if not await check_robots_txt(original_url):
            raise PermissionError(f"[Blocked] robots.txt forbids crawling this URL. Pick a different source; do not retry this URL.")
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return str(e)

Crawl4Ai_tool = {
    "type": "function",
    "function": {
        "name": "Crawl4Ai_search",
        "description": "通过Crawl4Ai服务爬取指定URL的网页内容，返回Markdown格式的文本。",
        "parameters": {
            "type": "object",
            "properties": {
                "original_url": {
                    "type": "string",
                    "description": "需要爬取的目标URL地址。",
                }
            },
            "required": ["original_url"],
        },
    },
}

from typing import Optional, Dict, Any

# ============== 2. Firecrawl ==============

class FirecrawlClient:
    """
    Firecrawl API 客户端
    支持官方API和自部署实例
    """
    
    def __init__(self, base_url: str, api_key: Optional[str] = None):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.headers = {
            'Content-Type': 'application/json',
        }
        if api_key:
            self.headers['Authorization'] = f'Bearer {api_key}'
    
    def _get_api_path(self, endpoint: str) -> str:
        """根据基础URL自动判断API版本路径"""
        if '/v2/' in self.base_url:
            # 官方API v2
            return f"{self.base_url}/{endpoint}"
        elif '/v1/' in self.base_url:
            # 自部署通常是v1
            return f"{self.base_url}/{endpoint}"
        else:
            # 默认追加路径
            return f"{self.base_url}/{endpoint}"
    
    def scrape(self, url: str, formats: list = None, **kwargs) -> Dict[str, Any]:
        """
        单页面抓取 (Scrape)
        """
        formats = formats or ["markdown"]
        endpoint = self._get_api_path("scrape")
        
        payload = {
            "url": url,
            "formats": formats,
            **kwargs
        }
        
        response = requests.post(
            endpoint,
            headers=self.headers,
            json=payload,
            timeout=60
        )
        response.raise_for_status()
        return response.json()
    
    def crawl(self, url: str, limit: int = 10, **kwargs) -> str:
        """
        整站爬取 (Crawl) - 异步作业，需要轮询
        """
        # 提交爬取任务
        submit_endpoint = self._get_api_path("crawl")
        payload = {
            "url": url,
            "limit": limit,
            **kwargs
        }
        
        submit_resp = requests.post(
            submit_endpoint,
            headers=self.headers,
            json=payload,
            timeout=30
        )
        submit_resp.raise_for_status()
        job_data = submit_resp.json()
        
        if not job_data.get("success"):
            raise Exception(f"Failed to submit crawl job: {job_data}")
        
        job_id = job_data.get("id")
        check_url = job_data.get("url") or f"{self.base_url}/crawl/{job_id}"
        
        # 轮询等待完成
        max_wait = 300  # 5分钟超时
        interval = 2
        start_time = time.time()
        
        while time.time() - start_time < max_wait:
            status_resp = requests.get(
                check_url,
                headers=self.headers,
                timeout=30
            )
            status_resp.raise_for_status()
            status_data = status_resp.json()
            
            if status_data.get("status") == "completed":
                return status_data
            elif status_data.get("status") == "failed":
                raise Exception(f"Crawl job failed: {status_data.get('error', 'Unknown error')}")
            
            time.sleep(interval)
        
        raise TimeoutError(f"Crawl job {job_id} timeout after {max_wait}s")
    
    def search(self, query: str, limit: int = 5, scrape_options: dict = None) -> Dict[str, Any]:
        """
        搜索 (Search)
        """
        endpoint = self._get_api_path("search")
        
        payload = {
            "query": query,
            "limit": limit
        }
        if scrape_options:
            payload["scrapeOptions"] = scrape_options
        
        response = requests.post(
            endpoint,
            headers=self.headers,
            json=payload,
            timeout=60
        )
        response.raise_for_status()
        return response.json()
    
    def map(self, url: str, search: str = None) -> Dict[str, Any]:
        """
        网站地图 (Map)
        """
        endpoint = self._get_api_path("map")
        
        payload = {"url": url}
        if search:
            payload["search"] = search
        
        response = requests.post(
            endpoint,
            headers=self.headers,
            json=payload,
            timeout=60
        )
        response.raise_for_status()
        return response.json()


async def firecrawl_search(original_url: str, query: str = None) -> str:
    """
    Firecrawl 主函数
    支持多种模式：scrape(单页), crawl(整站), search(搜索), map(地图)
    """
    settings = await load_settings()
    
    def sync_crawler():
        try:
            # 获取配置
            base_url = settings['webSearch'].get('firecrawl_url', 'https://api.firecrawl.dev/v2')
            api_key = settings['webSearch'].get('firecrawl_api_key', '')
            mode = settings['webSearch'].get('firecrawl_mode', 'scrape')
            
            # 初始化客户端
            client = FirecrawlClient(base_url, api_key)
            
            # 根据模式执行不同操作
            if mode == 'scrape':
                # 单页抓取
                result = client.scrape(
                    original_url,
                    formats=["markdown", "html"],
                    onlyMainContent=True  # 只获取主要内容
                )
                
                if result.get("success") and result.get("data"):
                    data = result["data"]
                    markdown = data.get("markdown", "")
                    metadata = data.get("metadata", {})
                    title = metadata.get("title", "未命名页面")
                    
                    return f"# {title}\n\n{markdown}"
                else:
                    return f"Firecrawl抓取失败：{result.get('error', '未知错误')}"
            
            elif mode == 'crawl':
                # 整站爬取
                result = client.crawl(
                    original_url,
                    limit=10,  # 限制页面数避免过长
                    scrapeOptions={
                        "formats": ["markdown"],
                        "onlyMainContent": True
                    }
                )
                
                if result.get("status") == "completed":
                    pages = result.get("data", [])
                    total = result.get("total", 0)
                    
                    content_parts = [f"# 站点爬取结果\n\n共获取 {total} 个页面：\n"]
                    
                    for i, page in enumerate(pages[:5], 1):  # 最多显示5页
                        md = page.get("markdown", "")
                        meta = page.get("metadata", {})
                        title = meta.get("title", f"页面{i}")
                        url = meta.get("sourceURL", original_url)
                        
                        content_parts.append(f"\n## {title}\n{md[:2000]}...\n[来源]({url})")
                    
                    return "\n".join(content_parts)
                else:
                    return f"Firecrawl爬取失败：{result.get('error', '未知错误')}"
            
            elif mode == 'search':
                # 搜索模式 - 当传入的是查询词而非URL时
                search_query = query or original_url  # 如果没有单独提供query，将URL作为查询词
                result = client.search(
                    search_query,
                    limit=5,
                    scrape_options={"formats": ["markdown"]}
                )
                
                if result.get("success") and result.get("data"):
                    items = result["data"]
                    content_parts = [f"# 搜索结果: {search_query}\n"]
                    
                    for i, item in enumerate(items, 1):
                        title = item.get("title", "无标题")
                        url = item.get("url", "")
                        desc = item.get("description", "")
                        markdown = item.get("markdown", "")
                        
                        content_parts.append(f"\n## {i}. {title}\n{desc}\n")
                        if markdown:
                            content_parts.append(f"{markdown[:1500]}...")
                        content_parts.append(f"[来源]({url})")
                    
                    return "\n".join(content_parts)
                else:
                    return f"Firecrawl搜索失败：{result.get('error', '未知错误')}"
            
            elif mode == 'map':
                # 网站地图模式
                result = client.map(original_url)
                
                if result.get("success") and result.get("links"):
                    links = result["links"]
                    content_parts = [f"# 网站地图: {original_url}\n\n发现 {len(links)} 个链接：\n"]
                    
                    for link in links[:20]:  # 限制显示数量
                        title = link.get("title", "无标题")
                        url = link.get("url", "")
                        desc = link.get("description", "")
                        content_parts.append(f"- [{title}]({url}) - {desc}")
                    
                    return "\n".join(content_parts)
                else:
                    return f"Firecrawl地图生成失败：{result.get('error', '未知错误')}"
            
            else:
                return f"未知的Firecrawl模式: {mode}"
                
        except requests.RequestException as e:
            return f"Firecrawl请求失败：{str(e)}"
        except Exception as e:
            return f"Firecrawl处理失败：{str(e)}"

    try:
        # Firecrawl自部署版本通常不需要检查robots.txt（由服务内部处理）
        # 但官方API版本建议保留检查
        settings = await load_settings()
        base_url = settings['webSearch'].get('firecrawl_url', '')
        
        # 如果是官方API，检查robots.txt
        if 'api.firecrawl.dev' in base_url:
            if not await check_robots_txt(original_url):
                raise PermissionError(f"[Blocked] robots.txt forbids crawling this URL. Pick a different source; do not retry this URL.")
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_crawler)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error: {e}")
        return str(e)


firecrawl_tool = {
    "type": "function",
    "function": {
        "name": "firecrawl_search",
        "description": "通过Firecrawl服务获取网页内容。支持单页抓取、整站爬取、搜索和网站地图模式。可以处理JavaScript渲染的页面，返回结构化的Markdown内容。",
        "parameters": {
            "type": "object",
            "properties": {
                "original_url": {
                    "type": "string",
                    "description": "需要处理的URL地址或搜索查询词（当模式为search时）。",
                },
                "query": {
                    "type": "string",
                    "description": "可选，当使用search模式时的具体搜索词。如果不提供，将使用original_url作为查询词。",
                }
            },
            "required": ["original_url"],
        },
    },
}

from bs4 import BeautifulSoup
import re

async def simple_fetch(url, focus="", context=0, use_proxy: bool = False):
    """
    改进的网页抓取工具，返回结构化的清洗后内容
    支持抓取内网和外网页面
    focus: 关键词聚焦（字面匹配）——命中时只返回 ±context 行的命中块（带位置定位），免全文；
    超长且无 focus 时自动附 heading 目录帮助判断精读方向。
    """
    from py.net_guard import url_public_ok
    from py.proxy_util import is_literal_ip
    settings = await load_settings()
    _px = tool_egress(settings, use_proxy)
    # S85-D4：代理链激活时域名解析发生在代理端，本地 getaddrinfo 预判定
    # （fake-ip/污染）不可信 → 域名跳过，字面 IP 仍检。
    if not (_px and not is_literal_ip(urlparse(url).hostname)) \
            and not url_public_ok(url, allow_loopback=True):
        return None, "[Fetch blocked] 私网/保留地址目标已被 SSRF 防护拒绝，请改用公网地址或本机地址。"

    def sync_fetch():
        try:
            headers = {
                'User-Agent': http_ua(settings, 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
            }
            # 内网/本机服务多为自签证书，跳过 TLS 校验；公网保持完整校验
            verify_tls = not is_private_ip(urlparse(url).hostname)
            response = requests.get(url, headers=headers, timeout=30, verify=verify_tls,
                                    proxies=tool_requests_proxies(settings, url, use_proxy))
            if response.status_code == 200:
                return response.text
            else:
                return None, f"[Fetch failed] Could not fetch {url} (status {response.status_code}). Try another source or fetcher; do not retry the identical URL."
        except requests.RequestException as e:
            return None, f"[Fetch failed] Could not fetch {url}: {e}. Try another source or fetcher; do not retry the identical URL."
    
    def clean_and_extract(html_content):
        """提取并清洗HTML内容，返回结构化数据"""
        if not html_content:
            return None
        
        soup = BeautifulSoup(html_content, 'html.parser')
        
        # 移除不需要的标签
        for tag in soup(['script', 'style', 'nav', 'footer', 'header', 'aside', 'iframe', 'noscript']):
            tag.decompose()
        
        structured_content = {
            'title': '',
            'sections': []
        }
        
        # 提取页面标题
        title_tag = soup.find('title')
        if title_tag:
            structured_content['title'] = title_tag.get_text().strip()
        
        # 提取主要内容区域（优先查找main, article, 或id/class包含content的div）
        main_content = soup.find('main') or soup.find('article') or \
                      soup.find('div', {'id': re.compile(r'content|main', re.I)}) or \
                      soup.find('div', {'class': re.compile(r'content|main|article', re.I)}) or \
                      soup.body or soup
        
        # 提取所有标题和段落
        for element in main_content.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p']):
            text = element.get_text(separator=' ', strip=True)
            
            # 清洗文本：移除多余空白
            text = re.sub(r'\s+', ' ', text).strip()
            
            # 过滤掉过短的内容（可能是噪音）
            if len(text) < 3:
                continue
            
            if element.name.startswith('h'):
                # 标题
                level = int(element.name[1])
                structured_content['sections'].append({
                    'type': 'heading',
                    'level': level,
                    'content': text
                })
            else:
                # 段落
                structured_content['sections'].append({
                    'type': 'paragraph',
                    'content': text
                })
        
        return structured_content
    
    try:
        # 检查 robots.txt 合规性
        if not await check_robots_txt(url):
            return {
                'error': 'PermissionError',
                'message': '[Blocked] robots.txt forbids crawling this URL. Pick a different source; do not retry this URL.'
            }
        
        loop = asyncio.get_event_loop()
        html_content = await loop.run_in_executor(None, sync_fetch)
        
        if isinstance(html_content, tuple):
            # 返回的是错误信息
            return {
                'error': 'FetchError',
                'message': html_content[1]
            }
        
        # 清洗并提取结构化内容
        structured_data = clean_and_extract(html_content)
        
        if not structured_data or not structured_data['sections']:
            return {
                'error': 'ParseError',
                'message': 'No static text could be extracted (the page may be JavaScript-rendered). Try a crawler-based fetch tool for this URL; do not retry this tool unchanged.'
            }

        # S250: focus 聚焦——命中即返回命中块替代全文；零命中降级全文+note
        focus_s = str(focus or "").strip()
        if focus_s:
            from py.text_focus import focus_blocks
            parts = [structured_data.get('title') or '']
            for sec in structured_data['sections']:
                if sec.get('type') == 'heading':
                    parts.append('#' * int(sec.get('level') or 1) + ' ' + sec.get('content', ''))
                else:
                    parts.append(sec.get('content', ''))
            full_text = '\n\n'.join(p for p in parts if p)
            blocks, total = focus_blocks(full_text, focus_s, int(context or 0) or 6)
            if total:
                return {
                    'url': url, 'focus': focus_s, 'match_lines': total,
                    'total_chars': len(full_text),
                    'note': 'focus 命中块已替代全文；如需其它段落可换 focus 或省略取全文',
                    'matches': blocks,
                }
            structured_data['focus_note'] = (
                f"focus '{focus_s}' 未在提取文本({len(full_text)} chars)中找到——以下为全文；"
                "注意本页是静态抽取，JS 渲染内容可能缺失（可试 web_render）")
        elif len(structured_data['sections']) > 40:
            toc = [('#' * int(s.get('level') or 1) + ' ' + s['content'])
                   for s in structured_data['sections'] if s.get('type') == 'heading'
                   and int(s.get('level') or 1) <= 3][:15]
            if toc:
                structured_data['toc'] = ('\n'.join(toc) +
                    f"\n[共 {len(structured_data['sections'])} 段，输出可能被截断] 用 focus=关键词 可直接抽取命中段落，"
                    "或根据本目录判断是否需要精读全文")

        return structured_data
        
    except Exception as e:
        return {
            'error': 'UnexpectedError',
            'message': str(e)
        }


# OpenAI function 定义
simple_fetch_tool = {
    "type": "function",
    "function": {
        "name": "simple_fetch",
        "description": ("抓取指定URL的网页内容（静态抽取，不执行JS）。支持内网和外网地址。"
                        "目标是大页面里的特定信息时传 focus=关键词：命中则只返回 ±context 行命中块（带 @全文x%/行号 定位），"
                        "一步到位免全文截断；未命中会明确告知并回退全文。页面靠 JS 渲染时改用 web_render。"),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "需要抓取的URL地址。",
                },
                "focus": {
                    "type": "string",
                    "description": "聚焦关键词（字面匹配，大小写不敏感）。命中时返回聚焦块替代全文。",
                },
                "context": {
                    "type": "integer",
                    "description": "focus 命中块上下各多少行（0-30，默认 6）。",
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                },
            },
            "required": ["url"],
        },
    },
}

async def markdown_new(original_url, use_proxy: bool = False):
    """
    通过 markdown.new 服务将网页转换为 Markdown 格式
    """
    settings = await load_settings()

    def sync_crawler():
        # 拼接 markdown.new 的服务地址
        detail_url = "https://markdown.new/"
        url = f"{detail_url}{original_url}"
        
        try:
            # 添加一个基础的 User-Agent 防屏蔽
            headers = {
                'User-Agent': http_ua(settings, 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
            }
            
            # 发起请求
            response = requests.get(url, headers=headers, timeout=30,
                                    proxies=tool_requests_proxies(settings, url, use_proxy))
            
            if response.status_code == 200:
                # markdown.new 默认直接返回纯文本的 markdown 内容
                return response.text
            else:
                return f"[Fetch failed] Could not fetch {original_url} (status {response.status_code}). The page may be blocked or moved - try another source or fetcher; do not retry the identical URL."
                
        except requests.RequestException as e:
            return f"[Fetch failed] Could not fetch {original_url}: {e}. A local crawler service being unreachable is not your task failing - fall back to another fetcher/source."

    try:
        # 检查 robots.txt 合规性（保持与你原有逻辑一致）
        if not await check_robots_txt(original_url):
            raise PermissionError(f"[Blocked] robots.txt forbids crawling this URL. Pick a different source; do not retry this URL.")
            
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_crawler)
    except Exception as e:
        logging.getLogger("app").info(f"Async execution error in markdown_new: {e}")
        return str(e)
    
markdown_new_tool = {
    "type": "function",
    "function": {
        "name": "markdown_new",
        "description": "通过 markdown.new 服务获取指定URL的网页内容，并自动转换为结构化的 Markdown 文本。此工具非常轻量高效，适用于外网链接。请勿传入本机地址或内网地址（会无法访问）。",
        "parameters": {
            "type": "object",
            "properties": {
                "original_url": {
                    "type": "string",
                    "description": "需要爬取的原始URL地址。必须是完整的 http 或 https 开头的网址。",
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                },
            },
            "required": ["original_url"],
        },
    },
}

# ========== You.com Search ==========

async def youcom_search(query, use_proxy: bool = False):
    """
    You.com 搜索，支持免费层级（MCP，100次/天）和付费层级（REST API，消耗 API Key 额度）。
    通过 webSearch.youcom_tier 设置切换：'free'（默认）或 'api_key'。
    """
    settings = await load_settings()
    tier = settings['webSearch'].get('youcom_tier', 'free')

    if tier == 'free':
        return await _youcom_search_free(query, use_proxy)
    else:
        return await _youcom_search_api(query, use_proxy)


async def _youcom_search_free(query, use_proxy: bool = False):
    """
    免费层级：通过 You.com MCP 端点请求，无需 API Key，每天 100 次额度。
    端点: https://api.you.com/mcp?profile=free
    MCP Streamable HTTP 协议：先 initialize 获取 Session ID，再 tools/call 调用 you-search。
    """
    settings = await load_settings()
    max_results = settings['webSearch'].get('youcom_max_results', 10)
    base_url = "https://api.you.com/mcp?profile=free"

    # S424：出口走 agent 工具代理挡位（默认直连，use_proxy 单次走代理）
    proxies = tool_requests_proxies(settings, base_url, use_proxy)

    def sync_mcp():
        try:
            # Step 1: Initialize MCP session
            # 必须同时 Accept application/json 和 text/event-stream（MCP Streamable HTTP 规范）
            init_resp = requests.post(
                base_url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "super-agent-party", "version": "1.0.0"}
                    }
                },
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream"
                },
                proxies=proxies,
                timeout=15
            )
            if init_resp.status_code != 200:
                return f"You.com MCP 初始化失败 (HTTP {init_resp.status_code}): {init_resp.text[:300]}"

            session_id = init_resp.headers.get("Mcp-Session-Id", "")

            # Step 2: Call you-search
            req_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream"
            }
            if session_id:
                req_headers["Mcp-Session-Id"] = session_id

            search_resp = requests.post(
                base_url,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "you-search",
                        "arguments": {
                            "query": query,
                            "count": max_results
                        }
                    }
                },
                headers=req_headers,
                proxies=proxies,
                timeout=30
            )

            if search_resp.status_code == 429:
                return "You.com 免费层级每日 100 次搜索额度已用完。请在设置中将 youcom_tier 切换为 'api_key' 并配置 API Key 即可继续使用（$5/千次，新账号赠送 $100 额度）。"

            if search_resp.status_code != 200:
                return f"You.com MCP 搜索失败 (HTTP {search_resp.status_code}): {search_resp.text[:300]}"

            result_data = search_resp.json()

            # 解析 structuredContent（优先）或 content text
            structured = result_data.get("result", {}).get("structuredContent", {}).get("results", {})
            if structured:
                formatted_results = []
                web_results = structured.get("web", [])
                for item in web_results:
                    formatted_results.append({
                        'title': item.get('title', '无标题'),
                        'link': item.get('url', ''),
                        'displayUrl': item.get('url', ''),
                        'snippet': item.get('description', '') or (item.get('snippets', [''])[0] if item.get('snippets') else '无内容摘要'),
                        'siteName': item.get('title', '未知来源'),
                    })
                return json.dumps(formatted_results, indent=2, ensure_ascii=False)

            # 回退：从 content text 中提取
            content = result_data.get("result", {}).get("content", [])
            text_parts = []
            for item in content:
                if item.get("type") == "text":
                    text_parts.append(item.get("text", ""))
            if text_parts:
                return "\n\n".join(text_parts)

            return "No results found."

        except Exception as e:
            return f"You.com MCP 搜索异常: {str(e)}"

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_mcp)
    except Exception as e:
        logging.getLogger("app").error(f"异步执行错误: {e}")
        return ""


async def _youcom_search_api(query, use_proxy: bool = False):
    """
    付费层级：通过 You.com REST API 请求，需要 API Key。
    API文档: https://you.com/specs/openapi_search_v1.yaml
    """
    settings = await load_settings()

    # S424：出口走 agent 工具代理挡位（默认直连，use_proxy 单次走代理）
    proxies = tool_requests_proxies(settings, "https://ydc-index.io/v1/search", use_proxy)

    def sync_search():
        max_results = settings['webSearch'].get('youcom_max_results', 10)
        api_key = settings['webSearch'].get('youcom_api_key', "")

        if not api_key:
            return "You.com API key 未配置，请在设置中填写 YDC_API_KEY"

        url = "https://ydc-index.io/v1/search"
        headers = {
            'X-API-Key': api_key,
            'Content-Type': 'application/json'
        }
        payload = json.dumps({
            "query": query,
            "count": max_results
        })

        try:
            response = requests.post(url, headers=headers, data=payload, proxies=proxies, timeout=30)
            if response.status_code == 200:
                result_data = response.json()

                formatted_results = []
                web_results = result_data.get('results', {}).get('web', [])

                for item in web_results:
                    formatted_item = {
                        'title': item.get('title', '无标题'),
                        'link': item.get('url', ''),
                        'displayUrl': item.get('url', ''),
                        'snippet': item.get('description') or (item.get('snippets', [''])[0] if item.get('snippets') else '无内容摘要'),
                        'siteName': item.get('title', '未知来源'),
                    }
                    formatted_results.append(formatted_item)

                return json.dumps(formatted_results, indent=2, ensure_ascii=False)
            elif response.status_code == 401:
                return f"You.com API key无效或已过期，状态码：{response.status_code}"
            elif response.status_code == 403:
                return f"You.com API key缺少所需权限，状态码：{response.status_code}"
            else:
                return f"请求失败，状态码：{response.status_code}，响应内容：{response.text}"
        except Exception as e:
            logging.getLogger("app").error(f"You.com搜索错误: {str(e)}")
            return ""

    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, sync_search)
    except Exception as e:
        logging.getLogger("app").error(f"异步执行错误: {e}")
        return ""


youcom_tool = {
    "type": "function",
    "function": {
        "name": "youcom_search",
        "description": "通过You.com Search API获取网络信息，返回带有摘要和来源的搜索结果。免费层级无需API Key，每天100次；配置API Key后可切换付费层级，无限制。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "需要搜索的关键词或自然语言查询语句。",
                },
                "use_proxy": {
                    "type": "boolean",
                    "description": "true=本次经设置中配置的代理访问；默认 false=直连（仅代理挡位为『配置但不强制』时有意义）",
                },
            },
            "required": ["query"],
        },
    },
}


# ============ S90：统一引擎入口 + 内置浏览器回退 ============
# browser_search/guide 供 server 接线 re-export（web_search_browser 内 CDP
# 均为惰性 import，非 Electron 环境零副作用）。
from py.web_search_browser import (  # noqa: E402
    browser_equiv, browser_search, browser_search_tool, guide_hint,
    search_result_ok)


ENGINE_FUNCS = {
    "duckduckgo": DDGsearch,
    "searxng": searxng,
    "tavily": Tavily_search,
    "bing": Bing_search,
    "google": Google_search,
    "brave": Brave_search,
    "exa": Exa_search,
    "serper": Serper_search,
    "bochaai": bochaai_search,
    "youcom": youcom_search,
    "browser": None,
}


async def websearch_with_fallback(engine, query):
    """web_search 单一入口：配置引擎失败 → 内置浏览器兜底 → 仍败合并文案+引导。"""
    if engine == "browser":
        r = await browser_search(query)
        return r if search_result_ok(r) else r + guide_hint()
    fn = ENGINE_FUNCS.get(engine)
    if fn is None:
        return f"[Error] 未配置的搜索引擎: {engine}{guide_hint()}"
    try:
        result = await fn(query)
    except Exception as e:
        result = f"[Error] {type(e).__name__}: {e}"
    if search_result_ok(result):
        return result
    br = await browser_search(query, engine=browser_equiv(engine))
    if search_result_ok(br):
        return "（经内置浏览器）\n" + br
    return f"{result}\n{br}{guide_hint()}"


def make_engine_with_fallback(engine_key, fn):
    """tool hook 包壳：模型直调的单引擎工具也享受浏览器兜底。"""
    async def _wrapped(query):
        try:
            result = await fn(query)
        except Exception as e:
            result = f"[Error] {type(e).__name__}: {e}"
        if search_result_ok(result):
            return result
        br = await browser_search(query, engine=browser_equiv(engine_key))
        if search_result_ok(br):
            return "（经内置浏览器）\n" + br
        return f"{result}\n{br}{guide_hint()}"
    return _wrapped