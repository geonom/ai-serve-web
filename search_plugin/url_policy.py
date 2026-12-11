"""Which addresses fetch_page may reach (pure; tests tests/test_url_policy.py).

Threat model: the URL comes from a language model, and the model got it from whatever it read -- a search result, a
web page, a mail, a document (prompt injection). Fetching is done by this machine, inside the owner's network, so a
URL must never make it talk to:
- this machine (loopback: ai-serve's gateway, its plugins, databases on 127.0.0.1),
- the home network or the overlay network (RFC 1918, CGNAT/Tailscale 100.64/10, link-local incl. the cloud
  metadata address 169.254.169.254, IPv6 ULA/link-local, IPv4 inside IPv6),
- names that only mean something locally (single-label names, .local, .lan, .home.arpa, .internal, ...),
- other protocols (only http and https) or service ports (only 80, 443, 8080, 8443),
- with credentials in the URL.
A name must resolve to public addresses only -- every address it resolves to, since DNS answers rotate. The fetcher
also checks the address it actually connected to (DNS rebinding) and runs every redirect through these rules again,
at most MAX_REDIRECTS times."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urljoin, urlsplit

ALLOWED_SCHEMES = ("http", "https")
ALLOWED_PORTS = (80, 443, 8080, 8443)
MAX_URL_LENGTH = 2048
MAX_REDIRECTS = 5
LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".home.arpa", ".internal", ".intranet", ".corp", ".home",
                  ".localdomain")
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
# networks that are public by Python's flags but still never a web page for us
_EXTRA_BLOCKED = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "64:ff9b::/96", "64:ff9b:1::/48",
                                                     "2002::/16", "2001::/32")]


class UrlRefused(ValueError):
    pass


@dataclass(frozen=True)
class CheckedUrl:
    url: str
    scheme: str
    host: str            # lower case; an IP literal without brackets
    port: int


def check_address(ip: str) -> None:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        raise UrlRefused(f"not an address: {ip!r}")
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if (not addr.is_global or addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
            or addr.is_reserved or addr.is_unspecified or any(addr in n for n in _EXTRA_BLOCKED)):
        raise UrlRefused(f"{ip} is not a public address")


def _ip_literal(host: str):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _looks_numeric(host: str) -> bool:
    """Hosts like 2130706433 or 0x7f.1 that some resolvers read as IPv4 addresses."""
    return all(re.fullmatch(r"(0x[0-9a-f]+|[0-9]+)", part or "x") for part in host.split("."))


def check_url(url: str) -> CheckedUrl:
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise UrlRefused("no URL, or longer than 2048 characters")
    if any(c.isspace() or ord(c) < 32 for c in url):
        raise UrlRefused("whitespace or control characters in the URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlRefused("not a valid URL")
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UrlRefused("only http and https")
    if parts.username is not None or parts.password is not None:
        raise UrlRefused("no credentials in URLs")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or len(host) > 253:
        raise UrlRefused("no host")
    port = port or (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise UrlRefused(f"port {port} -- only {', '.join(map(str, ALLOWED_PORTS))}")
    literal = _ip_literal(host)
    if literal is not None:
        check_address(host)
    else:
        if _looks_numeric(host):
            raise UrlRefused("numeric host names are not allowed")
        labels = host.split(".")
        if len(labels) < 2 or not all(_LABEL.match(label) for label in labels):
            raise UrlRefused(f"{host!r} is not a public host name")
        if host == "localhost" or any(host.endswith(s) for s in LOCAL_SUFFIXES):
            raise UrlRefused(f"{host} is a local name")
    return CheckedUrl(url=url, scheme=scheme, host=host, port=port)


def check_resolved(host: str, addresses: Iterable[str]) -> str:
    """All addresses a name resolves to must be public; returns the one to connect to."""
    addresses = list(addresses)
    if not addresses:
        raise UrlRefused(f"{host} doesn't resolve")
    for a in addresses:
        check_address(a)
    return addresses[0]


def redirect_target(current: str, location: str) -> str:
    target = urljoin(current, location)
    check_url(target)
    return target
