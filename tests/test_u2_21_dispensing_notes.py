"""U2-21 dispensing notes, widened 10/12/2026 for the inspectors' test purchase: the legal list on by default
(EDA 375/2026, reserve antibiotics 268/2024, pseudoephedrine guide, the schedules), others start off «محتاج تأكيد»,
shown when the item enters the invoice and answered before the sale completes, owner-only settings, per pharmacy."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.inventory import service as inv
from app.safety import dispensing
from tests.test_sales import TODAY, SalesCase


class TestDispensingNotes(SalesCase):
    def setUp(self):
        super().setUp()
        self.gaba = cat.create_item(self.db, self.ctx, {"name_en": "Neurontin 300mg 50 cap", "active_ingredient": "Gabapentin",
                                                        "public_price": 10000})
        self.pre = cat.create_item(self.db, self.ctx, {"name_en": "Akineton 2mg 30 tab", "active_ingredient": "Biperiden",
                                                       "public_price": 10000})
        with self.db.transaction():
            for it in (self.gaba, self.pre):
                b = inv.get_or_create_batch(self.db, self.ctx, it, "B", (TODAY + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("50"))

    def test_defaults(self):
        n = dispensing.get(self.db, self.ctx.org_id)
        on = {k for k, v in n.items() if v["enabled"]}
        self.assertTrue({"gabapentin", "eszopiclone", "cyclopentolate", "tropicamide", "clozapine"} <= on)
        self.assertTrue({"linezolid", "tigecycline", "colistin", "avibactam", "ceftolozane", "pseudoephedrine",
                         "pregabalin", "tramadol"} <= on)
        self.assertIn("روشتة سارية", n["gabapentin"]["rules"])
        self.assertEqual(n["pseudoephedrine"]["max_packs"], 1)

    def test_once_per_invoice_and_sale_needs_the_prescription(self):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.gaba, units=1)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        d = self.s.add_line(self.ctx, sid, self.gaba, units=1)            # the same ingredient twice: one note
        self.assertEqual([n["ingredient"] for n in d["dispensing_notes"]], ["gabapentin"])
        f = self.s.safety_check(self.ctx, sid)
        self.assertEqual((f[0].code, f[0].requires), ("reg_rx", "confirm"))
        with self.assertRaises(Conflict):                                 # nothing typed: the sale waits
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={})
        dec = self.ack_all(sid)
        dec[0] = "د. سامي 09/12"
        done = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=dec)
        self.assertEqual(done["status"], "completed")
        self.assertNotIn("dispensing_notes", done)

    def test_a_new_ingredient_starts_off_and_on_when_confirmed(self):
        n = dispensing.save(self.db, self.ctx, {"Biperiden": {"rules": ["روشتة"]}})
        self.assertEqual((n["biperiden"]["enabled"], n["biperiden"]["confirmed"]), (False, False))
        sid = self.s.create(self.ctx)
        self.assertEqual(self.s.add_line(self.ctx, sid, self.pre, units=1)["dispensing_notes"], [])
        dispensing.save(self.db, self.ctx, {"biperiden": {"enabled": True}})
        self.assertEqual([x["ingredient"] for x in self.s.get(self.ctx, sid)["dispensing_notes"]], ["biperiden"])
        with self.assertRaises(ValidationFailed):
            dispensing.save(self.db, self.ctx, {"gabapentin": {"remove": True}})

    def test_owner_only_and_per_pharmacy(self):
        with self.assertRaises(Forbidden):
            dispensing.save(self.db, replace(self.ctx, permissions=frozenset()), {"x": {"enabled": True}})
        dispensing.save(self.db, self.ctx, {"gabapentin": {"enabled": False}})
        _, other = self.second_tenant()
        self.assertTrue(dispensing.get(self.db, other.org_id)["gabapentin"]["enabled"])

    def test_whole_word_match(self):
        items = [{"active_ingredient": "gabapentinoid-like", "name_en": "X"}, {"active_ingredient": "", "name_en": "Gabapentin 300"}]
        self.assertEqual([n["item"] for n in dispensing.for_items(self.db, self.ctx.org_id, items)], ["Gabapentin 300"])


class TestLegalRules(SalesCase):
    """The inspectors' test purchase (owner 10/12/2026): the legal limits stop the sale, not only remind."""

    def _item(self, name, ingredient=None, pack=1, **kw):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "active_ingredient": ingredient, "pack_size": pack,
                                                 "public_price": 10000, **kw})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, it, "B", (TODAY + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("50"))
        return it

    def test_pseudoephedrine_one_pack_only(self):
        it = self._item("Congestal 20 tab", "Pseudoephedrine + Paracetamol", pack=2)
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=4)                   # two packs
        self.assertEqual(d["dispensing_notes"][0]["max_packs"], 1)
        codes = {f.code: f.requires for f in self.s.safety_check(self.ctx, sid)}
        self.assertEqual(codes["reg_quantity"], "forbid")
        dec = {i: "المالك وافق على كل حاجة" for i in range(len(self.s.safety_check(self.ctx, sid)))}
        with self.assertRaises(Conflict):                                 # no reason, no PIN gets past the law
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=dec)
        line = self.s.get(self.ctx, sid)["lines"][0]
        d = self.s.update_line(self.ctx, sid, line["id"], qty_base=2)        # one pack
        dec = {i: "أحمد علي 01001234567" for i in range(len(self.s.safety_check(self.ctx, sid)))}
        self.assertEqual(self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=dec)["status"],
                         "completed")

    def test_pseudoephedrine_again_within_a_week_for_the_same_customer(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        cust = self.s.create_customer(self.ctx, name="عميل تجربة", phone="0101")
        for n in range(2):
            sid = self.s.create(self.ctx, customer_id=cust)
            d = self.s.add_line(self.ctx, sid, it, units=1)
            dec = {i: "عميل تجربة 01011112222" for i in range(len(self.s.safety_check(self.ctx, sid)))}
            if n == 0:
                self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=dec)
        self.assertIn("reg_repeat", [f.code for f in self.s.safety_check(self.ctx, sid)])
        with self.assertRaises(Conflict):
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=dec)

    def test_reserve_antibiotic_injection_blocked_oral_needs_prescription(self):
        amp = self._item("Zyvox 600mg vial", "Linezolid")
        tab = self._item("Averozolid 600mg 10 tab", "linezolid")
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, amp, units=1)
        self.assertTrue(d["dispensing_notes"][0]["injectable_banned"])
        f = self.s.safety_check(self.ctx, sid)
        self.assertEqual((f[0].code, f[0].requires), ("reg_injectable", "block"))
        with self.assertRaises(Conflict):                                 # a short word is not a reason
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "تمام"})
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, tab, units=1)
        f = self.s.safety_check(self.ctx, sid)
        self.assertEqual((f[0].code, f[0].requires), ("reg_rx", "confirm"))
        self.assertIn("الجرعة ومدة العلاج", f[0].message)

    def test_arabic_name_and_whole_word(self):
        rows = dispensing.for_items(self.db, self.ctx.org_id, [
            {"name": "x", "name_ar": "لينزوليد 600 اقراص"}, {"name": "y", "active_ingredient": "ephedrine"},
            {"name": "z", "active_ingredient": "ceftazidime"}])
        self.assertEqual([r["item"] for r in rows], ["x"])               # ephedrine and ceftazidime alone are free

    def test_the_setting_cannot_loosen_the_law(self):
        dispensing.save(self.db, self.ctx, {"pseudoephedrine": {"max_packs": 5, "inj_block": False}})
        self.assertEqual(dispensing.get(self.db, self.ctx.org_id)["pseudoephedrine"]["max_packs"], 1)

    def test_two_pseudoephedrine_items_count_together(self):
        a = self._item("Congestal 20 tab", "pseudoephedrine")
        b = self._item("Sinutab 20 tab", "Pseudoephedrine HCl + paracetamol")
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, a, units=1)
        self.s.add_line(self.ctx, sid, b, units=1)
        self.assertIn("reg_quantity", [f.code for f in self.s.safety_check(self.ctx, sid)])

    def test_a_compound_item_applies_every_listed_ingredient(self):
        it = self._item("Combo 20 tab", "Gabapentin + Pseudoephedrine")       # Codex P2 on #776
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, it, units=2)                         # two packs
        f = self.s.safety_check(self.ctx, sid)
        codes = [x.code for x in f]
        self.assertIn("reg_rx", codes)                                       # gabapentin: the prescription
        self.assertIn("reg_quantity", codes)                                 # pseudoephedrine: one pack only
        self.assertIn("reg_patient", codes)                                  # pseudoephedrine: name and mobile
        self.assertEqual({x.rule_id for x in f if x.requires == "confirm"},
                         {"reg:gabapentin", "reg:pseudoephedrine"})

    def test_cash_sale_checks_the_patient_phone(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        with self.assertRaises(ValidationFailed):                         # a name alone is not enough
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "أحمد علي"})
        self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "أحمد علي ٠١٠٠١٢٣٤٥٦٧"})
        sid = self.s.create(self.ctx)                                     # no customer, same phone, other spelling
        d = self.s.add_line(self.ctx, sid, it, units=1)
        with self.assertRaises(Conflict) as e:
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "احمد 0100-123-4567"})
        self.assertEqual(e.exception.code, "dispense_repeat")
        done = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "منى 01112223334"})
        self.assertEqual(done["status"], "completed")

    def test_exactly_one_pack_is_allowed(self):
        it = self._item("Sudafed 30 tab", "pseudoephedrine", pack=3)
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, it, units=3)
        self.assertNotIn("reg_quantity", [f.code for f in self.s.safety_check(self.ctx, sid)])
        self.s.add_line(self.ctx, sid, it, units=1)
        self.assertIn("reg_quantity", [f.code for f in self.s.safety_check(self.ctx, sid)])

    def test_the_week_rule_is_checked_again_under_the_lock(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        a, b = self.s.create(self.ctx), self.s.create(self.ctx)       # two cashiers, same patient, at once
        da = self.s.add_line(self.ctx, a, it, units=1)
        db_ = self.s.add_line(self.ctx, b, it, units=1)
        fb = self.s.safety_check(self.ctx, b)
        dispensing.check_answers(self.db, self.ctx.org_id, fb, {0: "01001234567"}, b)   # b passes the early check
        self.s.complete(self.ctx, a, paid_cash=da["total"], safety_decisions={0: "01001234567"})
        with self.assertRaises(Conflict):                                 # ...and is stopped at its own save
            self.s.complete(self.ctx, b, paid_cash=db_["total"], safety_decisions={0: "01001234567"})

    def test_only_the_answer_the_sale_completed_with_counts(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        f = self.s.safety_check(self.ctx, sid)
        self.engine_resolve = self.s.safety.resolve(self.ctx, f, {0: "خطأ 01005556667"}, context_type="sale",
                                                    context_id=sid)                 # a first, abandoned attempt
        self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "سامي 01001234567"})
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        done = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "منى 01005556667"})
        self.assertEqual(done["status"], "completed")

    def test_an_abandoned_answer_on_an_invoice_that_sold_something_else_does_not_count(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        other = self._item("Panadol 24 tab")
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, it, units=1)
        f = self.s.safety_check(self.ctx, sid)
        self.s.safety.resolve(self.ctx, f, {0: "منى 01005556667"}, context_type="sale", context_id=sid)
        line = self.s.get(self.ctx, sid)["lines"][0]                     # Codex P2 on #789: the item leaves,
        self.s.remove_line(self.ctx, sid, line["id"])                    # the invoice sells something else
        d = self.s.add_line(self.ctx, sid, other, units=1)
        self.s.complete(self.ctx, sid, paid_cash=d["total"])
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        done = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "منى 01005556667"})
        self.assertEqual(done["status"], "completed")                    # she never got pseudoephedrine

    def test_the_answer_of_a_losing_completion_does_not_count(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        f = self.s.safety_check(self.ctx, sid)
        self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "منى 01005556667"})
        # Codex P2 on #789: a second request for the same invoice records its answer, then loses (not a draft)
        self.s.safety.resolve(self.ctx, f, {0: "أحمد 01001234567"}, context_type="sale", context_id=sid)
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        with self.assertRaises(Conflict) as e:                            # Mona really got it
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "منى 01005556667"})
        self.assertEqual(e.exception.code, "dispense_repeat")
        done = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={0: "أحمد 01001234567"})
        self.assertEqual(done["status"], "completed")                    # Ahmed never did

    def test_infusion_is_injectable_and_one_patient_per_invoice(self):
        bag = self._item("Linezolid 2mg/ml infusion 300ml", "linezolid", dosage_form="solution")
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, bag, units=1)
        self.assertEqual(self.s.safety_check(self.ctx, sid)[0].code, "reg_injectable")
        a = self._item("Congestal 20 tab", "pseudoephedrine", pack=2)
        b = self._item("Sinutab 20 tab", "pseudoephedrine", pack=2)
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, a, units=1)
        d = self.s.add_line(self.ctx, sid, b, units=1)              # half a pack each: one pack in all
        with self.assertRaises(ValidationFailed) as e:
            self.s.complete(self.ctx, sid, paid_cash=d["total"],
                            safety_decisions={0: "أحمد 01001234567", 1: "منى 01112223334"})
        self.assertEqual(e.exception.code, "one_patient_per_invoice")

    def test_no_answer_yet_returns_the_findings(self):
        it = self._item("Sinutab 20 tab", "pseudoephedrine")
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        with self.assertRaises(Conflict) as e:                            # the exchange screen needs the boxes
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={})
        self.assertEqual(e.exception.code, "safety_unresolved")
