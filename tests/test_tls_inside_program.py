"""HTTPS inside the program itself (owner 21/12/2026): the shop network on a second port, over TLS, from a
certificate authority this PC makes and keeps. Synthetic data only.

What must stay true:
- the second port serves TLS with that certificate;
- the plain port still serves the device exactly as before (the cashier window, the launcher's health check,
  the installer's check all talk http to 127.0.0.1);
- the authority is created once and reused, and never replaced quietly;
- a missing or damaged certificate fails loudly: no quiet new authority, and never a quiet plain http on the
  shop network instead.
"""
import http.client
import os
import socket
import ssl
import stat
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import tls
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_api import APICase, H


def _free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class TestTheAuthority(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-tls-"))

    def _prepare(self, hosts=("192.168.1.20",), **kw):
        return tls.prepare(self.tmp, hosts, **kw)

    def test_the_authority_is_created_once_and_reused(self):
        first = self._prepare()
        root_before = first.root_cert.read_bytes()
        cert_before = first.cert.read_bytes()
        self.assertTrue(first.root_key.is_file())
        second = self._prepare()
        self.assertEqual(second.root_cert.read_bytes(), root_before)
        self.assertEqual(second.cert.read_bytes(), cert_before)

    def test_the_root_is_a_certificate_authority_and_the_server_certificate_is_signed_by_it(self):
        from cryptography import x509
        m = self._prepare()
        root = x509.load_pem_x509_certificate(m.root_cert.read_bytes())
        self.assertTrue(root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
        server = x509.load_pem_x509_certificate(m.cert.read_bytes())
        self.assertTrue(tls._signed_by(server, root))
        self.assertFalse(server.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)

    def test_the_certificate_covers_the_addresses_the_phone_uses(self):
        from cryptography import x509
        m = self._prepare(("192.168.1.20", "pharmacy-pc.local"))
        server = x509.load_pem_x509_certificate(m.cert.read_bytes())
        names, ips = tls.cert_hosts(server)
        self.assertIn("192.168.1.20", ips)
        self.assertIn("127.0.0.1", ips)
        self.assertIn("pharmacy-pc.local", names)
        self.assertIn("localhost", names)

    def test_a_new_address_reissues_the_server_certificate_and_keeps_the_authority(self):
        from cryptography import x509
        first = self._prepare(("192.168.1.20",))
        root_before = first.root_cert.read_bytes()
        cert_before = first.cert.read_bytes()
        second = self._prepare(("192.168.1.99",))
        self.assertEqual(second.root_cert.read_bytes(), root_before)       # no phone has to trust anything new
        self.assertNotEqual(second.cert.read_bytes(), cert_before)
        server = x509.load_pem_x509_certificate(second.cert.read_bytes())
        self.assertTrue(tls.covers(server, ["192.168.1.99"]))
        self.assertFalse(tls.covers(server, ["192.168.1.20"]))

    def test_a_damaged_server_certificate_fails_loudly_and_is_not_replaced(self):
        m = self._prepare()
        m.cert.write_bytes(b"this is not a certificate")
        with self.assertRaises(tls.TlsError):
            self._prepare()
        self.assertEqual(m.cert.read_bytes(), b"this is not a certificate")

    def test_a_damaged_root_fails_loudly_and_is_not_replaced(self):
        m = self._prepare()
        m.root_cert.write_bytes(b"garbage")
        with self.assertRaises(tls.TlsError):
            self._prepare()
        self.assertEqual(m.root_cert.read_bytes(), b"garbage")

    def test_half_a_root_fails_loudly(self):
        m = self._prepare()
        m.root_key.unlink()
        with self.assertRaises(tls.TlsError):
            self._prepare()

    def test_half_a_server_pair_fails_loudly(self):
        m = self._prepare()
        m.key.unlink()
        with self.assertRaises(tls.TlsError):
            self._prepare()

    @unittest.skipIf(os.name == "nt", "chmod is a no-op on Windows (see docs/SECURITY.md)")
    def test_the_private_keys_are_readable_by_this_user_only(self):
        m = self._prepare()
        for f in (m.root_key, m.key):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f.name)


class TestTheRootCanOnlySignForTheShopNetwork(unittest.TestCase):
    """The authority is a key on a pharmacy PC: if it ever leaves, it must not be able to vouch for a public site.

    A critical NameConstraints extension on the root says what it may sign for, and the client refuses anything
    else. Proved the hard way: a certificate minted from this very root for a public name (and for a public
    address) is refused by a client that trusts only this root, while the program's own certificate verifies.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-nc-"))
        self.m = tls.prepare(self.tmp, ["192.168.1.20"])

    def test_the_root_says_what_it_may_sign_for(self):
        from cryptography import x509
        root = x509.load_pem_x509_certificate(self.m.root_cert.read_bytes())
        ext = root.extensions.get_extension_for_class(x509.NameConstraints)
        self.assertTrue(ext.critical, "a client that cannot read the constraint must refuse the root")
        permitted = ext.value.permitted_subtrees
        nets = {str(g.value) for g in permitted if isinstance(g, x509.IPAddress)}
        names = {g.value for g in permitted if isinstance(g, x509.DNSName)}
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128"):
            self.assertIn(net, nets)
        self.assertIn("localhost", names)
        self.assertNotIn("", names)

    def _mint(self, sans, cn="localhost") -> tuple[Path, Path]:
        """A certificate signed by this root, built exactly as the program builds its own: the subject's name is
        one of the permitted local names (the program's own certificate is named after `localhost`), so the only
        thing the constraint can refuse here is a name in the certificate's subjectAltName."""
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        root = x509.load_pem_x509_certificate(self.m.root_cert.read_bytes())
        root_key = serialization.load_pem_private_key(self.m.root_key.read_bytes(), password=None)
        now = datetime.datetime.now(datetime.timezone.utc)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        alt = []
        for san in sans:
            try:
                import ipaddress
                alt.append(x509.IPAddress(ipaddress.ip_address(san)))
            except ValueError:
                alt.append(x509.DNSName(san))
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
                .issuer_name(root.subject).public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=30))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=True,
                                             data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                             crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName(alt), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root.public_key()), critical=False)
                .sign(root_key, hashes.SHA256()))
        cert_path = self.tmp / f"minted-{abs(hash(tuple(sans)))}.crt"
        key_path = self.tmp / f"minted-{abs(hash(tuple(sans)))}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        return cert_path, key_path

    def _handshake(self, cert, key, server_hostname, root=None):
        """A real TLS handshake: returns None when the client accepts, else the verification error."""
        ctx_server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx_server.load_cert_chain(str(cert), str(key))
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def serve():
            try:
                conn, _ = srv.accept()
                try:
                    ctx_server.wrap_socket(conn, server_side=True).close()
                except (ssl.SSLError, OSError):
                    pass
            finally:
                srv.close()

        threading.Thread(target=serve, daemon=True).start()
        ctx_client = ssl.create_default_context(cafile=str(root or self.m.root_cert))
        for _ in range(50):
            try:
                with ctx_client.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=10),
                                            server_hostname=server_hostname) as s:
                    return None if s.version() else "no handshake"
            except ssl.SSLCertVerificationError as e:
                return e
            except (ConnectionRefusedError, OSError):
                time.sleep(0.05)
        return "the test server never came up"

    def test_the_programs_own_certificate_is_named_inside_the_constraint(self):
        """The subject's name is checked too (OpenSSL refuses an address in the CN under a DNS constraint), so the
        program names its certificate after `localhost`."""
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        cert = x509.load_pem_x509_certificate(self.m.cert.read_bytes())
        cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        self.assertEqual(cn, "localhost")

    def test_the_programs_own_certificate_still_verifies(self):
        self.assertIsNone(self._handshake(self.m.cert, self.m.key, "127.0.0.1"))

    def test_a_certificate_for_a_public_site_is_refused(self):
        for name in ("www.example.com", "google.com"):
            cert, key = self._mint([name])
            err = self._handshake(cert, key, name)
            self.assertIsInstance(err, ssl.SSLCertVerificationError, name)
            self.assertIn("permitted subtree", err.verify_message, name)

    def test_a_certificate_for_a_public_address_is_refused(self):
        cert, key = self._mint(["8.8.8.8"])
        err = self._handshake(cert, key, "8.8.8.8")
        self.assertIsInstance(err, ssl.SSLCertVerificationError)
        self.assertIn("permitted subtree", err.verify_message)

    def test_a_certificate_for_the_shop_network_still_verifies(self):
        cert, key = self._mint(["192.168.1.20"])
        self.assertIsNone(self._handshake(cert, key, "192.168.1.20"))

    def test_an_address_outside_the_shop_network_is_refused_before_a_certificate_is_made(self):
        with self.assertRaises(tls.TlsError) as e:
            tls.prepare(self.tmp, ["203.0.113.5"])
        self.assertIn("203.0.113.5", str(e.exception))

    def test_a_real_domain_name_is_left_out_and_the_rest_is_issued(self):
        """Codex on 886: a name the owner set that is not under .local is skipped and named, never put in the
        certificate, and never takes the shop network down with it."""
        from cryptography import x509
        fresh = self.tmp / "fresh"
        fresh.mkdir()
        m = tls.prepare(fresh, ["pharmacy.example.com", "192.168.1.20"])
        self.assertEqual(m.skipped, ("pharmacy.example.com",))
        cert = x509.load_pem_x509_certificate(m.cert.read_bytes())
        names, ips = tls.cert_hosts(cert)
        self.assertNotIn("pharmacy.example.com", names)
        self.assertIn("192.168.1.20", ips)
        self.assertIsNone(self._handshake(m.cert, m.key, "192.168.1.20", root=m.root_cert),
                          "the shop network is still served")

    def test_a_local_name_still_works_and_is_covered_by_the_dot_local_subtree(self):
        from cryptography import x509
        fresh = self.tmp / "local"
        fresh.mkdir()
        m = tls.prepare(fresh, ["printer.local", "192.168.1.20"])
        cert = x509.load_pem_x509_certificate(m.cert.read_bytes())
        names, ips = tls.cert_hosts(cert)
        self.assertIn("printer.local", names)
        self.assertIn("192.168.1.20", ips)
        root = x509.load_pem_x509_certificate(m.root_cert.read_bytes())
        permitted = root.extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees
        dns = {g.value for g in permitted if isinstance(g, x509.DNSName)}
        self.assertEqual(dns, {"localhost", "local"}, "a caller's name is never added to the permitted set")

    def test_a_strict_verifier_accepts_every_name_the_phone_may_use(self):
        """The dotted `.local` made a strict verifier refuse the whole certificate, by address too. The root stays on a
        phone for ten years, so its form is settled before any phone has it. A public name is still refused."""
        import datetime
        import ipaddress
        from cryptography import x509
        from cryptography.x509.verification import PolicyBuilder, Store, VerificationError
        fresh = self.tmp / "strict"
        fresh.mkdir()
        m = tls.prepare(fresh, ["192.168.1.20", "pharmacy-main.local"])
        root, server = (x509.load_pem_x509_certificate(p.read_bytes()) for p in (m.root_cert, m.cert))

        def verify(name, cert=server, ca=root):
            subject = x509.IPAddress(ipaddress.ip_address(name)) if name[0].isdigit() else x509.DNSName(name)
            now = datetime.datetime.now(datetime.timezone.utc)
            PolicyBuilder().store(Store([ca])).time(now).build_server_verifier(subject).verify(cert, [])

        for name in ("192.168.1.20", "pharmacy-main.local", "localhost"):
            verify(name)
            self.assertIsNone(self._handshake(m.cert, m.key, name, root=m.root_cert), name)
        forged, _ = self._mint(["www.example.com"])
        with self.assertRaises(VerificationError):
            verify("www.example.com", x509.load_pem_x509_certificate(forged.read_bytes()),
                   x509.load_pem_x509_certificate(self.m.root_cert.read_bytes()))


