"""A phone opens the program from a square code on the PC's screen (owner 23/12/2026: nobody types an address).

The code itself, square by square against another program's (reportlab, a test-only library); the small page it opens, which
is all that the shop network gets in plain; the ticket that hands the certificate over; the certificate that follows the PC
when the router gives it another address; and Windows' question, asked only on the PC's own screen. Invented addresses."""
import json
import socket
import ssl
import unittest
from dataclasses import replace
from unittest.mock import patch

from starlette.testclient import TestClient

from app.api.app import create_app
from app.core import phone_link, qr, tls
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase, H

IP, PHONE = "192.168.1.20", "192.168.1.55"
ANDROID = "Mozilla/5.0 (Linux; Android 14; SM-A155F) AppleWebKit/537.36 Chrome/140.0.0.0 Mobile Safari/537.36"
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Version/18.1 Mobile/15E148 Safari/604.1"


class TestTheSquareCode(unittest.TestCase):
    def test_every_square_is_the_one_another_program_draws(self):
        from reportlab.graphics.barcode import qrencoder as other
        texts = [f"http://{IP}:8000/phone?k={'aB3-_' * n}" for n in (0, 4, 9, 20, 35)] + ["x", "y" * 14, "z" * 213]
        sizes = set()
        for text in texts:
            mine = qr.matrix(text)
            version = (len(mine) - 17) // 4
            sizes.add(version)
            theirs = []
            for mask in range(8):               # the choice among the eight masks is free: any reader takes any of them
                code = other.QRCode(version, other.QRErrorCorrectLevel.M)
                code.addData(text)
                code.makeImpl(False, mask)
                theirs.append([[int(bool(v)) for v in row] for row in code.modules])
            self.assertIn(mine, theirs, (version, text[:40]))
        self.assertGreaterEqual(len(sizes), 5, sizes)

    def test_what_is_too_long_is_refused_and_never_cut(self):
        with self.assertRaises(ValueError):
            qr.matrix("z" * 214)


