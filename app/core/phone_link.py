"""A phone opens the program from a square code on the PC's screen; nobody types an address (owner 23/12/2026).

The code holds the PC's plain address and a ticket: `http://192.168.1.3:8000/phone?k=...`. That small page is the only one
the shop network gets without the secure connection while it is on: it has no sign-in, no cookie and nothing of the
pharmacy, only the way in: the pharmacy's certificate for a phone that has not got it yet, then the program itself.
The certificate is handed over with a ticket only, and a ticket is made only for whoever may change these settings, while
the screen that shows it is open: a device on the Wi-Fi that nobody showed the code to gets no certificate from here.

What is not solved here, said plainly: the phone takes the certificate over the shop's Wi-Fi before it can check anything,
as with every authority of one's own. Somebody who already sits inside that network and rewrites its traffic in that very
minute could hand it another one. docs/SECURITY.md, «LAN exposure»."""
from __future__ import annotations

import os
import re
import secrets
import socket
import time

TICKET_S = 15 * 60
RENEW_S = 5 * 60                    # a screen left open shows a new code before the old one ends
SEEN_KEPT = 20


def local_name() -> str | None:
    """The PC's own name on the shop's network, `desktop-abc.local`. Windows answers for it by itself (since 1703), and so
    do the phones that ask for it (iPhone always, Android since the end of 2021): an address that stays when the router
    gives the PC another number. None for a name that cannot stand in an address."""
    name = socket.gethostname().split(".")[0].strip().lower()
    return f"{name}.local" if re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name) and name != "localhost" else None


def kind_of(user_agent: str) -> str:
    ua = user_agent or ""
    return "iphone" if re.search(r"iPhone|iPad|iPod", ua) else "android" if "Android" in ua else "other"


class PhoneLink:
    """In memory only: tickets and the phones that arrived since the program started."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._tickets: dict[str, float] = {}
        self._seen: dict[str, tuple[float, str]] = {}

    def ticket(self) -> str:
        now = self._clock()
        self._tickets = {k: until for k, until in self._tickets.items() if until > now}
        for k, until in self._tickets.items():
            if until - now > RENEW_S:
                return k
        k = secrets.token_urlsafe(16)
        self._tickets[k] = now + TICKET_S
        return k

    def valid(self, ticket: str | None) -> bool:
        now, given = self._clock(), str(ticket or "")
        return any(until > now and secrets.compare_digest(k.encode(), given.encode()) for k, until in self._tickets.items())

    def note(self, ip: str, user_agent: str) -> None:
        self._seen.pop(ip, None)
        self._seen[ip] = (self._clock(), kind_of(user_agent))
        while len(self._seen) > SEEN_KEPT:
            self._seen.pop(next(iter(self._seen)))

    def phones(self) -> list[dict]:
        """The newest first: which address, what kind, how many seconds ago."""
        now = self._clock()
        return [{"ip": ip, "kind": kind, "ago": int(now - at)} for ip, (at, kind) in reversed(self._seen.items())]


RULE = "Pharmacy phones"


def firewall_command(ports) -> str:
    """One rule of Windows' own firewall: these two ports, and only for devices on the same network as the PC."""
    listed = ",".join(str(int(p)) for p in ports)
    netsh = "netsh advfirewall firewall"
    return (f'/c {netsh} delete rule name="{RULE}" & {netsh} add rule name="{RULE}" dir=in action=allow protocol=TCP'
            f" localport={listed} profile=any remoteip=localsubnet")


def can_ask_windows() -> bool:
    return os.name == "nt"


def ask_windows(ports) -> bool:
    """Windows asks the person at this PC («هل تسمح لهذا التطبيق…») and adds the rule itself after his yes. True = the
    question was answered with yes. Nothing is added without it."""
    if not can_ask_windows():
        return False
    import ctypes
    shell = ctypes.windll.shell32.ShellExecuteW
    return int(shell(None, "runas", "cmd.exe", firewall_command(ports), None, 0)) > 32
