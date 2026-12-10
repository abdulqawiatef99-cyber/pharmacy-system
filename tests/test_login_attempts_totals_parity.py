"""v6's bounded counter read must return the same lines, with the same numbers, as v5's whole-day read: the two
shapes that were measured (a busy day, and one minute holding 50 000 accounts) and the screens with a blank
account, a group filter and a user filter. The one place v6 differs on purpose - a run of refusals is capped -
is asserted here as the documented limit, and the lines it does show still carry the counter's own numbers.
Synthetic data only."""
import copy
from datetime import date, datetime, timedelta, timezone

from app.core import audit, login_attempts
from app.sales.service import local_day_bounds, local_today
from tests.helpers import DBTestCase

CAP = 200          # the documented cap (audit.COUNTER_ONLY_LIMIT): a line count, so a tree without the constant
                   # still fails these tests on what the screen shows rather than on a missing name


def v5_lines(db, ctx, rows, d1, d2, *, user_id=None, group=None):
    """The v5 reading, verbatim (v5 patch sha256 289da505…): the whole day's counter read into one dict, then
    matched. Kept here as the behaviour v6 must reproduce, so a later change cannot drift from it quietly."""
    counts = login_attempts.totals(db, ctx.org_id, local_day_bounds(d1)[0][:16], local_day_bounds(d2)[1][:16])
    if not counts:
        return rows
    by_address: dict[tuple, list] = {}
    for (ip, account, minute), c in counts.items():
        by_address.setdefault((ip, minute), []).append((account, c))
    out: list[dict] = []
    seen: set[tuple] = set()
    for d in rows:
        if d["action"] == "auth.login_failed":
            ip, minute = d.get("ip") or "", (d.get("at") or "")[:16]
            account = (d.get("account") or "").lower()
            key = (ip, account, minute)
            c = counts.get(key)
            if c is None and not account:
                only = by_address.get((ip, minute)) or []
                if len(only) == 1:
                    account, c = only[0]
                    key = (ip, account, minute)
                    d["account"] = account
            if c:
                d["attempts"], d["refused"] = c["failed"], c["refused"]
                d["attempts_from"] = "counter"
                seen.add(key)
        out.append(d)
    for (ip, account, minute), c in counts.items():
        if (ip, account, minute) in seen or not c["refused"]:
            continue
        if user_id or (group and group != "auth"):
            continue
        out.append({"at": minute + ":00.000Z", "account": account, "org_id": ctx.org_id, "action": "auth.login_failed",
                    "attempts_from": "counter",
                    "label": audit.ACTION_LABELS.get("auth.login_failed", "auth.login_failed"), "entity_type": "user",
                    "entity_id": None, "before_json": None, "after_json": None, "ip": ip, "user_name": None,
                    "attempts": c["failed"], "refused": c["refused"]})
    out.sort(key=lambda d: (d.get("at") or ""), reverse=True)
    return out