class TestTheSecondPort(DBTestCase):
    """The real thing: one app, two listeners, as `manage.py serve` opens them."""

    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                         backup_dir=self.tmp / "backups")

    def _plain(self, app):
        import uvicorn
        port = _free_port()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error",
                                            lifespan="off"))
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        self.assertTrue(srv.started)
        return srv, port

    def test_the_second_port_serves_tls_and_the_plain_port_still_serves_the_device(self):
        mobile = tls.MobileHttps(port=0, material=tls.prepare(self.tmp, ["127.0.0.1"]))
        app = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=mobile)
        plain_srv = None
        try:
            self.assertTrue(mobile.start(app, host="127.0.0.1", log_config=None))
            port = mobile._listener.bound_port
            ctx = ssl.create_default_context(cafile=str(mobile.material.root_cert))
            conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=20)
            conn.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{port}"})
            r = conn.getresponse()
            body = r.read().decode()
            conn.close()
            self.assertEqual(r.status, 200, body)
            self.assertIn('"ok":true', body.replace(" ", ""))
            self.assertIsNone(r.getheader("Strict-Transport-Security"), "no HSTS: the switch must work both ways")

            # the device's own port, unchanged: plain http on loopback, and it answers the launcher's check
            plain_srv, plain_port = self._plain(app)
            c = http.client.HTTPConnection("127.0.0.1", plain_port, timeout=20)
            c.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{plain_port}"})
            r2 = c.getresponse()
            body2 = r2.read().decode()
            c.close()
            self.assertEqual(r2.status, 200, body2)
            self.assertIn("boot_id", body2)               # the local detail the launcher and the tab read
            self.assertIsNone(r2.getheader("Strict-Transport-Security"))
        finally:
            mobile.stop()
            if plain_srv is not None:
                plain_srv.should_exit = True

    def test_a_busy_port_reaches_the_screen_instead_of_a_silent_listener(self):
        first = tls.MobileHttps(port=0, material=tls.prepare(self.tmp, ["127.0.0.1"]))
        app = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=first)
        try:
            self.assertTrue(first.start(app, host="127.0.0.1", log_config=None))
            busy = first._listener.bound_port
            second = tls.MobileHttps(port=busy, material=first.material)
            second_app = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=second)
            self.assertFalse(second.start(second_app, host="127.0.0.1", log_config=None))
            self.assertFalse(second.active)
            self.assertTrue(second.error, "the reason must reach the screen, not only the log")
            self.assertIn(str(busy), second.error)
        finally:
            first.stop()

    def test_a_plain_connection_to_the_tls_port_is_refused(self):
        mobile = tls.MobileHttps(port=0, material=tls.prepare(self.tmp, ["127.0.0.1"]))
        app = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=mobile)
        try:
            self.assertTrue(mobile.start(app, host="127.0.0.1", log_config=None))
            port = mobile._listener.bound_port
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            with self.assertRaises((http.client.HTTPException, OSError)):
                c.request("GET", "/api/health")
                c.getresponse()
        finally:
            mobile.stop()