class PhoneCase(APICase):
    def setUp(self):
        super().setUp()
        self.name = patch.object(phone_link, "local_name", return_value="cashier-pc.local")
        self.name.start()
        self.addCleanup(self.name.stop)
        lan = patch("app.api.app._lan_addresses", return_value=[IP])
        lan.start()
        self.addCleanup(lan.stop)
        (self.tmp / "network.json").write_text('{"lan": true, "https": true}', encoding="utf-8")
        self.mobile = tls.MobileHttps(port=8443, plain_port=8000, material=tls.prepare(self.tmp, [IP, "cashier-pc.local"]), active=True)
        self.shop = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=self.mobile)
        self.pc = TestClient(self.shop, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
        self.phone = TestClient(self.shop, base_url=f"http://{IP}:8000", client=(PHONE, 50001), headers={"User-Agent": ANDROID})

    def code(self) -> dict:
        self.http_login(client=self.pc)
        n = self.pc.get("/api/system/network").json()
        self.assertEqual(len(n["codes"]), 1, n)
        return n["codes"][0]


class TestTheCodeAndThePageItOpens(PhoneCase):
    def test_the_pcs_name_is_an_address_of_the_shop_network_only(self):
        ask = lambda arrived, client: TestClient(self.shop, base_url=f"http://{arrived}:8000", client=(client, 50002)).get(
            "/phone", headers={"Host": "cashier-pc.local:8000"}, follow_redirects=False).status_code
        self.assertEqual((ask(IP, PHONE), ask("127.0.0.1", "127.0.0.1"), ask("26.1.2.3", "26.1.2.4")), (200, 403, 403))

    def test_the_code_holds_the_address_the_host_check_answers(self):
        c = self.code()
        self.assertTrue(c["url"].startswith(f"http://{IP}:8000/phone?k="), c["url"])
        self.assertEqual(c["rows"], qr.rows(c["url"]))
        self.assertEqual(self.phone.get(c["url"]).status_code, 200)

    def test_the_page_is_plain_and_has_nothing_of_the_pharmacy(self):
        r = self.phone.get(self.code()["url"], follow_redirects=False)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("set-cookie", r.headers)
        self.assertNotIn("صيدلية الاختبار", r.text)
        self.assertIn("connect-src https:", r.headers["content-security-policy"])
        self.assertIn("default-src 'none'", r.headers["content-security-policy"])
        self.assertIn(f'content="https://cashier-pc.local:8443/ https://{IP}:8443/"', r.text)      # the name first
        for name in ("phone.css", "phone.js"):
            self.assertEqual(self.phone.get(f"/phone/{name}", follow_redirects=False).status_code, 200)

    def test_everything_else_still_goes_to_the_secure_connection(self):
        for path in ("/", "/api/me", "/static/app.js", "/phones", "/phonebook/x"):
            r = self.phone.get(path, follow_redirects=False)
            self.assertEqual((r.status_code, r.headers["location"]), (301, f"https://{IP}:8443{path}"))

    def test_the_certificate_is_handed_over_with_the_code_only(self):
        url = self.code()["url"]
        ticket = url.split("k=")[1]
        r = self.phone.get(f"/phone/ca.crt?k={ticket}")
        self.assertEqual((r.status_code, r.content), (200, self.mobile.material.root_cert.read_bytes()))
        self.assertIn("attachment", r.headers["content-disposition"])
        r = self.phone.get(f"/phone/ca.crt?k={ticket}", headers={"User-Agent": IPHONE})
        self.assertIn("inline", r.headers["content-disposition"])                    # an iPhone installs what it shows
        for bad in ("", "?k=", "?k=wrong", f"?k={ticket[:-1]}", f"?k={ticket}x"):
            self.assertEqual(self.phone.get(f"/phone/ca.crt{bad}").status_code, 404, bad)
        for name in ("root-ca.key", "server.key", "app.js", "..%2f..%2fdata%2ftls%2froot-ca.key"):
            self.assertEqual(self.phone.get(f"/phone/{name}?k={ticket}").status_code, 404, name)
        self.assertNotIn("/phone/ca.crt", self.phone.get("/phone").text)             # a page without a code offers none

    def test_a_ticket_ends_after_a_quarter_of_an_hour_and_is_renewed_before_it(self):
        now = [1000.0]
        link = phone_link.PhoneLink(clock=lambda: now[0])
        first = link.ticket()
        self.assertEqual(link.ticket(), first)
        now[0] += phone_link.TICKET_S - phone_link.RENEW_S + 1
        second = link.ticket()
        self.assertNotEqual(second, first)
        self.assertTrue(link.valid(first) and link.valid(second))       # the one just scanned still works
        now[0] += phone_link.RENEW_S
        self.assertEqual((link.valid(first), link.valid(second), link.valid(""), link.valid(None)), (False, True, False, False))

    def test_no_code_without_the_right_and_none_while_the_network_is_off(self):
        self.assertEqual(self.phone.get(f"https://{IP}:8443/api/system/network").status_code, 401)
        self.http_login(client=self.pc)
        (self.tmp / "network.json").write_text('{"lan": false}', encoding="utf-8")
        self.assertEqual(self.pc.get("/api/system/network").json()["codes"], [])

    def test_the_pcs_screen_sees_the_first_phone_that_arrives(self):
        c = self.code()
        self.assertEqual(self.pc.get("/api/system/network").json()["phones"], [])     # the PC itself is no phone
        self.phone.get(c["url"])
        self.phone.get("/", follow_redirects=False)
        seen = self.pc.get("/api/system/network").json()["phones"]
        self.assertEqual([(p["ip"], p["kind"]) for p in seen], [(PHONE, "android")])

    def test_the_pcs_name_is_answered_and_is_in_the_certificate(self):
        secure = TestClient(self.shop, base_url=f"https://{IP}:8443", client=(PHONE, 50001))
        for name, want in (("cashier-pc.local", 200), ("other-pc.local", 403), ("cashier-pc", 403), ("cashier-pc.local.example.com", 403)):
            self.assertEqual(secure.get("/api/health", headers={"Host": f"{name}:8443"}).status_code, want, name)
        vpn = TestClient(self.shop, base_url="https://26.1.2.3:8443", client=("26.9.9.9", 50001))
        self.assertEqual(vpn.get("/api/health", headers={"Host": "cashier-pc.local:8443"}).status_code, 403)
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(self.mobile.material.cert.read_bytes())
        self.assertTrue(tls.covers(cert, ["cashier-pc.local", IP]))

    def test_with_the_plain_connection_the_page_opens_the_plain_address(self):
        plain = create_app(self.db, self.s, Purchasing(self.db, self.s), mobile_https=replace(self.mobile, active=False))
        page = TestClient(plain, base_url=f"http://{IP}:8000", client=(PHONE, 50001)).get("/phone").text
        self.assertIn(f'name="phone-ways" content="http://{IP}:8000/"', page)
        self.assertIn('name="phone-secure" content=""', page)


class TestWindowsQuestion(PhoneCase):
    def test_it_is_asked_on_this_pc_only_and_written_down_after_a_yes(self):
        self.code()
        count = lambda: self.db.one("SELECT count(*) n FROM audit_log WHERE action='system.network_windows'")["n"]    # noqa: E731
        with patch.object(phone_link, "ask_windows", return_value=False) as ask:
            self.assertEqual(self.pc.post("/api/system/network/windows", json={}, headers=H).json(), {"ok": False})
            ask.assert_called_once_with((8000, 8443))
        self.assertEqual(count(), 0)
        with patch.object(phone_link, "ask_windows", return_value=True):
            self.assertEqual(self.pc.post("/api/system/network/windows", json={}, headers=H).json(), {"ok": True})
        self.assertEqual(count(), 1)
        secure = TestClient(self.shop, base_url=f"https://{IP}:8443", client=(PHONE, 50001))
        self.http_login(client=secure)
        with patch.object(phone_link, "ask_windows", return_value=True) as ask:
            self.assertEqual(secure.post("/api/system/network/windows", json={}, headers=H).status_code, 403)
            ask.assert_not_called()

    def test_the_rule_opens_two_ports_to_the_same_network_and_nothing_else(self):
        command = phone_link.firewall_command((8000, 8443))
        self.assertTrue(command.endswith(' dir=in action=allow protocol=TCP localport=8000,8443 profile=any remoteip=localsubnet'), command)
        self.assertEqual(command.count(f'name="{phone_link.RULE}"'), 2)               # the old one goes, one stays
        with self.assertRaises(ValueError):
            phone_link.firewall_command(("8000 & calc",))

    def test_a_pc_name_that_cannot_stand_in_an_address_gives_none(self):
        self.name.stop()
        try:
            for host, want in (("DESKTOP-AB12.shop.lan", "desktop-ab12.local"), ("كاشير", None), ("localhost", None), ("a b", None), ("-x", None)):
                with patch("socket.gethostname", return_value=host):
                    self.assertEqual(phone_link.local_name(), want, host)
        finally:
            self.name.start()


class TestTheCertificateFollowsThePC(APICase):
    def served(self, port) -> bytes:
        ctx = ssl.create_default_context(cafile=str(self.tmp / "tls" / tls.ROOT_CERT))
        with socket.create_connection(("127.0.0.1", port), timeout=10) as raw, ctx.wrap_socket(raw, server_hostname="localhost") as s:
            return s.getpeercert(binary_form=True)

    def test_a_new_address_gets_a_certificate_while_the_program_runs(self):
        from cryptography import x509
        mobile = tls.MobileHttps(port=0, material=tls.prepare(self.tmp, [IP]))
        self.assertTrue(mobile.start(self.app, host="127.0.0.1"))
        self.addCleanup(mobile.stop)
        port, root = mobile._listener.bound_port, (self.tmp / "tls" / tls.ROOT_CERT).read_bytes()
        before = self.served(port)
        self.assertFalse(mobile.follow(self.tmp, [IP]), "nothing changed")
        self.assertEqual(self.served(port), before)
        self.assertTrue(mobile.follow(self.tmp, ["192.168.1.77"]))
        after = x509.load_der_x509_certificate(self.served(port))       # a new connection, and the client trusts the same root
        self.assertTrue(tls.covers(after, ["192.168.1.77"]))
        self.assertEqual((self.tmp / "tls" / tls.ROOT_CERT).read_bytes(), root, "a phone would have to trust a new one")
        self.assertFalse(mobile.follow(self.tmp, ["26.1.2.3"]))         # an address that is not the shop's changes nothing


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch(), p = await b.newPage({ viewport: { width: 1366, height: 768 } }), out = {};
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const real = await p.evaluate(async () => (await fetch('/api/system/network')).json());
  let state = { ...real, lan: false, https: false, https_ready: false, codes: [], phones: [] }; const put = [];
  await p.route('**/api/system/network', async (r) => {
    if (r.request().method() === 'PUT') { put.push(r.request().postDataJSON()); state = { ...real, lan: true, https: true, https_ready: true, can_ask_windows: true }; }
    await r.fulfill({ json: state }); });
  await p.goto(base + '/#/system'); await p.reload(); await p.waitForSelector('#lanOn');
  out.first = await p.evaluate(() => document.querySelectorAll('#lanBox .lan-steps button').length);
  await p.click('#lanOn'); await p.waitForSelector('.qr');
  out.put = put; out.steps = await p.evaluate(() => [...document.querySelectorAll('.lan-steps > li')].map((l) => l.className));
  // the program's own reader reads what stands on the screen
  out.read = await p.evaluate(async () => { const img = new Image();
    img.src = 'data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(new XMLSerializer().serializeToString(document.querySelector('.qr'))))); await img.decode();
    const c = document.createElement('canvas'); c.width = c.height = 260; c.getContext('2d').drawImage(img, 0, 0, 260, 260); return PharmBarcode.detectFrame(c); });
  out.url = real.codes[0].url;
  state = { ...state, phones: [{ ip: '192.168.1.55', kind: 'android', ago: 3 }] };         // a phone arrives: the screen says so by itself
  await p.waitForFunction(() => document.querySelectorAll('.lan-steps > li.done').length === 3, null, { timeout: 20000 });
  out.arrived = await p.evaluate(() => document.querySelector('#lanBox').innerText.includes('وصل هاتف إلى البرنامج'));
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheStepsAtThePC(PhoneCase):
    def test_one_press_then_the_code_then_the_phone_is_seen(self):
        self.app = self.shop
        self.mobile.active = False                # the browser of this test stands on 127.0.0.1, whatever the port
        with patch.object(tls.MobileHttps, "active", True, create=True):
            out = run_node(self, SCREEN, "owner", OWNER_PW)
        self.assertEqual(out["first"], 1, "one button to begin with")
        self.assertEqual(out["put"], [{"lan": True, "https": True}])
        self.assertEqual(out["steps"], ["done", "", ""])
        self.assertEqual(out["read"], [{"raw": out["url"], "format": "qr_code"}])
        self.assertTrue(out["arrived"])


if __name__ == "__main__":
    unittest.main()
