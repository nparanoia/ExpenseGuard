"""个人端外发企业上报请求前的 SSRF 防护校验。"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

METADATA_HOSTS = {"metadata.google.internal", "metadata", "169.254.169.254"}


class SSRFError(ValueError):
    """目标 URL 不合法或指向受限内网/元数据地址。"""


def origin_of(url: str) -> str | None:
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    effective_port = port or (443 if scheme == "https" else 80)
    return f"{scheme}://{hostname}:{effective_port}"


def _default_resolver(hostname: str, port: int):
    return socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)


def _check_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_private: bool) -> None:
    if ip_obj.is_link_local:
        raise SSRFError("禁止访问链路本地地址")
    if not allow_private and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise SSRFError("禁止访问内网或保留地址")


def validate_enterprise_url(
    url: str,
    *,
    allow_private: bool = False,
    trusted_origins: set[str] | None = None,
    resolver=None,
) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise SSRFError("请填写企业上报地址")
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise SSRFError("企业上报地址格式不正确") from exc
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise SSRFError("只允许 http 或 https 地址")
    if parsed.username is not None or parsed.password is not None:
        raise SSRFError("企业地址不能包含认证信息")
    hostname = parsed.hostname
    if not hostname:
        raise SSRFError("企业地址缺少主机名")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFError("企业地址端口不正确") from exc
    if port is not None and not (1 <= port <= 65535):
        raise SSRFError("企业地址端口超出范围")
    effective_port = port or (443 if scheme == "https" else 80)
    lower_host = hostname.lower()
    if lower_host in METADATA_HOSTS:
        raise SSRFError("禁止访问云元数据地址")

    ip_literal = None
    try:
        ip_literal = ipaddress.ip_address(hostname.split("%")[0])
    except ValueError:
        ip_literal = None

    origin = f"{scheme}://{lower_host}:{effective_port}"
    is_trusted = origin in (trusted_origins or set())

    if ip_literal is not None:
        _check_ip(ip_literal, allow_private=allow_private or is_trusted)
        return cleaned.rstrip("/")

    if is_trusted or allow_private:
        return cleaned.rstrip("/")

    if lower_host == "localhost" or lower_host.endswith((".localhost", ".local", ".internal")):
        raise SSRFError("禁止访问内网或本地主机名")

    resolve_fn = resolver or _default_resolver
    try:
        infos = resolve_fn(hostname, effective_port)
    except OSError as exc:
        raise SSRFError("目标地址无法解析") from exc
    if not infos:
        raise SSRFError("目标地址无法解析")

    for info in infos:
        sockaddr = info[4]
        raw_ip = sockaddr[0] if isinstance(sockaddr, tuple) else str(sockaddr)
        try:
            resolved_ip = ipaddress.ip_address(raw_ip.split("%")[0])
        except ValueError as exc:
            raise SSRFError("目标地址解析结果异常") from exc
        _check_ip(resolved_ip, allow_private=False)

    return cleaned.rstrip("/")
