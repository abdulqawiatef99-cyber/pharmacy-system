"""M-067 (review full-2026-12-04): a challenge that expired, or one issued for another action, says so instead of
the one generic «اطلب الموافقة من العملية نفسها»."""
from unittest import mock

from app.core import approvals
from app.core.errors import ValidationFailed
from app.core.permissions import Context
from tests.helpers import DBTestCase


class TestApprovalChallengeMessage(DBTestCase):
    def setUp(self):
        super().setUp()
        approvals.clear()
        self.ctx2 = Context(user_id="u1", org_id=self.ctx.org_id, branch_id=None, permissions=frozenset())

    def _issue(self, token):
        return approvals.issue(self.ctx2, "session-1", "owner-1", "POST /api/x", "items.read",
                               challenge_token=token)

    def test_an_expired_challenge_says_it_expired(self):
        tok = approvals.challenge(self.ctx2, "session-1", "POST /api/x", "items.read", None)
        with mock.patch.object(approvals.time, "monotonic", return_value=mock.MagicMock(__float__=lambda s: 0) and 1e9):
            with self.assertRaises(ValidationFailed) as e:
                self._issue(tok)
        self.assertEqual(e.exception.code, "approval_challenge_expired")

    def test_a_challenge_for_another_action_says_so(self):
        tok = approvals.challenge(self.ctx2, "session-1", "POST /api/other", "items.read", None)
        with self.assertRaises(ValidationFailed) as e:
            self._issue(tok)
        self.assertEqual(e.exception.code, "approval_challenge_mismatch")

    def test_an_unknown_challenge_keeps_the_original_message(self):
        with self.assertRaises(ValidationFailed) as e:
            self._issue("not-a-challenge")
        self.assertEqual(e.exception.code, "approval_intent_required")
