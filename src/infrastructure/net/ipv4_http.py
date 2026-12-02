# src/infrastructure/net/ipv4_http.py
"""出网的请求**只走 IPv4** —— 只换掉"往哪条地址连"这一步，别的都是标准库原来的。

为什么要有这么一个东西：这台机器在教育网里，IPv6 出口只对一部分目的地好使。
拿 `…maas.aliyuncs.com` 那个名字量过，`getaddrinfo` 一次给四条地址，**两条 IPv6 排最前**：

    2408:400a:3e:effb:…            30ms 连得上（真发一次 HTTPS 也答话）
    2408:400a:3e:effd:…            黑洞 —— 包发出去没人回，量到正好 **75.0 秒**才放弃
    47.94.20.201 / 101.201.58.201  各 30ms

`urllib` 是**一条一条按顺序试**，没有浏览器那种 happy eyeballs（浏览器 250ms 没动静
就换下一条）。于是只要第一条偶发没连上，它立刻掉进第二条，白等一整个超时 ——
实测嵌入每批 10 条要等 60 秒，白等的就是这个（卡的是 `[embedding] timeout` 那个数，
75 秒是操作系统自己的上限）。

代价说清楚：哪天碰上**只有 IPv6** 的目的地，这里会直接连不上。现在两个目的地都不是
（四条里两条 IPv4 都 30ms），所以先按最省事的来。要改回去，把 `_create_ipv4_socket`
里的 `AF_INET` 拿掉就行；要两边都能用，那得自己写 happy eyeballs（超时压短、
换了地址就换条路），不是这个模块的事。

出网的适配器（大模型、嵌入）都走这儿；开发侧的离线检查盯着"没有第三处
自己偷偷 urlopen"。
"""

from __future__ import annotations

import http.client
import socket
import urllib.request


def _create_ipv4_socket(
    address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None
):
    """跟 `socket.create_connection` 一模一样，只是**只问 IPv4 的地址**。

    签名照抄那个函数 —— 我们顶掉的就是它。`getaddrinfo` 只要 v4，所以一个名字下
    只有 IPv6 记录时它会直接抛（这正是不走 v6 的意思，别在这儿兜底）。
    """
    host, port = address
    last: OSError | None = None
    for family, socktype, proto, _canon, sockaddr in socket.getaddrinfo(
        host, port, socket.AF_INET, socket.SOCK_STREAM
    ):
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as error:
            last = error
            if sock is not None:
                sock.close()
    if last is not None:
        raise last
    raise OSError(f"这个名字下没有 IPv4 地址：{host}")


class _IPv4HTTPConnection(http.client.HTTPConnection):
    """只换掉"怎么建这个 socket"。

    `http.client` 把 `_create_connection` 存成**实例属性**（标准库那句注释写着是
    为了方便测试替换），所以类上盖不住它，得在 `__init__` 里再盖一次。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _create_ipv4_socket


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """同上。TLS 那一套（证书校验、SNI）全是标准库原来的，一个字没动。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _create_ipv4_socket


class _IPv4HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_IPv4HTTPConnection, req)


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        # `_context` 是 HTTPSHandler 自己在 __init__ 里建的默认 TLS 上下文，
        # 照传就是"跟 urllib 默认一模一样"，没有另起一套证书规矩
        return self.do_open(_IPv4HTTPSConnection, req, context=self._context)


# `build_opener` 见到我们这两个（默认那两个的子类）会把默认的顶掉，所以代理、重定向、
# 错误处理那些还是标准库原装的，只有"建连接"这一步被换了。
_OPENER = urllib.request.build_opener(_IPv4HTTPHandler(), _IPv4HTTPSHandler())


def urlopen(request, *, timeout=None):
    """跟 `urllib.request.urlopen` 用起来一样，只是不碰 IPv6 地址。"""
    return _OPENER.open(request, timeout=timeout)


__all__ = ["urlopen"]
