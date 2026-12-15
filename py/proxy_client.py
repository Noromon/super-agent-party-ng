# -*- coding: utf-8 -*-
"""S387：按目标选路的全局 HTTP 客户端——本机目标永远直连。

事故：配了 socks5 后 global_http_client 单一 transport 把本机引擎请求也塞进
隧道，2MB 多模态请求被代理拖成 ~220s，引擎端呈现「没收到请求」的假死。
语义：_transport=通用出口（S239 热 swap 仍原地写该属性，通道不变）；
_direct_transport=直连池，目标为回环/内网/本机主机名/自定义 proxyBypass
命中时自动选用。依赖 httpx 私有挂点 _transport_for_url（0.28 行为，测试钉）。
"""
import httpx

from py.proxy_util import host_prefers_direct


class ProxiedAsyncClient(httpx.AsyncClient):

    def __init__(self, *args, bypass_items=None, **kwargs):
        kwargs.pop("transport", None)  # transport 由本类接管（swap 写 _transport）
        super().__init__(*args, **kwargs)
        self._direct_transport = httpx.AsyncHTTPTransport()
        self._bypass_items = list(bypass_items or [])

    def _transport_for_url(self, url: httpx.URL):
        try:
            if host_prefers_direct(url.host, self._bypass_items):
                return self._direct_transport
        except Exception:
            pass
        return super()._transport_for_url(url)

    async def aclose(self):
        try:
            await super().aclose()
        finally:
            try:
                await self._direct_transport.aclose()
            except Exception:
                pass