class TestTheWiring(DBTestCase):
    """`shop_network` decides where the plain listener may bind: on a damaged certificate the shop network gets
    nothing at all, never plain http, and the device keeps its own port."""

    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                         backup_dir=self.tmp / "backups")

    def test_a_damaged_certificate_closes_the_shop_network_instead_of_falling_back_to_plain(self):
        m = tls.prepare(self.tmp, ["127.0.0.1"])
        m.cert.write_bytes(b"damaged")
        app = create_app(self.db, self.s, Purchasing(self.db, self.s))
        host, mobile = tls.shop_network(app, self.tmp, ["127.0.0.1"], port=0, lan_host="127.0.0.1")
        self.assertEqual(host, "127.0.0.1")          # loopback only: the shop network is not served in plain
        self.assertFalse(mobile.active)
        self.assertIsNone(mobile.material)
        self.assertTrue(mobile.error)

    def test_a_good_certificate_opens_the_shop_network(self):
        app = create_app(self.db, self.s, Purchasing(self.db, self.s))
        host, mobile = tls.shop_network(app, self.tmp, ["127.0.0.1"], port=0, lan_host="127.0.0.1")
        try:
            self.assertEqual(host, "127.0.0.1")
            self.assertTrue(mobile.active)
            self.assertIsNone(mobile.error)
        finally:
            mobile.stop()


