"""Narrow destination policy for the observatory's isolated public browser."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

_TRACKING = {"gclid", "dclid", "fbclid", "msclkid", "ttclid", "srsltid", "mc_cid", "mc_eid", "igshid"}


def canonicalize_url(url: str) -> str:
    """Remove tracking only; preserve all list/locale/sort parameters and order."""
    if not isinstance(url, str) or len(url) > 4096 or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError("observatory_url_invalid")
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() != "https" or parts.username or parts.password or parts.port not in (None, 443):
            raise ValueError
        host = (parts.hostname or "").encode("idna").decode("ascii").lower()
        if not host or host.endswith(".") or not re.fullmatch(r"[a-z0-9.-]+", host):
            raise ValueError
        if any(not part or part.startswith("-") or part.endswith("-") for part in host.split(".")):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                 if key.lower() not in _TRACKING and not key.lower().startswith("utm_")]
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if re.search(r"%(?:0[0-9a-f]|1[0-9a-f]|7f|5c)", path, re.I):
            raise ValueError
        return urlunsplit(("https", host, path, urlencode(query), ""))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("observatory_url_invalid") from exc


normalize_url = canonicalize_url


def profile_for_url(url: str, config: dict) -> dict | None:
    parsed = urlsplit(canonicalize_url(url))
    for profile in config.get("profiles", []):
        if profile.get("host", "").lower() == parsed.hostname and any(
            re.fullmatch(pattern, parsed.path) for pattern in profile.get("list_paths", [])
        ):
            return profile
    return None


def list_destination_variants(url: str, config: dict) -> list[str]:
    """One category slash alias only when the same profile permits both forms.

    This does not alter general URL normalization or the approved path policy.
    Hosts, category identifiers and the complete query remain byte-identical.
    """
    canonical = canonicalize_url(url)
    parts = urlsplit(canonical)
    profile = profile_for_url(canonical, config)
    if profile is None or not re.fullmatch(r"/category/[A-Za-z0-9]+/?", parts.path):
        return [canonical]
    alternate = parts._replace(path=parts.path[:-1] if parts.path.endswith("/") else parts.path + "/").geturl()
    return [canonical, alternate] if profile_for_url(alternate, config) is profile else [canonical]


def permitted_resource(url: str, hosts: set[str]) -> bool:
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
            return False
        return bool(parts.hostname and parts.hostname.lower() in hosts and not re.search(r"[\x00-\x20\x7f\\]", url))
    except ValueError:
        return False


def public_addresses(addresses: list[str]) -> list[str]:
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("observatory_destination_not_public")
    return sorted(set(addresses))


async def resolve_public_hosts(hosts: set[str], *, resolver=None) -> dict[str, list[str]]:
    """Resolve once, reject mixed public/private answers, then pin in Chromium."""
    if not hosts or len(hosts) > 30:
        raise ValueError("observatory_host_budget_invalid")
    resolved = {}
    resolve = resolver or asyncio.get_running_loop().getaddrinfo
    for host in sorted(hosts):
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or ".." in host:
            raise ValueError("observatory_host_invalid")
        records = await asyncio.wait_for(resolve(host, 443, type=socket.SOCK_STREAM), timeout=8)
        resolved[host] = public_addresses([record[4][0] for record in records])
    return resolved


def chromium_host_rules(resolved: dict[str, list[str]]) -> str:
    """DNS pinning closes the re-resolution race between validation and use."""
    rules = []
    for host, addresses in resolved.items():
        chosen = next((a for a in addresses if ":" not in a), addresses[0])
        rules.append(f"MAP {host} {chosen if ':' not in chosen else '[' + chosen + ']'}")
    return ",".join([*rules, "MAP * ~NOTFOUND"])
