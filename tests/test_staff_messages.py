"""Messages and tasks between two people of the pharmacy (app/staff/messages.py, owner 22/12/2026).

What this file holds the program to:
- only the sender and the receiver read a message, the owner included, and never a person of another pharmacy;
- «seen» is written by the receiver's own call, once, and never by reading the list;
- a task: the receiver finishes it or opens it again, its writer calls it off, and nobody else touches it;
- a wrong entry is refused with a clear sentence and leaves no row;
- the same send key writes one message, and the audit log never holds the text.
"""
from datetime import timedelta

from app.core import accounts, people
from app.core.clock import local_today
from app.core.errors import Conflict, DomainError, Forbidden, NotFound, ValidationFailed
from app.reports import service as reports
from app.staff import messages as sm
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"


class Base(APICase):
    def setUp(self):
        super().setUp()
        for u, name, role in (("asst", "منى", "assistant"), ("mgr", "مدير", "manager")):
            people.add_user(self.db, self.ctx, username=u, full_name=name, password=PW, role_code=role)
        self.a, self.m = self.login("asst", PW), self.login("mgr", PW)

    def say(self, frm, to, text="صباح الخير", **kw):
        return sm.post(self.db, frm, to.user_id, text, **kw)

    def rows(self):
        return self.db.one("SELECT count(*) c FROM staff_messages")["c"]


