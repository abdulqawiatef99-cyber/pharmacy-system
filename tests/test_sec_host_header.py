"""#136: a foreign Host header (DNS rebinding) is refused before any route runs."""
import unittest
from dataclasses import replace

from starlette.testclient import TestClient

from app.api.app import create_app
from app.api.hostcheck import HostAllowlist, address_kind, split_host
from tests.test_api import APICase, H


class TestHostHeader(APICase):
    def _get(self, host, path="/api/auth/quick-users", client=None):
        return (client or self.c).get(path, headers={"Host": host})

    def test_rebinding_host_refused_on_local_only_routes(self):
        for path in ("/api/auth/quick-users", "/api/setup", "/", "/api/health"):
            r = self._get("rebind.attacker.example:8000", path)
            self.assertEqual(r.status_code, 403, path)
            self.assertEqual(r.json()["error"]["code"], "bad_host")
        r = self.c.post("/api/auth/pin", json={"username": "owner", "pin": "1234"},
                        headers={**H, "Host": "rebind.attacker.example"})
        self.assertEqual(r.status_code, 403)

    def test_malformed_or_missing_host_refused(self):
        for host in ("", "evil.example:abc", "::1", "[::1", "127.0.0.1:0", "127.0.0.1:99999"):
            self.assertEqual(self._get(host).status_code, 403, repr(host))

    def test_loopback_names_accepted(self):
        for host in ("127.0.0.1", "localhost", "LOCALHOST", "[::1]", "localhost."):
            self.assertEqual(self._get(host).status_code, 200, host)

    def test_port_must_match_listening_port(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self.assertEqual(self._get("127.0.0.1:8000", client=c).status_code, 200)
        self.assertEqual(self._get("localhost:8000", client=c).status_code, 200)
        self.assertEqual(self._get("localhost:9000", client=c).status_code, 403)

    def test_lan_address_the_connection_arrived_on_accepted(self):
        # In LAN mode uvicorn reports the address the phone connected to as scope["server"].
        c = TestClient(self.app, base_url="http://192.168.1.20:8000")
        self.assertEqual(self._get("192.168.1.20:8000", client=c).status_code, 200)
        self.assertEqual(self._get("192.168.1.99:8000", client=c).status_code, 403)

    def test_owner_configured_host_accepted(self):
        app = create_app(self.db, replace(self.s, allowed_hosts=("Pharmacy-PC.local",)))
        c = TestClient(app)
        self.assertEqual(self._get("pharmacy-pc.local", client=c).status_code, 200)
        self.assertEqual(self._get("other.local", client=c).status_code, 403)

    def test_split_host(self):
        self.assertEqual(split_host("LocalHost:8000"), ("localhost", 8000))
        self.assertEqual(split_host("[::1]:8000"), ("::1", 8000))
        self.assertEqual(split_host("[::1]"), ("::1", None))
        self.assertIsNone(split_host("[::1]x"))
        self.assertIsNone(split_host("a:b:c"))


class TestLanExposure(APICase):
    """#140 item 4: only the shop's own network reaches the program, and only by the address it arrived on.

    LAN mode listens on every adapter (launcher.py binds 0.0.0.0), so a VPN adapter (Radmin) or a public
    address is reachable too; nothing on the shop's Wi-Fi arrives that way. /api/health answers every
    request, so a 403 here is the Host check itself and not a route's own local-only rule.
    """

    def _get(self, base_url, host, path="/api/health", client=("192.168.1.50", 50000)):
        c = TestClient(self.app, base_url=base_url, client=client)
        return c.get(path, headers={"Host": host})

    def test_connection_that_arrived_on_a_vpn_or_public_adapter_is_refused(self):
        for address in ("26.31.4.9:8000", "203.0.113.5:8000"):
            r = self._get(f"http://{address}", address)
            self.assertEqual(r.status_code, 403, address)
            self.assertEqual(r.json()["error"]["code"], "bad_host")

    def test_a_lan_peer_cannot_send_a_loopback_name(self):
        for host in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000"):
            r = self._get("http://192.168.1.20:8000", host)
            self.assertEqual(r.status_code, 403, host)
            self.assertEqual(r.json()["error"]["code"], "bad_host")

    def test_a_phone_on_the_shop_lan_still_works_by_the_pc_address(self):
        for address in ("192.168.1.20:8000", "10.8.0.4:8000", "172.20.36.2:8000"):
            self.assertEqual(self._get(f"http://{address}", address).status_code, 200, address)

    def test_an_ipv4_mapped_address_is_classified_as_its_ipv4_address(self):
        # a program listening on an IPv6 wildcard (::) reports ::ffff:<ipv4> as the arrived-on address
        self.assertEqual(address_kind("::ffff:192.168.1.20"), "lan")
        self.assertEqual(address_kind("::ffff:127.0.0.1"), "loopback")
        self.assertEqual(address_kind("::ffff:26.31.4.9"), "other")
        self.assertEqual(address_kind("::ffff:203.0.113.5"), "other")

    def test_a_phone_on_an_ipv6_wildcard_bind_is_served(self):
        r = self._get("http://[::ffff:192.168.1.20]:8000", "192.168.1.20:8000")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._get("http://[::ffff:192.168.1.20]:8000", "127.0.0.1:8000").status_code, 403)

    def test_the_counter_is_unaffected(self):
        for host in ("127.0.0.1:8000", "localhost:8000"):
            r = self._get("http://127.0.0.1:8000", host, client=("127.0.0.1", 50000))
            self.assertEqual(r.status_code, 200, host)
        # the sign-in screen's own local-only route, from the counter's browser
        r = self._get("http://127.0.0.1:8000", "127.0.0.1:8000", path="/api/auth/quick-users",
                      client=("127.0.0.1", 50000))
        self.assertEqual(r.status_code, 200)

    def test_the_refusal_names_the_way_out_for_a_phone(self):
        r = self._get("http://192.168.1.20:8000", "127.0.0.1:8000")
        self.assertEqual(r.status_code, 403)
        self.assertIn("PHARM_ALLOWED_HOSTS", r.json()["error"]["message"])


