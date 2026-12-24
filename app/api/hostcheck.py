"""Host header allowlist against DNS rebinding (#136).

A web page opened on the pharmacy PC can re-point its own domain to 127.0.0.1; its script then talks
to the program with ``Host: evil.example:8000`` while the TCP peer is 127.0.0.1, which the "this PC
only" routes trust. Browsers always send the name the page was loaded from, so refusing every Host
the program does not serve closes that path.

Accepted:
- the loopback names ``127.0.0.1``, ``localhost`` and ``[::1]``, and only from a connection that itself
  arrived on loopback: a phone or a VPN peer sending ``Host: 127.0.0.1`` is refused (#140 item 4);
- the exact address the connection arrived on (uvicorn's ``scope["server"]``): in LAN mode a phone
  opens ``http://192.168.1.20:8000/`` and sends that address, which an attacker's page cannot;
- any name listed in ``PHARM_ALLOWED_HOSTS`` (comma separated), for an explicitly configured LAN name, only
  on a connection that arrived on loopback or the shop's network; on a VPN or public adapter only an IP
  listed there that is the address the connection arrived on (security review 15/12, SA-02).
When the Host carries a port, it must be the port the program listens on.

LAN mode listens on every adapter (``launcher.py`` binds ``0.0.0.0``), so a VPN adapter (Radmin) or a
public address is reachable as well. A connection that arrived on an address that is neither loopback
nor private (RFC 1918 / CGNAT / ULA) is not the shop's own network and is refused (#140 item 4). The
cashier's browser and the launcher's health check use ``127.0.0.1`` and are never affected.
"""
from __future__ import annotations

import ipaddress
import json

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
MESSAGE = ("عنوان البرنامج غير معروف من الشبكة دي: من جهاز فرعي افتح البرنامج بعنوان جهاز الصيدلية اللي على نفس"
           " الشبكة، ولو الشبكة مش على عنوان محلي ضيف عنوانها في PHARM_ALLOWED_HOSTS وأعد تشغيل البرنامج."
           " من جهاز الصيدلية نفسه: افتح البرنامج من أيقونته (127.0.0.1)")


def split_host(value: str) -> tuple[str, int | None] | None:
    """``name[:port]`` / ``[v6][:port]`` → (lower-case name, port or None); None when malformed."""
    value = value.strip().lower()
    if not value:
        return None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None
        name, rest = value[1:end], value[end + 1:]
        if rest and not rest.startswith(":"):
            return None
        port_s = rest[1:] if rest else ""
    elif value.count(":") == 1:
        name, port_s = value.split(":")
    elif ":" in value:
        return None                      # bare IPv6 without brackets is not a valid Host
    else:
        name, port_s = value, ""
    name = name.rstrip(".")
    if not name:
        return None
    if port_s:
        if not port_s.isdigit() or not 0 < int(port_s) < 65536:
            return None
        return name, int(port_s)
    return name, None


LAN_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",     # RFC 1918 + carrier NAT
    "fc00::/7", "fe80::/10"))                                             # IPv6 ULA + link-local


def normalise_address(value: str) -> str:
    """An IP literal reduced to its IPv4 form when it is IPv4-mapped: a program listening on an IPv6 wildcard
    (``::``) reports the arrived-on address as ``::ffff:192.168.1.20`` while the phone sends ``192.168.1.20``,
    and the two must classify and compare the same. Anything that is not an IP comes back unchanged."""
    try:
        ip = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return value
    return str(ip.ipv4_mapped or ip) if isinstance(ip, ipaddress.IPv6Address) else str(ip)


def url_host(name: str) -> str:
    """A host written the way a URL needs it: an IPv6 literal in square brackets, an IPv4 address or a name as it
    is. ``split_host`` takes the brackets off to compare hosts, so a redirect built from its answer has to put
    them back, or ``https://fe80::1:8443/`` is not a URL a browser can read (review 886)."""
    try:
        if isinstance(ipaddress.ip_address(name), ipaddress.IPv6Address):
            return f"[{name}]"
    except ValueError:
        pass
    return name


def address_kind(value: str | None) -> str:
    """What a ``scope["server"]`` address is: ``loopback``, ``lan`` (a private shop-network range) or ``other``
    (a VPN or a public adapter). ``name`` when it is not an IP at all (a unix socket, or the test client's
    ``testserver``): nothing about the network can be judged then, so the caller keeps its older answer."""
    if not value:
        return "name"
    value = normalise_address(value)
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return "name"
    if ip.is_loopback:
        return "loopback"
    return "lan" if any(ip in net for net in LAN_NETS) else "other"


class HostAllowlist:
    """Pure ASGI middleware: answers 403 ``bad_host`` before any route runs."""

    def __init__(self, app, extra_hosts: tuple[str, ...] = (), lan_hosts: tuple[str, ...] = ()):
        self.app = app
        self.extra = frozenset(h.strip().lower().rstrip(".") for h in extra_hosts if h.strip())
        self.lan_only = frozenset(h.strip().lower().rstrip(".") for h in lan_hosts if h.strip())

    def allowed(self, scope) -> bool:
        host = None
        for k, v in scope.get("headers") or ():
            if k == b"host":
                host = v.decode("latin-1")
                break
        if host is None:
            return False
        parsed = split_host(host)
        if not parsed:
            return False
        name, port = parsed
        server = scope.get("server") or (None, None)
        server_host = normalise_address(str(server[0]).lower()) if server[0] else None
        server_port = server[1] if len(server) > 1 else None
        if port is not None and server_port is not None and port != server_port:
            return False
        kind = address_kind(server_host)
        if name in self.extra:
            if kind != "other":
                return True
            # An extra name is for the shop's own network only: from a VPN adapter (Radmin) or a public address
            # it is refused like any other name (security review 15/12, SA-02). An IP address the owner listed is
            # still served when it is the very address the request arrived on: the way out for a shop Wi-Fi that
            # is not on a private range, and a page's script cannot send a bare IP as its Host.
            return address_kind(name) != "name" and normalise_address(name) == server_host
        if kind == "other":
            # The connection arrived on an adapter that is not the shop's own network: a VPN adapter
            # (Radmin) or a public address. No phone on the pharmacy Wi-Fi arrives this way (#140 item 4).
            return False
        if kind == "lan":
            # From the shop's network: only the address the request actually arrived on, or the PC's own name there
            # (never on loopback: a window of this PC opens 127.0.0.1). A loopback name sent from here is a client
            # trying to look like the PC itself (#140 item 4).
            return name in self.lan_only or normalise_address(name) == server_host
        return name in LOOPBACK or normalise_address(name) == server_host

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and not self.allowed(scope):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            body = json.dumps({"error": {"code": "bad_host", "message": MESSAGE}}, ensure_ascii=False).encode("utf-8")
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"application/json; charset=utf-8"),
                                    (b"content-length", str(len(body)).encode()),
                                    (b"cache-control", b"no-store")]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