class CounterReadParity(DBTestCase):
    def setUp(self):
        super().setUp()
        self.day = local_today()
        # The minutes are placed inside the pharmacy's own day, not counted back from the PC's clock: a PC whose
        # date is not Cairo's put the oldest minutes of a run before the day the counters are read for, and the
        # rows left the screen. Midday leaves room for the longest run (300 minutes) on either side.
        lo, _hi = local_day_bounds(self.day)
        self.anchor = (datetime.strptime(lo, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
                       + timedelta(hours=12))
        self.since = self.day

    # -- helpers -------------------------------------------------------------------------------------
    def minute_ago(self, minutes):
        return (self.anchor - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")

    def counter(self, rows):
        with self.db.transaction():
            self.db.conn.executemany(
                "INSERT INTO login_attempts (org_id, ip, account, minute, failed, refused) VALUES (?,?,?,?,?,?)",
                [(self.ctx.org_id, ip, account, minute, failed, refused)
                 for ip, account, minute, failed, refused in rows])

    def line(self, ip, account, minute):
        """A log line as the screen holds it after `_one_line_per_minute`: one line per minute, counted from the
        log until the counter says otherwise."""
        return {"at": minute + ":00.000Z", "account": account, "org_id": self.ctx.org_id,
                "action": "auth.login_failed", "attempts": 1, "attempts_from": "log", "label": "دخول فاشل",
                "entity_type": "user", "entity_id": None, "before_json": None, "after_json": None,
                "ip": ip, "user_name": None}

    def screen_keys(self, limit=5000):
        return [(r["ip"], r["account"], r["minute"]) for r in self.db.all(
            "SELECT ip, account, minute FROM login_attempts WHERE org_id = ? ORDER BY minute DESC LIMIT ?",
            (self.ctx.org_id, limit))]

    def both(self, rows, **kw):
        import copy
        return (v5_lines(self.db, self.ctx, copy.deepcopy(rows), self.since, self.day, **kw),
                audit._with_real_counts(self.db, self.ctx, copy.deepcopy(rows), self.since, self.day, **kw))

    def assert_same(self, rows, **kw):
        old, new = self.both(rows, **kw)
        self.assertEqual(old, new)          # same lines, same order, same numbers
        return new

    # -- the two measured shapes ---------------------------------------------------------------------
    def test_a_busy_day_of_fifty_thousand_rows_reads_the_same(self):
        minutes = [self.minute_ago(i % 480) for i in range(480)]
        self.counter([(f"10.0.1.{i % 250}", f"u{i:05d}", minutes[i % 480], 1, 0) for i in range(50000)])
        rows = [self.line(*k) for k in self.screen_keys()]
        new = self.assert_same(rows)
        self.assertEqual(len(new), 5000)
        self.assertEqual(sum(1 for r in new if r["attempts_from"] == "counter"), 5000)

    def test_one_minute_holding_fifty_thousand_accounts_reads_the_same(self):
        minute = self.minute_ago(5)
        self.counter([("10.0.0.66", f"u{i:05d}", minute, 1, 0) for i in range(50000)])
        rows = [self.line(*k) for k in self.screen_keys()]
        new = self.assert_same(rows)
        self.assertEqual(len(new), 5000)
        self.assertEqual({r["at"] for r in new}, {minute + ":00.000Z"})

    # -- the screens with a blank account and with filters -------------------------------------------
    def test_a_blank_account_matches_through_the_address_only_when_one_account_holds_it(self):
        one, two = self.minute_ago(30), self.minute_ago(10)
        self.counter([("10.0.0.7", "sara", one, 1, 1),          # one account on this address: match it
                      ("10.0.0.8", "ali", two, 0, 2),           # two accounts on one address: no guessing
                      ("10.0.0.8", "mona", two, 0, 1)])
        rows = [self.line("10.0.0.7", None, one), self.line("10.0.0.8", None, two)]
        new = self.assert_same(rows)
        matched = [r for r in new if r["ip"] == "10.0.0.7" and r["at"] == one + ":00.000Z"]
        self.assertEqual(len(matched), 1)
        self.assertEqual((matched[0]["account"], matched[0]["attempts"], matched[0]["refused"]), ("sara", 1, 1))
        self.assertEqual(matched[0]["attempts_from"], "counter")
        # the address with two accounts is left as the log read it: one line, counted from the log, no number
        # borrowed from one of the two accounts
        unmatched = [r for r in new if r["ip"] == "10.0.0.8" and r["at"] == two + ":00.000Z"
                     and r["account"] is None]
        self.assertEqual(len(unmatched), 1)
        self.assertEqual(unmatched[0]["attempts_from"], "log")
        self.assertNotIn("refused", unmatched[0])

    def test_a_group_filter_other_than_the_sign_in_group_hides_a_counter_line(self):
        minute = self.minute_ago(20)
        self.counter([("10.0.0.9", "owner", minute, 0, 3)])
        self.assertEqual(len(self.assert_same([], group="auth")), 1)
        self.assertEqual(len(self.assert_same([], group="stock")), 0)

    def test_a_user_filter_hides_a_counter_line(self):
        minute = self.minute_ago(20)
        self.counter([("10.0.0.9", "owner", minute, 0, 3)])
        self.assertEqual(len(self.assert_same([], user_id=self.ctx.user_id)), 0)

    # -- the one deliberate difference: a run of refusals is capped ----------------------------------
    def test_a_run_of_refusals_is_capped_and_the_newest_minutes_are_kept(self):
        self.counter([(f"10.9.0.{i % 200}", f"g{i:04d}", self.minute_ago(i + 1), 0, 2) for i in range(300)])
        old, new = self.both([])
        self.assertEqual(len(old), 300)                        # v5 added every one of them
        self.assertEqual(len(new), CAP)                        # v6 stops at the documented limit
        self.assertEqual(new[0]["at"], self.minute_ago(1) + ":00.000Z")     # newest first
        self.assertNotIn(self.minute_ago(300) + ":00.000Z", [r["at"] for r in new])   # oldest dropped

    def test_a_screen_full_of_matched_lines_still_shows_an_older_refusal_only_minute(self):
        # 300 minutes are on the screen and matched to the counter; 250 minutes exist only in the counter and are
        # older. The cap counts the lines it adds, not the rows it walks (P1): if a matched line used up the room,
        # a screen full of matched lines would push every refusal-only minute out of it.
        matched = [(f"10.1.0.{i % 200}", f"m{i:04d}", self.minute_ago(i + 1), 0, 1) for i in range(300)]
        only = [(f"10.2.0.{i % 200}", f"o{i:04d}", self.minute_ago(400 + i), 0, 2) for i in range(250)]
        self.counter(matched + only)
        rows = [self.line(ip, account, minute) for ip, account, minute, _, _ in matched]
        new = audit._with_real_counts(self.db, self.ctx, copy.deepcopy(rows), self.since, self.day)
        on_screen = {(r["ip"], (r["account"] or "").lower(), r["at"][:16]) for r in rows}
        added = [r for r in new if (r["ip"], r["account"], r["at"][:16]) not in on_screen]
        newest_only = self.minute_ago(400) + ":00.000Z"
        line = [r for r in added if r["at"] == newest_only]
        self.assertEqual(len(line), 1, "the newest refusal-only minute must be on the screen")   # v6.1: missing
        self.assertEqual((line[0]["attempts"], line[0]["refused"]), (0, 2))
        self.assertEqual(line[0]["attempts_from"], "counter")
        self.assertEqual(len(added), CAP, "the cap counts added lines")                       # v5: 250 added
        self.assertEqual(len(new), 300 + CAP)
        self.assertNotIn(self.minute_ago(649) + ":00.000Z", [r["at"] for r in added])            # past the cap

    def test_a_small_counter_under_a_full_screen_reads_the_same(self):
        # the reviewer's shape: 5000 lines on the screen, every one matched to a counter row that also counts a
        # refusal, plus two minutes that exist only in the counter. The two must not be lost behind the 5000.
        matched = [(f"10.3.0.{i % 200}", f"s{i:04d}", self.minute_ago(i + 1), 1, 1) for i in range(5000)]
        only = [("10.4.0.1", "z0001", self.minute_ago(600), 0, 2), ("10.4.0.2", "z0002", self.minute_ago(601), 0, 1)]
        self.counter(matched + only)
        rows = [self.line(ip, account, minute) for ip, account, minute, _, _ in matched]
        new = self.assert_same(rows)
        self.assertEqual(len(new), 5002)

    def test_the_cap_is_the_documented_two_hundred(self):
        self.assertEqual(audit.COUNTER_ONLY_LIMIT, CAP)

    def test_a_line_past_the_cap_never_shows_a_made_up_number(self):
        # the cap drops lines; it never edits one: every line it shows carries the counter's own two numbers
        self.counter([("10.9.0.1", f"g{i:04d}", self.minute_ago(i + 1), i % 3, 2) for i in range(300)])
        new = audit._with_real_counts(self.db, self.ctx, [], self.since, self.day)
        self.assertEqual(len(new), CAP)
        for r in new:
            stored = self.db.one("SELECT failed, refused FROM login_attempts WHERE org_id = ? AND ip = ?"
                                 " AND account = ? AND minute = ?",
                                 (self.ctx.org_id, r["ip"], r["account"], r["at"][:16]))
            self.assertEqual((r["attempts"], r["refused"]), (stored["failed"], stored["refused"]))
