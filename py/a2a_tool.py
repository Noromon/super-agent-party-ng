import json
from python_a2a import A2AClient

async def get_a2a_tool(settings):
    a2a_agent_list = []
    for a2a_agent_url,a2a_agent_config in settings["a2aServers"].items():
        if a2a_agent_config["enabled"]:
            a2a_agent_list.append({"agent_url": a2a_agent_url, "agent_description": a2a_agent_config["description"], "agent_skills": a2a_agent_config["skills"]})
    if len(a2a_agent_list) > 0:
        a2a_agent_list = json.dumps(a2a_agent_list, ensure_ascii=False, indent=4)
        agent_tool = {
            "type": "function",
            "function": {
                "name": "a2a_tool_call",
                "description": f"参考A2A智能体中的配置信息调用指定A2A服务，返回结果。当前可用的A2A服务器有：{a2a_agent_list}",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "agent_url": {
                            "type": "string",
                            "description": "需要调用的A2A智能体URL",
                        },
                        "query": {
                            "type": "string",
                            "description": "需要向A2A智能体发送的问题",
                        }
                    },
                    "required": ["agent_url", "query"]
                }
            }
        }
        return agent_tool
    else:
        return None

async def a2a_tool_call(agent_url, query):
    # S394b(V9)：agent_url 必须是 settings.a2aServers 中已启用条目——此前模型
    # 可自由填任意 host:port=服务端直连 SSRF/内网打洞/任意端口探测。
    try:
        from py.srv_ref import srv as _srv
        servers = ((_srv().settings or {}).get("a2aServers") or {})
    except Exception:
        servers = {}
    cfg = servers.get(str(agent_url or ""))
    if not (isinstance(cfg, dict) and cfg.get("enabled")):
        return ("⚠️ agent_url 不在已启用的 A2A 服务器配置内，已拒绝调用。"
                "请从本工具描述列出的可用服务器中选择。")
    client = A2AClient(agent_url)
    response = client.ask(query)
    return response
