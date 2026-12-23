"""Egress proxy (§11.2): only allow-listed domains, no private IPs, size/time limits, manual redirects."""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

from ..config import get_settings
from ..errors import AgentError, PolicyViolation


@dataclass
class FetchResult:
    url: str
    status: int
    content_type: str
    text: str
    truncated: bool


def _check_host(host: str) -> None:
    if get_settings().egress_allow_private:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise AgentError("transient", "dns_failure", f"résolution DNS impossible : {host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise PolicyViolation(f"adresse interne refusée pour {host} ({ip})", code="ssrf_blocked")


def fetch(url: str, *, check_url, max_redirects: int = 3, transport: httpx.BaseTransport | None = None,
          headers: dict | None = None) -> FetchResult:
    """check_url(url) must raise if the URL is not allowed (policy engine)."""
    cfg = get_settings()
    current = url
    with httpx.Client(timeout=cfg.egress_timeout_s, follow_redirects=False, transport=transport,
                      headers=headers or {"User-Agent": "agentplatform-research/0.1 (+https://github.com/betabota/agent-platform)"}) as client:
        for _ in range(max_redirects + 1):
            parsed = urlparse(current)
            if parsed.scheme not in ("http", "https"):
                raise PolicyViolation(f"schéma refusé : {parsed.scheme}", code="scheme_blocked")
            check_url(current)
            if transport is None:
                _check_host(parsed.hostname or "")
            try:
                with client.stream("GET", current) as r:
                    if r.is_redirect and "location" in r.headers:
                        current = urljoin(current, r.headers["location"])
                        continue
                    if r.status_code >= 500 or r.status_code == 429:
                        raise AgentError("transient", f"http_{r.status_code}", f"{current} → HTTP {r.status_code}")
                    if r.status_code >= 400:
                        raise AgentError("permanent", f"http_{r.status_code}", f"{current} → HTTP {r.status_code}")
                    buf, truncated = b"", False
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > cfg.egress_max_bytes:
                            buf, truncated = buf[: cfg.egress_max_bytes], True
                            break
                    return FetchResult(current, r.status_code, r.headers.get("content-type", ""),
                                       buf.decode(r.encoding or "utf-8", errors="replace"), truncated)
            except httpx.TimeoutException as e:
                raise AgentError("timeout", "egress_timeout", f"délai dépassé : {current}") from e
            except httpx.TransportError as e:
                raise AgentError("transient", "egress_transport", f"{current} : {e}") from e
    raise AgentError("permanent", "too_many_redirects", f"trop de redirections : {url}")
