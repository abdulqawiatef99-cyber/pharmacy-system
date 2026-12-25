"""The refusals of the hospital's claim that no test had ever seen (counted on 24/12/2026: every test that needs no browser was run, and
each line that refuses was looked at). Refused in the program's words, and not one row is different after it. Synthetic data only."""
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.messages import msg
from app.reports import hikma_claim as hk
from app.sales import contracts
from tests.refusals import Refusals
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestTheClaim(Refusals, ReversalCase):
    def claim(self, *days, **more):
        return lambda: hk.claim(self.db, self.ctx, "shibin", *days, **more)

    def test_a_branch_that_is_no_branch_of_the_hospital(self):
        for call in (lambda: hk.save_settings(self.db, self.ctx, "cairo", self.cust), lambda: hk.issued_claims(self.db, self.ctx, "cairo"),
                     lambda: hk.claim(self.db, self.ctx, "cairo", "2026-01-01", "2026-01-31")):
            self.refused(ValidationFailed, "الفرع غير معروف", call)

    def test_what_a_branch_is_set_to(self):
        for advance in (10000.0, "1000000", True):
            with self.subTest(advance=advance):
                self.refused(ValidationFailed, "الدفعة المقدمة غير صحيحة", lambda: hk.save_settings(self.db, self.ctx, "shibin", self.cust, advance))
        self.refused(NotFound, "العميل غير موجود", lambda: hk.save_settings(self.db, self.ctx, "shibin", "nobody"))
        _, other = self.second_tenant()
        theirs = self.s.create_customer(other, name="عميل صيدلية تانية")
        self.refused(NotFound, "العميل غير موجود", lambda: hk.save_settings(self.db, self.ctx, "shibin", theirs))

    def test_a_correction_names_the_claim_it_corrects(self):
        """January and February are recorded. A correction of February's days that carries January's name, or a name of nothing, is refused."""
        self.sell(at="2026-01-10T10:00:00.000000Z")
        jan = self.issue("2026-01-01", "2026-01-31")["saved"]
        self.sell(at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["saved"]
        self.refused(NotFound, msg("hikma.claim_not_found"), self.claim("2026-02-01", "2026-02-28", regen="no-such-claim"))
        self.refused(Conflict, msg("hikma.claim_issued", start="2026-02-01", end="2026-02-28", total=f"{feb['total'] / 100:,.2f}"),
                     self.claim("2026-02-01", "2026-02-28", regen=jan["id"]), code="claim_issued")
        self.assertEqual(hk.claim(self.db, self.ctx, "shibin", "2026-02-01", "2026-02-28", regen=feb["id"])["total"], feb["total"])

    def test_days_left_out_that_hold_an_invoice_and_a_return(self):
        """February is skipped. It holds one invoice and one strip given back of January's: both are counted in the refusal."""
        sold = self.sell(units=2)
        self.issue("2026-01-01", "2026-01-31")
        self.give_back(sold, 1, at="2026-02-10T10:00:00.000000Z")
        self.sell(at="2026-02-11T10:00:00.000000Z")
        self.sell(at="2026-03-05T10:00:00.000000Z")
        e = self.refused(Conflict, msg("hikma.claim_gap_both", count=1, returns=1, start="2026-02-01", end="2026-02-28", first_day="2026-02-01"),
                         lambda: self.issue("2026-03-01", "2026-03-31"), code="claim_gap")
        self.assertEqual(e.details, {"from": "2026-02-01", "to": "2026-02-28", "invoices": 1, "returns": 1})


class TestAContractsClaim(Refusals, ReversalCase):
    def test_of_no_contract_or_no_period(self):
        kid = contracts.save(self.db, self.ctx, {"name": "تعاقد", "discount_local_bp": 0, "discount_imported_bp": 0})[0]["id"]
        self.refused(NotFound, msg("contract.not_found"), lambda: contracts.claim(self.db, self.ctx, "no-such-contract", "2026-01-01", "2026-01-31"))
        self.refused(ValidationFailed, msg("sale.period_required"), lambda: contracts.claim(self.db, self.ctx, kid, "", "2026-01-31"))