class TestThePhoneUrlTheScreensPrint(APICase):
    """#140 item 4: the register and LAN screens print a phone URL, and the same build must answer it."""

    class _Sock:
        """The UDP probe _lan_addresses uses to pick the LAN interface."""

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def connect(self, address):
            pass

        def getsockname(self):
            return ("192.168.1.20", 50000)

    def _addresses(self):
        """_lan_addresses with a PC that has the shop LAN address, a Radmin VPN adapter and a public one."""
        from unittest.mock import patch
        rows = [(2, 1, 6, "", (ip, 0)) for ip in ("26.31.4.9", "203.0.113.5", "192.168.1.20")]
        with patch("socket.socket", return_value=self._Sock()), \
             patch("socket.getaddrinfo", return_value=rows):
            from app.api.app import _lan_addresses
            return _lan_addresses()

    def test_only_the_shop_network_addresses_are_listed(self):
        self.assertEqual(self._addresses(), ["192.168.1.20"])

    def test_a_vpn_or_public_address_is_never_printed_as_a_phone_url(self):
        from unittest.mock import patch
        self.http_login()
        with patch("app.api.app._lan_addresses", return_value=self._addresses()):
            r = self.c.get("/api/settings/registers")
            lan = self.c.get("/api/system/network").json()["addresses"]
        self.assertEqual(r.status_code, 200, r.text)
        urls = r.json()["lan_urls"]
        self.assertIn("http://192.168.1.20:80", urls)
        for printed in urls + lan:
            self.assertNotIn("26.31.4.9", printed)
            self.assertNotIn("203.0.113.5", printed)
        self.assertEqual(lan, ["http://192.168.1.20:80/"])

    def test_every_printed_url_is_one_the_host_check_answers(self):
        from unittest.mock import patch
        from app.api.hostcheck import HostAllowlist
        self.http_login()
        with patch("app.api.app._lan_addresses", return_value=self._addresses()):
            urls = self.c.get("/api/settings/registers").json()["lan_urls"]
            lan = self.c.get("/api/system/network").json()["addresses"]
        guard = HostAllowlist(lambda scope, receive, send: None)
        for url in urls + lan:
            host = url.split("//", 1)[1].rstrip("/")
            name, port = host.rsplit(":", 1)
            scope = {"type": "http", "headers": [(b"host", host.encode())], "server": (name, int(port))}
            self.assertTrue(guard.allowed(scope), url)


class TestAllowedNameStaysOnTheShopNetwork(unittest.TestCase):
    """Security review 15/12 (SA-02): a name in PHARM_ALLOWED_HOSTS is for the shop's own network only."""

    @staticmethod
    def _scope(host, server):
        return {"type": "http", "headers": [(b"host", host.encode())], "server": (server, 8000)}

    def test_allowed_name_is_not_served_from_vpn_or_public(self):
        h = HostAllowlist(None, extra_hosts=("desktop-main",))
        self.assertTrue(h.allowed(self._scope("desktop-main:8000", "192.168.1.3")))
        self.assertTrue(h.allowed(self._scope("desktop-main:8000", "127.0.0.1")))     # a reverse proxy on the PC
        self.assertFalse(h.allowed(self._scope("desktop-main:8000", "26.10.20.30")))  # Radmin
        self.assertFalse(h.allowed(self._scope("desktop-main:8000", "41.33.1.2")))    # public

    def test_a_listed_address_is_served_only_where_it_arrived(self):
        # the documented way out for a shop Wi-Fi that is not on a private range
        h = HostAllowlist(None, extra_hosts=("41.33.1.2",))
        self.assertTrue(h.allowed(self._scope("41.33.1.2:8000", "41.33.1.2")))
        self.assertFalse(h.allowed(self._scope("41.33.1.2:8000", "26.10.20.30")))
