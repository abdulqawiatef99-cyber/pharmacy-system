"""SD-04: a guessing run from one machine is stopped at the machine, and the account is never locked.

The rule (owner decision 09/12 16:24): over the network, per (address, account) 10 a minute and the eleventh is
a hard 429, and per address 50 a minute. This PC itself (loopback with nothing in front of it) is never locked
out and is never held to the pair budget, but it is not left without a ceiling either: 200 wrong passwords a
minute, then a 429 that lifts by itself when the minute is over - a brake, not a lock - so the person at the
counter waits out a minute at worst. The account itself is never locked. A loopback peer that arrived behind a
proxy header is a remote client and is counted like one.
The owner's screen shows one line per (account, address, minute) with the number of tries, not a line per try.

Synthetic data only."""
import time
import unittest
from datetime import date
from unittest.mock import patch

from starlette.testclient import TestClient

from app.api import app as app_mod
from app.core import audit, people, security
from app.core.errors import ValidationFailed
from tests.test_api import APICase, H, OWNER_PW

REMOTE = ("192.168.1.50", 50000)
LOCAL = ("127.0.0.1", 50000)


class TestAddressBudget(APICase):
    def wrong(self, client, i):
        return client.post("/api/auth/login",
                           json={"username": "owner", "password": f"Wrong-Pass-{i:03d}"}, headers=H)

    def test_fifty_wrong_passwords_from_one_address_end_in_429(self):
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        codes = []
        for i in range(50):
            codes.append(self.wrong(c, i).status_code)
        self.assertEqual(codes[0], 401)                       # under the budget: the normal refusal
        self.assertTrue(all(x == 429 for x in codes[10:]), codes)   # over the pair budget: refused, before the hash
        # the owner's review screen: one line for the address in this minute, carrying the number of tries
        today = date.today().isoformat()
        rows = [r for r in audit.listing(self.db, self.ctx, today, today)["rows"]
                if r["action"] == "auth.login_failed" and r.get("ip") == REMOTE[0]]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["attempts"], 10)             # the 40 later ones never reached the hash

    def test_the_owners_own_pc_signs_in_while_the_address_is_blocked(self):
        remote = TestClient(self.app, client=REMOTE)
        self.addCleanup(remote.close)
        for i in range(25):
            self.wrong(remote, i)
        self.assertEqual(self.wrong(remote, 99).status_code, 429)
        local = TestClient(self.app, client=LOCAL)
        self.addCleanup(local.close)
        r = local.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)          # one sign-in is nowhere near the 200: the account is not locked

    def test_a_colleague_on_the_same_address_is_not_slowed(self):
        # The product bug the manager named: one address, one budget, so a cashier's typos punished the next
        # cashier. The pair budget is per (address, account); the colleague's own pair is untouched.
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        for i in range(12):
            self.wrong(c, i)                                      # the same account, 12 times: over its 10
        self.assertEqual(self.wrong(c, 12).status_code, 429)
        other = c.post("/api/auth/login", json={"username": "cashier2", "password": "Wrong-Pass-001"}, headers=H)
        self.assertEqual(other.status_code, 401, other.text)       # a different account: counted, not blocked

    def test_walking_through_accounts_hits_the_address_ceiling(self):
        # The pair budget alone would let one machine try 10 passwords on every account in turn. The address
        # ceiling above it (50 a minute) is what stops that.
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        codes = []
        for n in ("u%02d" % k for k in range(10)):
            for i in range(6):
                codes.append(c.post("/api/auth/login",
                                    json={"username": n, "password": f"Wrong-Pass-{i:03d}"},
                                    headers=H).status_code)
        self.assertEqual(codes[:50], [401] * 50, codes[45:])       # 50 tries across ten accounts: allowed
        self.assertEqual(codes[50], 429, codes[45:])               # the 51st: the address is over its ceiling

    def test_the_owners_own_pc_has_a_ceiling_that_lifts_by_itself(self):
        # Owner decision 09/12 16:24: this PC is never locked out, and it is not left without a ceiling either.
        # 200 wrong passwords a minute are answered 401, the 201st is a 429, and the minute over the same PC is
        # back - a brake, not a lock. The account itself is never locked: the right password signs in from the
        # network while this PC is in its minute, and from this PC as soon as the minute is over.
        local = TestClient(self.app, client=LOCAL)
        self.addCleanup(local.close)
        codes = [local.post("/api/auth/login",
                            json={"username": "owner", "password": f"Wrong-Pass-{i:03d}"},
                            headers=H).status_code for i in range(201)]
        self.assertEqual(codes[:200], [401] * 200, codes[195:])    # under the ceiling: the normal refusal
        self.assertEqual(codes[200], 429, codes[195:])             # the 201st: this machine is over its minute
        self.assertEqual(codes.count(429), 1, codes[195:])          # and only that one: 200 got through, not 199
        remote = TestClient(self.app, client=REMOTE)
        self.addCleanup(remote.close)
        r = remote.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)               # the account is not locked, only this PC's minute
        # the minute over (the clock moved on, the way a real minute would), the same PC signs in again
        with patch.object(app_mod.RateLimiter, "_now", lambda self: time.time() + 61):
            r = local.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)               # the ceiling lifted by itself: nothing to undo

    def test_loopback_behind_a_proxy_is_counted(self):
        # A local reverse proxy shows up as 127.0.0.1 and carries the real browser in a proxy header. The
        # exemption is loopback AND no proxy headers, the same test ctx_of uses for `local`, so a remote
        # guess through a local proxy is counted like any other address.
        proxied = TestClient(self.app, client=LOCAL)
        self.addCleanup(proxied.close)
        hdr = {**H, "x-forwarded-for": "10.9.8.7"}
        codes = [proxied.post("/api/auth/login",
                              json={"username": "owner", "password": f"Wrong-Pass-{i:03d}"},
                              headers=hdr).status_code for i in range(25)]
        self.assertEqual(codes[0], 401, codes)
        self.assertEqual(codes[-1], 429, codes)


if __name__ == "__main__":
    unittest.main()