class TestTheAppOnHttps(APICase):
    """What the screens and the cookie do once the shop network is https."""

    def setUp(self):
        super().setUp()
        self.mobile = tls.MobileHttps(port=8443, material=tls.prepare(self.tmp, ["192.168.1.20"]), active=True)
        self.app = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=self.mobile)
        self.c = TestClient(self.app)

    def test_the_phone_on_https_gets_a_secure_cookie_and_no_hsts(self):
        c = TestClient(self.app, base_url="https://192.168.1.20:8443")
        r = c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("secure", r.headers["set-cookie"].lower())
        self.assertIsNone(r.headers.get("strict-transport-security"),
                          "no HSTS: a year on an address that may be a name blocks going back to plain")

    def test_the_cashier_on_loopback_keeps_a_plain_cookie(self):
        r = self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("secure", r.headers["set-cookie"].lower())
        self.assertIsNone(r.headers.get("strict-transport-security"))

    def test_the_old_plain_address_on_the_shop_network_is_sent_to_https(self):
        c = TestClient(self.app, base_url="http://192.168.1.20:8000", client=("192.168.1.20", 50000),
                       follow_redirects=False)
        r = c.get("/api/health")
        self.assertEqual(r.status_code, 301)
        self.assertEqual(r.headers["location"], "https://192.168.1.20:8443/api/health")

    def test_an_ipv6_phone_is_sent_to_a_url_a_browser_can_read(self):
        """The Host of an IPv6 phone is ``[fe80::1]:8000``; the brackets belong in the redirect too, or the Location
        is ``https://fe80::1:8443/``, which no browser can parse (review 886)."""
        from urllib.parse import urlsplit
        c = TestClient(self.app, base_url="http://[fe80::1]:8000", client=("fe80::1", 50000),
                       follow_redirects=False)
        r = c.get("/api/health")
        self.assertEqual(r.status_code, 301, r.text)
        location = r.headers["location"]
        parts = urlsplit(location)
        self.assertEqual(parts.scheme, "https")
        self.assertEqual(parts.hostname, "fe80::1", location)
        self.assertEqual(parts.port, 8443, location)
        self.assertEqual(parts.path, "/api/health")

    def test_the_device_on_loopback_is_never_redirected(self):
        self.assertEqual(self.c.get("/api/health").status_code, 200)

    def test_the_pc_only_routes_stay_closed_to_a_phone_on_https(self):
        c = TestClient(self.app, base_url="https://192.168.1.20:8443", client=("192.168.1.20", 50000))
        self.assertEqual(c.get("/api/auth/quick-users").status_code, 403)

    def test_a_phone_on_https_cannot_send_a_loopback_host(self):
        c = TestClient(self.app, base_url="https://192.168.1.20:8443", client=("192.168.1.20", 50000))
        r = c.get("/api/health", headers={"Host": "127.0.0.1:8443"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["error"]["code"], "bad_host")

    def test_the_network_screen_prints_the_https_address_and_the_certificate(self):
        from app.api.hostcheck import HostAllowlist
        self.http_login()
        with patch("app.api.app._lan_addresses", return_value=["192.168.1.20"]):
            n = self.c.get("/api/system/network").json()
        self.assertEqual(n["addresses"], ["https://192.168.1.20:8443/"])
        self.assertTrue(n["https_ready"])
        self.assertEqual(n["root_ca_url"], "/api/system/tls/root-ca")
        guard = HostAllowlist(lambda scope, receive, send: None)
        host = n["addresses"][0].split("//", 1)[1].rstrip("/")
        name, port = host.rsplit(":", 1)
        scope = {"type": "http", "headers": [(b"host", host.encode())], "server": (name, int(port))}
        self.assertTrue(guard.allowed(scope), "the printed address must be one the program answers")

    def test_the_network_screen_names_a_skipped_host_name(self):
        self.http_login()
        self.mobile.material = tls.prepare(self.tmp, ["pharmacy.example.com", "192.168.1.20"])
        with patch("app.api.app._lan_addresses", return_value=["192.168.1.20"]):
            n = self.c.get("/api/system/network").json()
        self.assertEqual(n["https_skipped"], ["pharmacy.example.com"])
        self.assertEqual(n["addresses"], ["https://192.168.1.20:8443/"])

    def test_the_owner_downloads_the_certificate_authority(self):
        self.http_login()
        r = self.c.get("/api/system/tls/root-ca")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, self.mobile.material.root_cert.read_bytes())
        self.assertIn("application/x-x509-ca-cert", r.headers["content-type"])
        self.assertIn("pharmacy-root-ca.crt", r.headers["content-disposition"])

    def test_the_certificate_authority_is_not_served_without_a_sign_in(self):
        self.assertIn(self.c.get("/api/system/tls/root-ca").status_code, (401, 403))


