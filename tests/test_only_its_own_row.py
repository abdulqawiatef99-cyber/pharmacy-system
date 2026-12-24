"""A change is written on its own row and on no other (24/12/2026). «Change the password of this person» that lost its «this person» changes the
password of everybody, «cancel this count» cancels every open count, and a test with one person and one count sees nothing: 63 conditions on the
writes of the people, the purchases and the count were taken out one at a time, and no test that was asked noticed. 51 are noticed here. There
are always two of everything, both alive and both already changed once, and after each change every row of the whole database that is different
must belong to the one that was asked for. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app import config
from app.catalog import service as cat
from app.core import accounts, people
from app.core.clock import local_today
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.procurement import returns
from app.purchasing import entry_settings
from app.purchasing.model import ExtractedInvoice, ExtractedLine
from app.purchasing.service import Purchasing
from app.sales import contracts
from tests.helpers import DBTestCase
from tests.test_sales import SalesCase

LATER = (local_today() + timedelta(days=700)).isoformat()
NEW = {"audit_log"}          # what is only ever added to


class Own:
    """Beside a DBTestCase."""

    def rows(self) -> dict:
        names = [r["name"] for r in self.db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: {r["rowid_"]: dict(r) for r in self.db.all(f'SELECT rowid rowid_, * FROM "{n}"')} for n in names if n not in NEW}

    def only(self, what: str, call, *mine, tables=()):
        """After `call`, each row that changed or went away names one of `mine`; something did change, in each of `tables`. Gives the
        changed rows as they were."""
        before = self.rows()
        call()
        after = self.rows()
        changed = [(t, r, after[t].get(i)) for t, rows in before.items() for i, r in rows.items() if after[t].get(i) != r]
        for table, was, now in changed:
            self.assertTrue(set(mine) & set(was.values()), f"{what}: a row of {table} that is somebody else's: {was} -> {now}")
        self.assertTrue(changed, f"{what}: nothing changed")
        self.assertEqual(set(tables) - {t for t, *_ in changed}, set(), what)
        return [(t, was) for t, was, _ in changed]


class TestAPerson(Own, DBTestCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = (people.add_user(self.db, self.ctx, username=n, full_name=n, password=f"{n.title()}-Pass-2026", role_code="assistant", pin=p)
                          for n, p in (("samira", "7391"), ("walida", "8264")))
        for uid in (self.a, self.b):
            people.set_exception(self.db, self.ctx, uid, "costs.read", "grant")
            people.set_discount(self.db, self.ctx, uid, 700)
        self.tokens = {}
        for uid, name, pin in ((self.a, "samira", "7391"), (self.b, "walida", "8264")):
            for ended in (accounts.login(self.db, name, f"{name.title()}-Pass-2026"), people.pin_login(self.db, self.ctx.org_id, uid, pin)):      # two that ended before
                accounts.logout(self.db, ended["token"])
            self.tokens[uid] = [accounts.login(self.db, name, f"{name.title()}-Pass-2026")["token"], people.pin_login(self.db, self.ctx.org_id, uid, pin)["token"]]

    def open_only(self, what, changed):
        self.assertEqual([was for t, was in changed if t == "sessions" and was["revoked_at"]], [], f"{what}: the hour a session ended was written over")

    def test_every_change_of_a_person(self):
        me = accounts.resolve_session(self.db, self.tokens[self.a][0])
        for what, call, tables in (
                ("his discount", lambda: people.set_discount(self.db, self.ctx, self.a, 300), ("memberships",)),
                ("back to his role", lambda: people.reset_to_role(self.db, self.ctx, self.a), ("memberships",)),
                ("a new PIN", lambda: people.set_pin(self.db, self.ctx, self.a, "9517"), ("users", "sessions")),
                ("his own new password", lambda: accounts.change_password(self.db, me, "Samira-Pass-2026", "Samira-Pass-2027", keep_token=self.tokens[self.a][0]), ("users",)),
                ("another role", lambda: people.set_role(self.db, self.ctx, self.a, "pharmacist"), ("memberships",)),
                ("a password from the owner", lambda: people.reset_password(self.db, self.ctx, self.a, "Samira-Pass-2028"), ("users", "sessions")),
                ("stopped", lambda: people.set_active(self.db, self.ctx, self.a, False), ("memberships",))):
            with self.subTest(what):
                self.open_only(what, self.only(what, call, self.a, tables=tables))
        b = accounts.resolve_session(self.db, accounts.login(self.db, "walida", "Walida-Pass-2026")["token"])      # and she is as she was
        self.assertEqual((b.can("costs.read"), b.max_discount_bp), (True, 700))
        self.assertEqual([accounts.resolve_session(self.db, t).user_id for t in self.tokens[self.b]], [self.b, self.b])

    def test_a_password_changed_with_nothing_kept(self):
        for what, call in (("by himself", lambda: accounts.change_password(self.db, accounts.resolve_session(self.db, self.tokens[self.a][0]), "Samira-Pass-2026", "Samira-Pass-2027")),
                           ("by the owner, his own device kept", lambda: people.reset_password(self.db, self.ctx, self.b, "Walida-Pass-2027", keep_token=self.tokens[self.b][0]))):
            with self.subTest(what):
                self.open_only(what, self.only(what, call, self.a if what == "by himself" else self.b, tables=("users", "sessions")))
        self.assertEqual(accounts.resolve_session(self.db, self.tokens[self.b][0]).user_id, self.b)

    def test_one_session(self):
        token, other = self.tokens[self.a]
        self.set_back(self.a, self.b)
        mine = lambda t: self.db.one("SELECT id FROM sessions WHERE token_hash=?", (accounts.security.token_hash(t),))["id"]      # noqa: E731
        self.only("a touch", lambda: accounts.resolve_session(self.db, token), mine(token), tables=("sessions",))
        self.only("he leaves", lambda: accounts.logout(self.db, token), mine(token), tables=("sessions",))
        self.assertEqual(accounts.resolve_session(self.db, other).user_id, self.a, "the other session of the same person")
        before = self.rows()
        accounts.logout(self.db, token)                      # the same button again
        self.assertEqual(self.rows(), before)

    def set_back(self, *uids):
        with self.db.transaction():
            for uid in uids:
                self.db.execute("UPDATE sessions SET last_seen_at=? WHERE user_id=?", (accounts.iso(accounts.utcnow() - timedelta(minutes=30)), uid))

    def test_a_roles_discount(self):
        role = self.db.one("SELECT id FROM roles WHERE org_id=? AND code='assistant'", (self.ctx.org_id,))["id"]
        self.only("a role's discount", lambda: people.set_role_discount(self.db, self.ctx, "assistant", 450), role, tables=("roles",))


class TestPapersAndStock(Own, SalesCase):
    def setUp(self):
        super().setUp()
        self.p, self.cnt = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "up")), Counting(self.db)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        self.twins = [cat.create_item(self.db, self.ctx, {"name_en": n, "pack_size": 2, "public_price": 4000}) for n in ("Aurexin 20TAB", "Belvotram 40CAP")]
        self.unused = cat.create_item(self.db, self.ctx, {"name_en": "Cordivex 10AMP", "pack_size": 1, "public_price": 7000})      # never bought and never sold
        with self.db.transaction():
            self.db.execute("UPDATE items SET vat_bp=1400")
            for item in self.twins:                       # ten strips with no lot, and ten in a lot that keeps no price of its own
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=None, movement_type="opening", unit_cost=Decimal("15"))
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "OLD", LATER)
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=lot, movement_type="opening", unit_cost=Decimal("15"))
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "HOSP", LATER)
                self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (lot,))

    def draft(self, item, no, **header):
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, i, {"invoice_no": no, "declared_total": 99900, **header}, None)
        self.p.add_line(self.ctx, i, {"item_id": item, "qty": 4, "unit_net_price": 3000, "public_price": 4400, "batch_no": "NEW", "expiry_date": LATER}, None)
        return i

    def names(self, *ids) -> set:
        """These rows and what hangs on them."""
        out = set(ids)
        for i in ids:
            out |= {r["id"] for r in self.db.all("SELECT id FROM batches WHERE item_id=?", (i,))} | {r["id"] for r in self.db.all("SELECT id FROM purchase_invoice_lines WHERE invoice_id=?", (i,))}
        return out

    def test_a_purchase_invoice(self):
        """Two drafts of two items, with the tax written and a difference accepted on both. All that is done to the first, up to its approval
        with a new price for every box on the shelf, leaves the second and its item as they were."""
        first, second = (self.draft(item, no) for item, no in zip(self.twins, ("1", "2")))
        for i in (first, second):
            self.p.apply_vat(self.ctx, i, None)
            self.p.acknowledge(self.ctx, i, "total_mismatch", "سبب مكتوب", None, None)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET vat_applied_at='2026-01-01 10:00:00'")
        baskets = [self.s.create(self.ctx) for _ in self.twins]                    # an open sale of each: a new price is asked again in the first alone
        for sid, item in zip(baskets, self.twins):
            self.s.add_line(self.ctx, sid, item, units=1)
        mine = self.names(first)
        self.only("the tax taken back", lambda: self.p.undo_vat(self.ctx, first, None), *mine, tables=("purchase_invoices", "purchase_invoice_lines"))
        self.only("the tax again", lambda: self.p.apply_vat(self.ctx, first, None), *mine, tables=("purchase_invoices", "purchase_invoice_lines"))
        self.only("the difference accepted", lambda: self.p.acknowledge(self.ctx, first, "total_mismatch", "سبب مكتوب", None, None), *mine, tables=("purchase_invoices",))
        review, v = self.p.price_review(self.ctx, first), self.p.get(self.ctx, first)["invoice"]["version"]
        self.only("the approval", lambda: self.p.approve(self.ctx, first, v, price_token=review["token"], require_price_review=True, price_decisions={self.twins[0]: {"mode": "all"}}),
                  *mine, *self.names(self.twins[0]), baskets[0], tables=("purchase_invoices", "items", "batches", "sales"))
        prices = lambda item: (self.db.one("SELECT public_price, untracked_public_price FROM items WHERE id=?", (item,))[0:2],      # noqa: E731
                               [r["public_price"] for r in self.db.all("SELECT public_price FROM batches WHERE item_id=? AND batch_no<>'NEW' ORDER BY batch_no DESC", (item,))])
        self.assertEqual((prices(self.twins[0]), prices(self.twins[1])), (((4400, 4400), [4400, None]), ((4000, None), [None, None])), "the last is the hospital's own lot")

    def test_the_only_taxed_line_goes(self):
        first, second = (self.draft(item, no) for item, no in zip(self.twins, ("1", "2")))
        for i in (first, second):
            self.p.apply_vat(self.ctx, i, None)
        mine = self.names(first)
        line = self.p.get(self.ctx, first)["lines"][0]["id"]
        self.only("its line is taken out", lambda: self.p.delete_line(self.ctx, first, line, None), *mine, tables=("purchase_invoices", "purchase_invoice_lines"))

    def test_boxes_with_no_lot_take_their_price(self):
        """The first boxes of an item that come with no lot and a price: the price is written on that item."""
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, i, {"invoice_no": "7"}, None)
        self.p.add_line(self.ctx, i, {"item_id": self.unused, "qty": 2, "unit_net_price": 5000, "public_price": 7000}, None)
        v = self.p.get(self.ctx, i)["invoice"]["version"]
        self.only("boxes with no lot", lambda: self.p.approve(self.ctx, i, v), *self.names(i, self.unused), tables=("items",))
        self.assertEqual(self.db.one("SELECT untracked_public_price p FROM items WHERE id=?", (self.unused,))["p"], 7000)

    def test_the_number_of_a_paper(self):
        """The next number of a return to a supplier goes up by one, and no other paper's."""
        i = self.draft(self.twins[0], "1")
        self.p.acknowledge(self.ctx, i, "total_mismatch", "سبب مكتوب", None, None)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        with self.db.transaction():                          # another branch of the same pharmacy, with papers of its own
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br2', ?, 'فرع تاني')", (self.ctx.org_id,))
            for kind in ("purchase", "supplier_return", "sale"):
                self.db.execute("INSERT INTO branch_counters (org_id, branch_id, kind, next_no) VALUES (?,'br2',?,50)", (self.ctx.org_id, kind))
        numbers = lambda: {(r["branch_id"], r["kind"]): r["next_no"] for r in self.db.all("SELECT branch_id, kind, next_no FROM branch_counters")}      # noqa: E731
        papers = lambda: {r["return_no"]: r["total"] for r in self.db.all("SELECT return_no, total FROM supplier_returns")}      # noqa: E731
        line = returns.from_invoice(self.db, self.ctx, self.sup, "1")["lines"][0]
        one = [{"purchase_line_id": line["id"], "paid_units": 2, "reason": "damaged"}]
        returns.create_from_invoice(self.db, self.ctx, self.sup, i, one)
        file = ExtractedInvoice(method="excel", invoice_no="9", invoice_date=local_today().isoformat(), lines=[ExtractedLine(raw_name="Aurexin 20TAB", qty=1)])
        for kind, call in (("supplier_return", lambda: returns.create_from_invoice(self.db, self.ctx, self.sup, i, one)),
                           ("supplier_return", lambda: returns.create(self.db, self.ctx, self.sup, [{"item_id": self.twins[0], "batch_id": line["batch_id"], "qty_base": 4, "reason": "damaged"}])),
                           ("purchase", lambda: self.p._create_from_extraction(self.ctx, file, "excel", None, self.sup))):
            before, totals = numbers(), papers()
            call()
            here = (self.ctx.branch_id, kind)
            self.assertEqual(numbers(), {**before, here: before[here] + 1})
            self.assertEqual({n: t for n, t in papers().items() if n in totals}, totals, "the total of a return that was made before")

    def test_a_count(self):
        """Two counts are open, each with both items on two shelves. A second look at one line of the first, its extra put on a lot, and its
        cancelling: the second count is as it was."""
        lots = [self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='OLD'", (i,))["id"] for i in self.twins]
        first, second = (self.cnt.create(self.ctx, title=t, scope="items", item_ids=self.twins) for t in ("جرد ١", "جرد ٢"))
        for sid in (first, second):
            for item, lot in zip(self.twins, lots):
                self.cnt.record(self.ctx, sid, item_id=item, qty=25, location="الرف")
                self.cnt.assign_surplus_batch(self.ctx, sid, item_id=item, batch_id=lot)
        entry = self.db.one("SELECT id FROM count_entries WHERE session_id=? AND item_id=?", (first, self.twins[0]))["id"]
        self.only("a second look", lambda: self.cnt.record(self.ctx, first, item_id=self.twins[0], qty=24, location="الرف"), entry, tables=("count_entries",))
        choice = self.db.one("SELECT id FROM count_line_batches WHERE session_id=? AND item_id=?", (first, self.twins[0]))["id"]
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.twins[0], "THIRD", LATER)
        self.only("the extra on another lot", lambda: self.cnt.assign_surplus_batch(self.ctx, first, item_id=self.twins[0], batch_id=lot), choice, tables=("count_line_batches",))
        self.only("cancelled", lambda: self.cnt.cancel(self.ctx, first), first, tables=("count_sessions",))

    def test_the_ticket_of_a_sale(self):
        cust = self.s.create_customer(self.ctx, name="عميل تجربة")
        kid = contracts.save(self.db, self.ctx, {"name": "تعاقد", "discount_local_bp": 500, "discount_imported_bp": 0})[0]["id"]
        contracts.link_customer(self.db, self.ctx, cust, kid)
        first, second = (self.s.create(self.ctx, cust) for _ in range(2))
        for sid in (first, second):
            self.s.add_line(self.ctx, sid, self.pan, units=1)
            contracts.set_ticket(self.db, self.ctx, sid, {"number": "T-1"})
        self.only("a ticket", lambda: contracts.set_ticket(self.db, self.ctx, first, {"number": "T-2"}), first, tables=("sales",))
