# -*- coding: utf-8 -*-
"""S394d：内部自调用鉴权单点。

S394a 把 /v1 默认改为要求 Bearer <MACHINE_TOKEN> 后，IM 九渠道/子代理/日记/
停止按钮等 **自家 loopback 自调用**（曾是 api_key="super-secret-key" 假 key 或
裸 HTTP）全部 401。正解=自调用带真凭据：MACHINE_TOKEN 每台安装首启随机生成、
存各自数据目录（auth.ensure_machine_token），实例间互不相同；lifespan 早期
就绪，所有自调用点均为运行期构造。EXTERNAL_TOKEN_FREE=True 时 /v1 豁免，
带不带都通，行为不回归。
"""


def internal_token() -> str:
    """当前进程活的服务端凭据（禁止缓存返回值——构造期读取即可）。"""
    from py import auth
    return auth.MACHINE_TOKEN or auth.SESSION_TOKEN or "internal"


def internal_auth_headers() -> dict:
    """httpx/aiohttp 直连自家 API 时合并进 headers。"""
    return {"Authorization": f"Bearer {internal_token()}"}
