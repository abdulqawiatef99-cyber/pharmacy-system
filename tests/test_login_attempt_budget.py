"""SD-04: a guessing run from one machine is stopped at the machine, and the account is never locked.

The rule (owner decision 09/12 16:24, tightened to 5 by the owner's own decision 09/12 20:39): over the
network, per (address, account) 5 a minute and the sixth is a hard 429, and per address 50 a minute. This PC
itself (loopback with nothing in front of it) is never locked out and is never held to the pair budget, but it
is not left without a ceiling either: 200 wrong passwords a minute, then a 429 that lifts by itself when the
minute is over - a brake, not a lock - so the person at the counter waits out a minute at worst. The account
itself is never locked. A loopback peer that arrived behind a proxy header is a remote client and is counted
like one.
The owner's screen shows one line per (account, address, minute) with the number of tries, not a line per try.

Synthetic data only."""
import threading
import time
import unittest
from datetime import date
from unittest.mock import patch

from starlette.testclient import TestClient

from app.api import app as app_mod
from app.core import audit, people, security
from app.core.errors import ValidationFailed
from tests.test_api import APICase, H, OWNER_PW
from app.core.clock import local_today

REMOTE = ("192.168.1.50", 50000)
LOCAL = ("127.0.0.1", 50000)


class TestAddressBudget(APICase):
    def wrong(self, client, i):
        return client.post("/api/auth/login",
                           json={"username": "owner", "password": f"Wrong-Pass-{i:03d}"}, headers=H)

    def test_fifty_wrong_passwords_from_one_address_end_in_429(self):
        # The screen keeps one line per minute: a run that crosses a minute boundary rightly shows two lines
        # (CI 10/12/2026 01:43:59 -> 01:44:00). Start at the top of a minute when the current one is nearly over.
        second = time.localtime().tm_sec
        if second >= 45:
            time.sleep(61 - second)
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        codes = []
        for i in range(50):
            codes.append(self.wrong(c, i).status_code)
        self.assertEqual(codes[0], 401)                       # under the budget: the normal refusal
        self.assertTrue(all(x == 429 for x in codes[5:]), codes)    # over the pair budget: refused, before the hash
        # the owner's review screen: one line for the address in this minute, carrying the number of tries
        today = local_today().isoformat()
        rows = [r for r in audit.listing(self.db, self.ctx, today, today)["rows"]
                if r["action"] == "auth.login_failed" and r.get("ip") == REMOTE[0]]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["attempts"], 5)              # the 45 later ones never reached the hash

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
            self.wrong(c, i)                                      # the same account, 12 times: over its 5
        self.assertEqual(self.wrong(c, 12).status_code, 429)
        other = c.post("/api/auth/login", json={"username": "cashier2", "password": "Wrong-Pass-001"}, headers=H)
        self.assertEqual(other.status_code, 401, other.text)       # a different account: counted, not blocked

    def test_walking_through_accounts_hits_the_address_ceiling(self):
        # The pair budget alone would let one machine try 5 passwords on every account in turn. The address
        # ceiling above it (50 a minute) is what stops that. Each account is tried exactly 5 times, so the pair
        # budget never fires here and the only thing that can refuse is the ceiling; the 51st try is aimed at a
        # fresh account, so its pair is clean and the ceiling alone answers.
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        codes = []
        for n in ("u%02d" % k for k in range(10)):
            for i in range(5):
                codes.append(c.post("/api/auth/login",
                                    json={"username": n, "password": f"Wrong-Pass-{i:03d}"},
                                    headers=H).status_code)
        self.assertEqual(codes[:50], [401] * 50, codes[45:])       # 50 tries across ten accounts: allowed
        last = c.post("/api/auth/login", json={"username": "u10", "password": "Wrong-Pass-000"}, headers=H)
        self.assertEqual(last.status_code, 429, last.text)          # the 51st: the address is over its ceiling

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


