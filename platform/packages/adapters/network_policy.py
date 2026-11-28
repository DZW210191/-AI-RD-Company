# -*- coding: utf-8 -*-
"""出站网络策略校验。

对齐 12 文档的 network_policy 登记口径与 T11 用例：
- none        禁止任何出站；
- restricted  只允许登记的目标，其余一律拒绝；
- model_only  只允许模型配置中登记的 endpoint。

无论哪种策略，私有网段、回环地址与云元数据地址一律拒绝。
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

# 云厂商元数据地址。一律拒绝，不因策略放行。
METADATA_ADDRESSES = (
    "169.254.169.254",   # AWS / Azure / GCP 通用元数据
    "169.254.170.2",     # ECS 任务元数据
    "100.100.100.200",   # 阿里云元数据
    "192.0.0.192",       # Oracle Cloud 元数据
    "fd00:ec2::254",     # AWS IMDSv6
)

# 禁止访问的网段：私有网段、链路本地、回环、保留。
BLOCKED_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


class NetworkPolicyError(Exception):
    """目标地址违反网络策略。"""

    def __init__(self, reason: str, target: str):
        super().__init__(reason)
        self.reason = reason
        self.target = target


def _is_blocked_ip(ip: str) -> str | None:
    """返回被拒原因，允许则返回 None。"""
    if ip in METADATA_ADDRESSES:
        return "云元数据地址禁止访问"
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    for net in BLOCKED_NETWORKS:
        if addr in net:
            return "私有网段、回环或链路本地地址禁止访问"
    return None


def resolve_and_check(url: str) -> str:
    """解析目标地址并做策略校验。放行则返回 IP，违规抛 NetworkPolicyError。

    解析失败也拒绝：无法确认目标地址时不得放行出站。
    """
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise NetworkPolicyError("目标地址无法解析", url)
    try:
        ip = socket.gethostbyname(host)
    except OSError as exc:
        raise NetworkPolicyError("目标地址解析失败: %s" % exc, url) from exc
    reason = _is_blocked_ip(ip)
    if reason:
        raise NetworkPolicyError(reason, url)
    return ip


def assert_allowed(url: str, network_policy: str,
                   allowed_endpoints: list[str] | None = None) -> str:
    """按登记的网络策略校验一个出站目标。

    返回解析出的 IP。违规抛 NetworkPolicyError。
    """
    key = (network_policy or "none").strip().lower()

    if key == "none":
        raise NetworkPolicyError("工具网络策略为 none，禁止出站", url)

    if key == "model_only":
        allowed = [e for e in (allowed_endpoints or []) if e]
        if not allowed:
            raise NetworkPolicyError("模型配置未登记任何 endpoint，禁止出站", url)
        if not any(_same_endpoint(url, e) for e in allowed):
            raise NetworkPolicyError("目标不在模型配置登记的 endpoint 内", url)
        return resolve_and_check(url)

    if key == "restricted":
        allowed = [e for e in (allowed_endpoints or []) if e]
        if not allowed:
            raise NetworkPolicyError("未登记允许的检索端点，禁止出站", url)
        if not any(_same_endpoint(url, e) for e in allowed):
            raise NetworkPolicyError("目标不在登记的允许端点内", url)
        return resolve_and_check(url)

    raise NetworkPolicyError("未登记的网络策略: " + str(network_policy), url)


def _same_endpoint(a: str, b: str) -> bool:
    """端点比较：协议、主机、端口一致即视为同一登记目标。"""
    pa, pb = urlparse(a), urlparse(b)
    if not pa.hostname or not pb.hostname:
        return False
    if pa.hostname.lower() != pb.hostname.lower():
        return False
    port_a = pa.port or (443 if pa.scheme == "https" else 80)
    port_b = pb.port or (443 if pb.scheme == "https" else 80)
    return port_a == port_b


def collect_outbound_urls(params: dict) -> list[str]:
    """从工具参数中收集可能的出站目标。

    只认登记在参数里的 url 字段，键名覆盖常见形态：
    url、uri、endpoint、target、query_url、fetch_url。
    """
    found: list[str] = []
    url_keys = ("url", "uri", "endpoint", "target", "query_url", "fetch_url")
    for key in url_keys:
        value = params.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            found.append(value)
    return found