class TestMessages(Base):
    def test_seen_belongs_to_the_receiver_and_is_written_once(self):
        first, second = self.say(self.ctx, self.a), self.say(self.ctx, self.a, "ثانية")
        self.assertEqual(sm.summary(self.db, self.a)["unread"], 2)
        got = sm.conversation(self.db, self.a, self.ctx.user_id)["items"]
        self.assertEqual([m["body"] for m in got], ["صباح الخير", "ثانية"])
        self.assertEqual(sm.summary(self.db, self.a)["unread"], 2, "reading the list is not opening the message")
        sm.seen(self.db, self.ctx, second["id"])                       # the writer's own screen marks nothing
        self.assertEqual(sm.summary(self.db, self.a)["unread"], 2)
        self.assertEqual(sm.seen(self.db, self.a, first["id"])["unread"], 1, "only down to the message shown")
        at = sm.conversation(self.db, self.ctx, self.a.user_id)["items"][0]["seen_at"]
        self.assertTrue(at)
        sm.seen(self.db, self.a, second["id"])
        self.assertEqual(sm.conversation(self.db, self.ctx, self.a.user_id)["items"][0]["seen_at"], at)

    def test_seen_never_reaches_another_senders_message(self):
        self.say(self.m, self.a, "من المدير")
        mine = self.say(self.ctx, self.a)
        self.assertEqual(sm.seen(self.db, self.a, mine["id"])["unread"], 1)

    def test_a_third_person_reads_nothing_even_the_owner(self):
        x = self.say(self.m, self.a, "بيننا", task=True)
        self.assertEqual(sm.conversation(self.db, self.ctx, self.a.user_id)["items"], [])
        self.assertEqual(sm.tasks(self.db, self.ctx), {"mine": [], "given": []})
        for call in (lambda: sm.seen(self.db, self.ctx, x["id"]),
                     lambda: sm.set_state(self.db, self.ctx, x["id"], "done"),
                     lambda: sm.conversation(self.db, self.ctx, self.a.user_id, before=x["id"]),
                     lambda: self.say(self.ctx, self.a, reply_to=x["id"])):
            self.assertRaises(NotFound, call)
        self.assertEqual(self.rows(), 1)

    def test_another_pharmacy_is_out_of_reach(self):
        accounts.create_organization(self.db, name="صيدلية أخرى", owner_username="other",
                                     owner_full_name="غريب", owner_password=PW)
        other = self.login("other", PW)
        self.assertRaises(NotFound, self.say, self.ctx, other)
        self.assertNotIn(other.user_id, [p["id"] for p in sm.people(self.db, self.ctx)])
        x = self.say(self.ctx, self.a)
        self.assertRaises(NotFound, sm.seen, self.db, other, x["id"])

    def test_wrong_entries_are_refused_and_write_nothing(self):
        today = local_today()
        for code, kw in (("empty", {"text": "  "}), ("empty", {"text": None}), ("too_long", {"text": "ا" * 1001}),
                         ("kind_invalid", {"task": "yes"}), ("due_needs_task", {"due": today.isoformat()}),
                         ("due_invalid", {"task": True, "due": "31/31/2026"}), ("due_invalid", {"task": True, "due": 5}),
                         ("due_past", {"task": True, "due": (today - timedelta(days=1)).isoformat()}),
                         ("due_far", {"task": True, "due": (today + timedelta(days=367)).isoformat()})):
            with self.subTest(code=code, kw=kw), self.assertRaises(ValidationFailed) as e:
                self.say(self.ctx, self.a, **{"text": "نص", **kw})
            self.assertEqual(e.exception.code, code)
        with self.assertRaises(ValidationFailed) as e:
            self.say(self.ctx, self.ctx)
        self.assertEqual(e.exception.code, "to_self")
        for to in (None, "", "nobody", 7):
            self.assertRaises(NotFound, sm.post, self.db, self.ctx, to, "نص")
        self.assertEqual(self.rows(), 0)

    def test_a_stopped_person_is_read_and_not_written_to(self):
        self.say(self.a, self.ctx, "قبل ما أمشي")
        people.set_active(self.db, self.ctx, self.a.user_id, False)
        p = next(p for p in sm.people(self.db, self.ctx) if p["id"] == self.a.user_id)
        self.assertEqual((p["active"], p["unread"]), (False, 1))
        self.assertEqual(len(sm.conversation(self.db, self.ctx, self.a.user_id)["items"]), 1)
        self.assertRaises(NotFound, self.say, self.ctx, self.a)

    def test_pages_go_back_without_a_hole_or_a_repeat(self):
        for i in range(7):
            self.say(self.ctx, self.a, str(i))
        got, before = [], None
        for _ in range(4):
            page = sm.conversation(self.db, self.a, self.ctx.user_id, limit=3, before=before)
            got = [m["body"] for m in page["items"]] + got
            before = page["items"][0]["id"]
            if not page["more"]:
                break
        self.assertEqual(got, list("0123456"))

    def test_a_page_says_how_many_he_has_not_read_above_it(self):
        self.say(self.m, self.a, "من غيره")                                 # another sender's and his own are not counted
        ids = [self.say(self.ctx, self.a, str(n))["id"] for n in range(8)]
        self.say(self.a, self.ctx, "رد")

        def above(**page):
            return sm.conversation(self.db, self.a, self.ctx.user_id, **page)["unread_above"]
        self.assertEqual((above(limit=4), above(limit=2, before=ids[4]), above(limit=9)), (5, 2, 0))
        sm.seen(self.db, self.a, ids[3])
        self.assertEqual((above(limit=4), above(limit=2, before=ids[4])), (1, 0))
        self.assertEqual(sm.conversation(self.db, self.ctx, self.a.user_id, limit=4)["unread_above"], 0)

    def test_a_reply_quotes_and_the_newest_conversation_is_first(self):
        x = self.say(self.ctx, self.a, "س" * 300)
        y = self.say(self.a, self.ctx, "حاضر", reply_to=x["id"])
        self.assertEqual((y["reply_to"]["id"], len(y["reply_to"]["preview"])), (x["id"], sm.REPLY_PREVIEW))
        self.say(self.m, self.ctx)
        self.assertEqual([p["name"] for p in sm.people(self.db, self.ctx)], ["مدير", "منى"])

    def test_the_permission_closes_every_door(self):
        people.set_exception(self.db, self.ctx, self.a.user_id, "staff.messages", "deny")
        a = self.login("asst", PW)
        for call in (lambda: sm.people(self.db, a), lambda: sm.summary(self.db, a), lambda: sm.tasks(self.db, a),
                     lambda: sm.conversation(self.db, a, self.ctx.user_id), lambda: self.say(a, self.ctx),
                     lambda: sm.seen(self.db, a, "x"), lambda: sm.set_state(self.db, a, "x", "done")):
            self.assertRaises(Forbidden, call)

    def test_the_audit_log_has_the_act_without_the_text(self):
        x = self.say(self.ctx, self.a, "كلام خاص", task=True)
        sm.set_state(self.db, self.a, x["id"], "done")
        rows = self.db.all("SELECT action, before_json, after_json FROM audit_log WHERE entity_id=? ORDER BY at, id", (x["id"],))
        self.assertEqual([r["action"] for r in rows], ["staff_msg.post", "staff_msg.state"])
        self.assertNotIn("كلام", "".join(str(r["after_json"]) + str(r["before_json"]) for r in rows))