class TestABurstOfSignInsAtOnce(APICase):
    """Codex P1 on app/api/app.py:888: moving from "ask the budget, then record after the password was hashed"
    to "reserve the attempt before the request queues on the password workers" had no test a burst could fail.
    The older tests sign in one after another, so they pass on both flows.

    Here the sign-ins leave at the same instant, both password workers are held inside the password check, and
    the test counts how many got that far: the budget has to stop the rest. Run against the flow before the
    change (7849abab) both tests fail - every request in the burst saw the same free attempts and queued for the
    hash; the pair one reported twenty reaching the check where the budget is five.

    Synthetic data only."""

    PAIR_LIMIT = 5         # SD-04a: five wrong passwords a minute on one (address, account)
    ADDRESS_LIMIT = 50     # SD-04a: fifty a minute on one address
    ACCOUNTS = 12          # enough accounts to reach the address ceiling without touching the pair budget
    USER_PW = "Staff-Pass-2026"

    def setUp(self):
        super().setUp()
        for i in range(self.ACCOUNTS):
            people.add_user(self.db, self.ctx, username=f"cash{i}", full_name=f"cash{i}",
                            password=self.USER_PW, role_code="assistant")

    def _serve(self):
        # a real server, one event loop, the same two password workers as the shop PC: the queue the burst has to
        # get past only exists there
        import socket

        import uvicorn
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=srv.run, daemon=True)
        thread.start()
        for _ in range(200):
            if srv.started:
                break
            time.sleep(0.05)
        self.assertTrue(srv.started, "the test server did not start")
        return srv, thread, f"http://127.0.0.1:{port}"

    def _burst(self, usernames: list[str], refusals: int) -> tuple[list[int], int]:
        """Sign in once per entry in `usernames`, all at the same instant, with both password workers held inside
        the password check so every other request queues behind them. Returns the status codes and how many
        requests reached the password check. A proxy header makes the peer a network client, so the pair and
        address budgets apply instead of this PC's own brake."""
        import httpx
        reached: list[int] = []              # one entry per sign-in that got as far as the password check
        guard = threading.Lock()
        workers_busy = threading.Event()     # both password workers stay inside the check until this opens
        seen = [0]
        decided = threading.Event()          # `refusals` of them were refused: the burst has been decided
        real_verify = security.verify_password

        def counted_verify(password, stored):
            with guard:
                reached.append(1)
            workers_busy.wait(30)
            return real_verify(password, stored)

        srv, server_thread, base = self._serve()
        barrier = threading.Barrier(len(usernames))       # every sign-in leaves at the same instant
        codes: list[int] = []
        signers: list[threading.Thread] = []

        def sign_in(username):
            barrier.wait(60)
            with httpx.Client(base_url=base, timeout=60) as c:
                r = c.post("/api/auth/login", json={"username": username, "password": "Wrong-Pass-000"},
                           headers={**H, "x-forwarded-for": "192.168.1.50"})
            with guard:
                codes.append(r.status_code)
                if r.status_code == 429:
                    seen[0] += 1
                    if seen[0] >= refusals:
                        decided.set()

        try:
            with patch.object(security, "verify_password", counted_verify):
                signers = [threading.Thread(target=sign_in, args=(u,)) for u in usernames]
                for th in signers:
                    th.start()
                decided.wait(30)             # the refusals arrived: the rest hold the two workers
                workers_busy.set()           # let the password check finish for the ones that got in
                for th in signers:
                    th.join(120)
        finally:
            srv.should_exit = True
            server_thread.join(10)
        self.assertFalse([th for th in signers if th.is_alive()], "a sign-in never came back")
        return codes, len(reached)

    def test_twenty_sign_ins_at_once_reach_the_password_check_five_times_at_most(self):
        burst = 20
        codes, reached = self._burst(["owner"] * burst, refusals=burst - self.PAIR_LIMIT)
        self.assertLessEqual(reached, self.PAIR_LIMIT,
                             f"{reached} sign-ins reached the password check on one account; the budget is"
                             f" {self.PAIR_LIMIT}")
        self.assertEqual(reached, self.PAIR_LIMIT, reached)        # and the burst did spend the whole budget
        self.assertEqual(sorted(codes), [401] * self.PAIR_LIMIT + [429] * (burst - self.PAIR_LIMIT), codes)

    def test_sixty_sign_ins_at_once_stop_at_the_address_ceiling(self):
        # the ceiling above the pair: five tries on each of twelve accounts is sixty for one address, and the
        # address budget of fifty is what has to stop the last ten before they reach the password check
        usernames = [f"cash{i}" for i in range(self.ACCOUNTS)] * self.PAIR_LIMIT
        codes, reached = self._burst(usernames, refusals=len(usernames) - self.ADDRESS_LIMIT)
        self.assertLessEqual(reached, self.ADDRESS_LIMIT,
                             f"{reached} sign-ins from one address reached the password check; the ceiling is"
                             f" {self.ADDRESS_LIMIT}")
        self.assertEqual(reached, self.ADDRESS_LIMIT, reached)
        self.assertEqual(sorted(codes),
                         [401] * self.ADDRESS_LIMIT + [429] * (len(usernames) - self.ADDRESS_LIMIT), codes)


if __name__ == "__main__":
    unittest.main()