class TestSwitchingHttpsOnAndOff(APICase):
    """Codex on 886: a browser refuses to let a plain http response replace a Secure cookie of the same name, so a
    phone that signed in over https and then met https turned off looked signed in and got 401. Two names."""

    def setUp(self):
        super().setUp()
        self.mobile = tls.MobileHttps(port=8443, material=tls.prepare(self.tmp, ["192.168.1.20"]), active=True)
        self.https_app = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=self.mobile)
        self.plain_app = create_app(self.db, self.s, Purchasing(self.db, self.s))   # https switched off
        self.phone_https = TestClient(self.https_app, base_url="https://192.168.1.20:8443",
                                      client=("192.168.1.20", 50000))
        self.phone_plain = TestClient(self.plain_app, base_url="http://192.168.1.20:8000",
                                      client=("192.168.1.20", 50000))

    def _sign_in(self, c):
        r = c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def test_https_then_off_then_plain_signs_in_and_works(self):
        r = self._sign_in(self.phone_https)
        self.assertIn("pharm_sid_s=", r.headers["set-cookie"])
        # the Secure cookie stays in the phone's jar; the plain connection writes a different name and works
        r2 = self._sign_in(self.phone_plain)
        self.assertIn("pharm_sid=", r2.headers["set-cookie"])
        self.assertNotIn("secure", r2.headers["set-cookie"].lower())
        self.assertEqual(self.phone_plain.get("/api/me").status_code, 200)

    def test_plain_then_on_then_https_signs_in_and_works(self):
        r = self._sign_in(self.phone_plain)
        self.assertIn("pharm_sid=", r.headers["set-cookie"])
        r2 = self._sign_in(self.phone_https)
        self.assertIn("pharm_sid_s=", r2.headers["set-cookie"])
        self.assertIn("secure", r2.headers["set-cookie"].lower())
        self.assertEqual(self.phone_https.get("/api/me").status_code, 200)

    def test_the_plain_session_does_not_come_back_after_a_secure_sign_in(self):
        """The failure the review measured: sign in over http, switch https on, sign in again (the first token is
        still in the phone's jar), switch off, open http again — and the phone must not be the first session.

        A browser keeps a non-Secure cookie over https, so the only thing that can stop the first session coming
        back is the response that writes the secure cookie clearing the plain name in the same breath."""
        first = self.phone_plain.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(first.status_code, 200, first.text)
        old_token = self.phone_plain.cookies.get("pharm_sid")
        self.assertTrue(old_token)
        self.assertEqual(self.phone_plain.get("/api/me").status_code, 200)      # that session is live
        second = self.phone_https.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(self.phone_https.cookies.get("pharm_sid_s"), old_token)
        headers = second.headers.get_list("set-cookie")
        self.assertTrue(any(h.startswith("pharm_sid=") and ("Max-Age=0" in h or "expires" in h.lower())
                            for h in headers),
                        "the secure sign-in must clear the plain name: " + repr(headers))
        # what the browser is left with after that response
        self.phone_plain.cookies.delete("pharm_sid")
        self.assertEqual(self.phone_plain.get("/api/me").status_code, 401)

    def test_a_sign_in_ends_the_session_the_phone_carried_on_the_other_connection(self):
        """Review 886: a token from an older http sign-in stayed live after the https sign-in replaced its cookie."""
        self._sign_in(self.phone_plain)
        old_token = self.phone_plain.cookies.get("pharm_sid")
        self.assertEqual(self.phone_plain.get("/api/me").status_code, 200)
        # a browser keeps the non-Secure cookie across the switch, so the https sign-in carries both names
        self.phone_https.cookies.set("pharm_sid", old_token, domain="192.168.1.20", path="/")
        self._sign_in(self.phone_https)
        self.assertEqual(self.phone_plain.get("/api/me").status_code, 401, "the older session must be ended")
        r = self.phone_plain.get("/api/me", headers={"Authorization": "Bearer " + old_token})
        self.assertEqual(r.status_code, 401)

    def test_logout_revokes_both_tokens_when_both_are_carried(self):
        """Two live sessions in one jar (the phone signed in on both connections): signing out ends both, not only
        the name this request read."""
        from app.core import accounts
        t1 = accounts.login(self.db, "owner", OWNER_PW)["token"]
        t2 = accounts.login(self.db, "owner", OWNER_PW)["token"]
        self.phone_https.cookies.set("pharm_sid", t1, domain="192.168.1.20", path="/")
        self.phone_https.cookies.set("pharm_sid_s", t2, domain="192.168.1.20", path="/")
        for token in (t1, t2):
            self.assertEqual(self.phone_https.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code,
                             200)
        r = self.phone_https.post("/api/auth/logout", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        for token in (t1, t2):
            self.assertEqual(self.phone_https.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code,
                             401)

    def test_logout_with_a_bearer_and_no_csrf_header_still_signs_out(self):
        """An API client signs out with a bearer token, not a cookie: a browser cannot forge that, so the CSRF
        header was never asked for on that path. Asking for it broke every such client (review 886)."""
        from app.core import accounts
        token = accounts.login(self.db, "owner", OWNER_PW)["token"]
        self.assertEqual(self.phone_https.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code,
                         200)
        r = self.phone_https.post("/api/auth/logout", headers={"Authorization": "Bearer " + token})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.phone_https.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code,
                         401)

    def test_the_secure_override_is_not_applied_on_a_plain_connection(self):
        """PHARM_COOKIE_SECURE=1 over http would write a Secure cookie no browser sends back (review 886)."""
        from dataclasses import replace as _replace
        plain = create_app(self.db, _replace(self.s, cookie_secure=True), Purchasing(self.db, self.s))
        c = TestClient(plain, base_url="http://192.168.1.20:8000", client=("192.168.1.20", 50000))
        r = c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("pharm_sid=", r.headers["set-cookie"])
        self.assertNotIn("secure", r.headers["set-cookie"].lower())
        self.assertEqual(c.get("/api/me").status_code, 200)

    def test_logout_clears_both_names(self):
        self._sign_in(self.phone_https)
        r = self.phone_https.post("/api/auth/logout", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        cleared = r.headers.get_list("set-cookie")
        for name in ("pharm_sid", "pharm_sid_s"):
            self.assertTrue(any(c.startswith(name + "=") and ("Max-Age=0" in c or "expires" in c.lower())
                                for c in cleared), name)
        self.assertEqual(self.phone_https.get("/api/me").status_code, 401)

    def test_logout_leaves_the_device_bound_to_its_drawer(self):
        """Codex P1 on 886: the owner binds the second till, signs out, and the cashier signs in on it. The drawer's
        cookie says which device this is, not who is signed in, so signing out never takes it away."""
        for phone in (self.phone_https, self.phone_plain):
            self._sign_in(phone)
            made = phone.post("/api/settings/registers", json={"name": f"درج {phone.base_url.scheme}"}, headers=H)
            self.assertIn(made.status_code, (200, 201), made.text)
            rid = max(r["id"] for r in phone.get("/api/settings/registers").json()["registers"])
            bound = phone.post("/api/settings/registers/bind", json={"register_id": rid}, headers=H)
            self.assertEqual(bound.status_code, 200, bound.text)
            r = phone.post("/api/auth/logout", headers=H)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse([c for c in r.headers.get_list("set-cookie") if c.startswith("pharm_register")])
            self._sign_in(phone)
            self.assertEqual(phone.get("/api/settings/registers").json()["current"]["id"], rid)

    def test_a_drawer_bound_over_https_is_still_this_drawer_when_https_is_off(self):
        """Codex P2 on 886: a phone or a second till bound over https kept its drawer in a Secure cookie only, so
        switching https off left the device with no drawer and the shift refused."""
        self._sign_in(self.phone_https)
        made = self.phone_https.post("/api/settings/registers", json={"name": "درج الموبايل"}, headers=H)
        self.assertEqual(made.status_code, 201, made.text)
        rid = max(r["id"] for r in self.phone_https.get("/api/settings/registers").json()["registers"])
        bound = self.phone_https.post("/api/settings/registers/bind", json={"register_id": rid}, headers=H)
        self.assertEqual(bound.status_code, 200, bound.text)
        # what a browser would carry to the plain address: every cookie that is not Secure
        kept = {}
        for line in bound.headers.get_list("set-cookie"):
            name, value = line.split(";")[0].split("=", 1)
            if "secure" not in line.lower() and "max-age=0" not in line.lower():
                kept[name] = value
        self.assertEqual(set(kept), {"pharm_register"})
        self._sign_in(self.phone_plain)
        self.phone_plain.cookies.set("pharm_register", kept["pharm_register"], domain="192.168.1.20", path="/")
        self.assertEqual(self.phone_plain.get("/api/settings/registers").json()["current"]["id"], rid)

    def test_the_screen_is_told_the_plain_port_to_go_back_to(self):
        self.mobile.plain_port = 8123
        self._sign_in(self.phone_https)
        self.assertEqual(self.phone_https.get("/api/system/network").json()["plain_port"], 8123)


    def test_an_old_https_session_never_comes_back_when_https_is_switched_on_again(self):
        """Codex P1 on 886: the owner signs in on a phone over https and switches https off; a cashier signs in on the
        same phone over the plain address, which neither sees nor can delete the owner's Secure cookie. When https
        comes back, that cookie must open nothing."""
        self._sign_in(self.phone_https)
        self.assertEqual(self.phone_https.get("/api/me").status_code, 200)
        desk = TestClient(self.https_app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
        self._sign_in(desk)
        for on in (False, True):
            r = desk.put("/api/system/network", json={"lan": True, "https": on}, headers=H)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self.phone_https.get("/api/me").status_code, 401, f"https={on}")
            self.assertEqual(desk.get("/api/me").status_code, 200, "the till itself stays signed in")
            self._sign_in(self.phone_https)            # a new sign-in works, and the next switch ends it too

    def test_turning_the_network_on_or_off_alone_ends_no_session(self):
        self._sign_in(self.phone_https)
        desk = TestClient(self.https_app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
        self._sign_in(desk)
        now = desk.get("/api/system/network").json()["https"]
        r = desk.put("/api/system/network", json={"lan": True, "https": now}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.phone_https.get("/api/me").status_code, 200)


class TestTheKillSwitch(APICase):
    """`https: false` goes back to the plain address exactly as it was before 21/12."""

    def test_without_https_the_program_behaves_as_before(self):
        c = TestClient(self.app, base_url="http://192.168.1.20:8000", client=("192.168.1.20", 50000))
        self.assertEqual(c.get("/api/health").status_code, 200)
        self.http_login()
        with patch("app.api.app._lan_addresses", return_value=["192.168.1.20"]):
            n = self.c.get("/api/system/network").json()
        self.assertFalse(n["https_ready"])
        self.assertEqual(n["addresses"], ["http://192.168.1.20:80/"])

    def test_the_switch_is_remembered(self):
        self.http_login()
        r = self.c.put("/api/system/network", json={"lan": True, "https": False}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["https"])
        again = self.c.get("/api/system/network").json()
        self.assertTrue(again["lan"])
        self.assertFalse(again["https"])
        (self.s.data_dir / "network.json").unlink()          # a fresh install: https on
        self.assertTrue(self.c.get("/api/system/network").json()["https"])

    def test_a_shop_network_that_was_already_on_before_this_update_starts_with_https_off(self):
        """Review 21/12: that pharmacy is selling from its phones over plain http today. Switching it to https
        by itself would stop the phones (the certificate is not on them yet) with no word about why, so it
        starts off and the owner turns it on from the screen."""
        import json
        self.http_login()
        (self.s.data_dir / "network.json").write_text(json.dumps({"lan": True}), encoding="utf-8")
        n = self.c.get("/api/system/network").json()
        self.assertTrue(n["lan"])
        self.assertFalse(n["https"])
        # the program's own reading of the same file agrees, so the listener stays closed until he presses it
        import manage
        self.assertEqual(manage._network_prefs(self.s), {"lan": True, "https": False})
        r = self.c.put("/api/system/network", json={"https": True}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["https"])
        self.assertTrue(r.json()["lan"])                     # turning https on does not touch the LAN switch
        self.assertEqual(manage._network_prefs(self.s), {"lan": True, "https": True})


if __name__ == "__main__":
    unittest.main()