class TestTasks(Base):
    def test_the_receiver_finishes_and_the_writer_sees_when(self):
        t = self.say(self.ctx, self.a, "رص الأدراج", task=True, due=local_today().isoformat())
        self.assertEqual((t["state"], t["overdue"]), ("open", False))
        self.assertEqual(sm.summary(self.db, self.a), {"unread": 1, "open_tasks": 1, "overdue": 0})
        done = sm.set_state(self.db, self.a, t["id"], "done")
        self.assertTrue(done["done_at"] and done["seen_at"])
        given = sm.tasks(self.db, self.ctx)["given"]
        self.assertEqual([(g["state"], g["done_at"]) for g in given], [("done", done["done_at"])])
        again = sm.set_state(self.db, self.a, t["id"], "done")          # a second press keeps the first time
        self.assertEqual(again["done_at"], done["done_at"])
        self.assertEqual(sm.set_state(self.db, self.a, t["id"], "open")["done_at"], None)

    def test_each_side_has_its_own_button_only(self):
        t = self.say(self.ctx, self.a, task=True)
        self.assertRaises(Conflict, sm.set_state, self.db, self.ctx, t["id"], "done")
        self.assertRaises(Conflict, sm.set_state, self.db, self.a, t["id"], "cancelled")
        self.assertEqual(sm.set_state(self.db, self.ctx, t["id"], "cancelled")["state"], "cancelled")
        self.assertRaises(Conflict, sm.set_state, self.db, self.a, t["id"], "done")
        d = self.say(self.ctx, self.a, task=True)
        sm.set_state(self.db, self.a, d["id"], "done")
        self.assertRaises(Conflict, sm.set_state, self.db, self.ctx, d["id"], "cancelled")

    def test_a_message_is_not_a_task_and_a_wrong_state_is_refused(self):
        x, t = self.say(self.ctx, self.a), self.say(self.ctx, self.a, task=True)
        for mid, state in ((x["id"], "done"), (t["id"], "finished"), (t["id"], None)):
            self.assertRaises(DomainError, sm.set_state, self.db, self.a, mid, state)

    def test_late_first_then_near_then_no_day_and_closed_ones_leave_after_a_week(self):
        today = local_today()
        self.say(self.ctx, self.a, "بلا يوم", task=True)
        self.say(self.ctx, self.a, "قريبة", task=True, due=(today + timedelta(days=1)).isoformat())
        late = self.say(self.ctx, self.a, "متأخرة", task=True, due=today.isoformat())
        old = self.say(self.ctx, self.a, "قديمة", task=True)
        sm.set_state(self.db, self.a, old["id"], "done")
        with self.db.transaction():
            self.db.execute("UPDATE staff_messages SET due_date=? WHERE id=?", ((today - timedelta(days=2)).isoformat(), late["id"]))
        self.assertEqual([t["body"] for t in sm.tasks(self.db, self.a)["mine"]], ["متأخرة", "قريبة", "بلا يوم", "قديمة"])
        self.assertTrue(sm.tasks(self.db, self.a)["mine"][0]["overdue"])
        self.assertEqual(sm.summary(self.db, self.a)["overdue"], 1)
        home = [(a["level"], a["text"]) for a in reports.home(self.db, self.a)["alerts"] if a["link"] == "#/messages"]
        self.assertEqual(home, [("error", "1 مهمة متأخرة مطلوبة منك"), ("info", "2 مهمة مفتوحة مطلوبة منك")])
        self.assertNotIn("#/messages", [a["link"] for a in reports.home(self.db, self.ctx)["alerts"]])
        with self.db.transaction():
            self.db.execute("UPDATE staff_messages SET done_at='2026-01-01T00:00:00.000000Z' WHERE id=?", (old["id"],))
        self.assertNotIn("قديمة", [t["body"] for t in sm.tasks(self.db, self.a)["mine"]])


class TestRoutes(Base):
    def test_the_whole_way_over_http_and_one_key_writes_once(self):
        self.http_login()
        to = next(p for p in self.c.get("/api/staff-messages/people").json()["people"] if p["name"] == "منى")
        send = {"to": to["id"], "text": "<b>عد الفكة</b>", "task": True}
        key = {**H, "Idempotency-Key": "stm-key-0001"}
        r1, r2 = (self.c.post("/api/staff-messages", json=send, headers=key) for _ in range(2))
        self.assertEqual((r1.status_code, r1.json()["id"]), (200, r2.json()["id"]))
        self.assertEqual(self.rows(), 1)
        self.http_login("asst", PW)
        self.assertEqual(self.c.get("/api/staff-messages/summary").json()["unread"], 1)
        got = self.c.get(f"/api/staff-messages?with={self.ctx.user_id}").json()["items"]
        self.assertEqual(got[0]["body"], "<b>عد الفكة</b>")
        self.assertEqual(self.c.post(f"/api/staff-messages/{got[0]['id']}/seen", json={}, headers=H).json()["unread"], 0)
        r = self.c.post(f"/api/staff-messages/{got[0]['id']}/state", json={"state": "done"}, headers=H)
        self.assertEqual(r.json()["state"], "done")
        r = self.c.post("/api/staff-messages", json={"to": self.ctx.user_id, "text": ""}, headers={**H, "X-UI-Lang": "en"})
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, "Write the message first"))

    def test_a_pin_sign_in_still_reaches_its_tasks(self):
        from app.core.permissions import PIN_SESSION_PERMISSIONS
        self.assertIn("staff.messages", PIN_SESSION_PERMISSIONS)
