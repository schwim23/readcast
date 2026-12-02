"""URL checks before the server fetches anything.

The server usually sits on a private network, so by default the crawler refuses hosts that resolve to private, loopback or
link-local addresses (router admin pages, other boxes on the LAN, Tailscale
peers). Set READCAST_ALLOW_PRIVATE_URLS=true to lift that.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

# Query parameters that only track the click; dropped when de-duplicating.
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "fbclid", "gclid", "mc_cid", "mc_eid", "igshid", "ref_src", "smid", "cmpid",
}


class UnsafeURLError(ValueError):
    pass


def _ip_is_blocked(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
        or addr in ipaddress.ip_network("100.64.0.0/10")  # CGNAT, incl. Tailscale
    )


def assert_safe_url(url: str, *, allow_private: bool = False) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Only http(s) links can be saved (got '{parts.scheme or 'none'}').")
    host = parts.hostname
    if not host:
        raise UnsafeURLError("The link has no host.")
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise UnsafeURLError(f"Could not resolve '{host}'.") from e
    for info in infos:
        ip = info[4][0]
        if _ip_is_blocked(ip):
            raise UnsafeURLError(f"'{host}' points to a private address ({ip}), which is blocked.")


def normalize_url(url: str) -> str:
    """A stable key for de-duplication: lowercase host, no fragment, no tracking params."""
    parts = urlsplit(url.strip())
    query = "&".join(
        p for p in parts.query.split("&")
        if p and p.split("=", 1)[0].lower() not in TRACKING_PARAMS
    )
    path = parts.path.rstrip("/") or "/"
    netloc = (parts.hostname or "").lower()
    if parts.port and parts.port not in (80, 443):
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))
