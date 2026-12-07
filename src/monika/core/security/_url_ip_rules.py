"""Pure stdlib URL scheme, hostname, and private/reserved IP validation helpers (no aiohttp dependency)."""

from __future__ import annotations

import ipaddress
import logging
import socket

logger = logging.getLogger("monika.core.security.url_ip_rules")

BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # Carrier-grade NAT
    ipaddress.ip_network("127.0.0.0/8"),  # Loopback
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local & Cloud Metadata
    ipaddress.ip_network("172.16.0.0/12"),  # Private
    ipaddress.ip_network("192.0.0.0/24"),  # IETF Protocol Assignments
    ipaddress.ip_network("192.0.2.0/24"),  # Documentation TEST-NET-1
    ipaddress.ip_network("192.168.0.0/16"),  # Private
    ipaddress.ip_network("198.18.0.0/15"),  # Benchmarking
    ipaddress.ip_network("198.51.100.0/24"),  # Documentation TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),  # Documentation TEST-NET-3
    ipaddress.ip_network("224.0.0.0/4"),  # Multicast
    ipaddress.ip_network("240.0.0.0/4"),  # Reserved
    ipaddress.ip_network("255.255.255.255/32"),  # Broadcast
    # IPv6
    ipaddress.ip_network("::1/128"),  # IPv6 Loopback
    ipaddress.ip_network("::/128"),  # Unspecified
    ipaddress.ip_network("fc00::/7"),  # Unique Local Address (ULA)
    ipaddress.ip_network("fe80::/10"),  # Link-local unicast
]

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "instance-data",
}

SAFE_SCHEMES = {"http", "https"}
ALLOWED_DEFAULT_PORTS = {80, 443, 8080, 8443}


def canonicalize_ip_or_host(host_str: str) -> str:
    """
    Canonicalizes non-standard IP representations (integer decimal, hex, octal, shorthand)
    into standard dotted-decimal or IPv6 format to defeat SSRF obfuscation bypasses.
    """
    s = host_str.strip().rstrip(".").lower()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]

    if s.isdigit():
        try:
            num = int(s)
            if 0 <= num <= 0xFFFFFFFF:
                return str(ipaddress.IPv4Address(num))
        except ValueError, ipaddress.AddressValueError:
            logger.debug("Ignored decimal IP parse failure for %r", s)

    if s.startswith("0x"):
        try:
            num = int(s, 16)
            if 0 <= num <= 0xFFFFFFFF:
                return str(ipaddress.IPv4Address(num))
        except ValueError, ipaddress.AddressValueError:
            logger.debug("Ignored hex IP parse failure for %r", s)

    try:
        packed = socket.inet_aton(s)
        if all(part.strip().isalnum() for part in s.split(".")):
            return socket.inet_ntoa(packed)
    except OSError, ValueError:
        logger.debug("Ignored inet_aton parse failure for %r", s)

    return s


def is_ip_private_or_reserved(ip_str: str) -> bool:
    """Checks whether an IP address belongs to private, loopback, link-local, or mapped ranges."""
    canonical = canonicalize_ip_or_host(ip_str)
    try:
        ip = ipaddress.ip_address(canonical)
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None and is_ip_private_or_reserved(str(ip.ipv4_mapped)):
                return True
            if ip.sixtofour is not None and is_ip_private_or_reserved(str(ip.sixtofour)):
                return True
            if ip.teredo is not None:
                client_ip, server_ip = ip.teredo
                if is_ip_private_or_reserved(str(client_ip)) or is_ip_private_or_reserved(str(server_ip)):
                    return True
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return True
        for net in BLOCKED_NETWORKS:
            if ip in net:
                return True
        return False
    except ValueError:
        return True
