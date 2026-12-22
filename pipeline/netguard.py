"""Keep a shared LinkGuard server from being used to reach private machines (SSRF).

A document can contain any link. On a laptop that is harmless, but on a server inside a company network a link such
as http://10.0.0.5/admin or http://localhost:6379/ would make the server itself open that address and show what it
said. With the guard on, LinkGuard refuses to connect to:

- loopback, private (10/8, 172.16/12, 192.168/16, fc00::/7), link-local, carrier-grade NAT (100.64/10),
  multicast, reserved and unspecified addresses, and IPv4 addresses hidden inside IPv6;
- unless the host is listed in allow_hosts (exact name or a parent domain, for example "intranet.example.com"
  or "example.com") or its address is inside one of allow_cidrs.

The address is checked after DNS, at the moment of connecting, and the connection is made to the very address that
was checked. So a name that resolves to a public address for the check and a private one for the connection
("DNS rebinding") cannot slip through on a direct connection. Every redirect hop is checked the same way.

When an outbound proxy is configured (HTTPS_PROXY), the connection goes to the proxy, so only the name check of each
request applies; the proxy should then be the one that refuses private addresses.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Iterable

import httpcore
import httpx

CGNAT = ipaddress.ip_network("100.64.0.0/10")


class BlockedAddress(Exception):
    pass


def ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip_is_public(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return ip_is_public(ip.sixtofour)
        if ip.teredo is not None:
            return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or getattr(ip, "is_site_local", False))


class AddressGuard:
    def __init__(self, allow_hosts: Iterable[str] = (), allow_cidrs: Iterable[str] = (),
                 share_hosts: Iterable[str] = ()):
        """share_hosts: Windows file servers whose shares may be opened (from allowed_roots)."""
        self.allow_hosts = tuple(h.lower().strip(".") for h in allow_hosts if h)
        self.share_hosts = tuple(h.lower().strip(".") for h in share_hosts if h)
        self.allow_nets = tuple(ipaddress.ip_network(c, strict=False) for c in allow_cidrs if c)

    # ------------------------------------------------------------ decisions
    def host_allowed_by_name(self, host: str) -> bool:
        h = (host or "").lower().strip(".").strip("[]")
        return any(h == a or h.endswith("." + a) for a in self.allow_hosts)

    def share_allowed(self, host: str) -> bool:
        h = (host or "").lower().strip(".")
        return h in self.share_hosts or self.host_allowed_by_name(h)

    def ip_allowed(self, ip: str) -> bool:
        a = ipaddress.ip_address(ip.split("%")[0])
        return ip_is_public(a) or any(a in n for n in self.allow_nets)

    def resolve_checked(self, host: str, port: int) -> list[str]:
        """Addresses of host that may be connected to. Raises BlockedAddress if the name points anywhere private."""
        host = (host or "").strip("[]")
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addrs = list(dict.fromkeys(i[4][0] for i in infos))
        if self.host_allowed_by_name(host):
            return addrs
        bad = [a for a in addrs if not self.ip_allowed(a)]
        if bad:
            raise BlockedAddress(f"{host} points to a private or internal address ({bad[0]}); not fetched on a "
                                 f"shared server")
        return addrs

    def check_host(self, host: str, port: int = 443):
        """Name-level check (used for every request, also through a proxy)."""
        h = (host or "").strip("[]")
        if self.host_allowed_by_name(h):
            return
        try:
            ipaddress.ip_address(h)
            literal = True
        except ValueError:
            literal = False
        if literal:
            if not self.ip_allowed(h):
                raise BlockedAddress(f"{h} is a private or internal address; not fetched on a shared server")
            return
        try:
            self.resolve_checked(h, port)
        except BlockedAddress:
            raise
        except OSError:
            return   # does not resolve here: the connection itself will fail (or the proxy decides)

    def check_url(self, url: str):
        u = httpx.URL(url)
        self.check_host(u.host, u.port or (443 if u.scheme == "https" else 80))

    # ------------------------------------------------------------ httpx plumbing
    def check_request(self, request: httpx.Request):
        """httpx event hook: runs before every request, including each redirect hop."""
        u = request.url
        self.check_host(u.host, u.port or (443 if u.scheme == "https" else 80))

    def transport(self) -> httpx.HTTPTransport:
        """A transport whose direct connections go only to addresses that passed the check."""
        t = httpx.HTTPTransport()
        try:
            t._pool._network_backend = _GuardedBackend(self)   # httpcore 1.x
        except AttributeError:
            pass   # older/newer httpcore: the request hook still applies
        return t


class _GuardedBackend(httpcore.SyncBackend):
    def __init__(self, guard: AddressGuard):
        super().__init__()
        self.guard = guard

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addrs = self.guard.resolve_checked(host, port)
        except OSError as e:
            raise httpcore.ConnectError(f"[Errno {getattr(e, 'errno', '')}] {e}") from e
        last = None
        for a in addrs:
            try:
                return super().connect_tcp(a, port, timeout=timeout, local_address=local_address,
                                           socket_options=socket_options)
            except httpcore.ConnectError as e:
                last = e
        raise last or httpcore.ConnectError(f"could not connect to {host}")
