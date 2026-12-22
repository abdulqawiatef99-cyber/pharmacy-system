"""The sessions the https switch ends, and the ones it leaves: `accounts.end_network_sessions`.

The switch belongs to this PC: when the https key of the shop network changes, every session that came in from a
network address ends, so a phone cannot carry an owner's session from https to the plain address and back (Codex on
886). What this file holds down:

- a session from the shop network ends, and so does one from a VPN address;
- loopback stays, including the ipv4-mapped form of loopback, because the cashier window on this PC talks to
  127.0.0.1 and must not be signed out by a switch it never used;
- a session with no address at all is not ended: no address is not a connection from the network;
- the same value does not end anything: the caller only ends sessions when the key itself changed.

If `end_network_sessions` is removed or its loopback test is inverted, these fail. Synthetic data only.
"""
import ipaddress
import unittest
from datetime import timedelta

from app.core import accounts, security
from app.db import new_id
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_api import APICase, H

NETWORK = "192.168.1.50"          # a phone on the shop Wi-Fi
VPN = "10.8.0.6"                  # a phone or a laptop on the VPN
LOOPBACK = "127.0.0.1"            # the cashier window on this PC
MAPPED_LOOPBACK = "::ffff:127.0.0.1"


class SessionsCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.now = accounts.utcnow()

    def session(self, ip):
        """One live session, from `ip` (None or "" = no address recorded)."""
        sid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO sessions (id, token_hash, user_id, org_id, created_at, expires_at,"
                            " last_seen_at, ip) VALUES (?,?,?,?,?,?,?,?)",
                            (sid, security.token_hash(security.new_token()), self.ctx.user_id, self.ctx.org_id,
                             accounts.iso(self.now), accounts.iso(self.now + timedelta(days=1)),
                             accounts.iso(self.now), ip))
        return sid

    def revoked(self, sid):
        return self.db.one("SELECT revoked_at FROM sessions WHERE id=?", (sid,))["revoked_at"]


class TestWhatEnds(SessionsCase):
    def test_the_network_and_the_vpn_end_and_loopback_stays(self):
        phone, vpn = self.session(NETWORK), self.session(VPN)
        here, mapped = self.session(LOOPBACK), self.session(MAPPED_LOOPBACK)
        with self.db.transaction():                 # the caller's transaction: the switch writes and ends together
            ended = accounts.end_network_sessions(self.db)
        self.assertEqual(ended, 2)
        self.assertIsNotNone(self.revoked(phone), "a session from the shop network must end with the switch")
        self.assertIsNotNone(self.revoked(vpn), "a VPN address is not this device")
        self.assertIsNone(self.revoked(here), "the cashier window on this PC must stay signed in")
        self.assertIsNone(self.revoked(mapped), "the ipv4-mapped form of loopback is still loopback")

    def test_a_session_with_no_address_is_not_ended(self):
        nothing, empty = self.session(None), self.session("")
        with self.db.transaction():
            self.assertEqual(accounts.end_network_sessions(self.db), 0)
        self.assertIsNone(self.revoked(nothing))
        self.assertIsNone(self.revoked(empty))

    def test_something_that_is_not_an_address_is_not_a_connection_from_the_network(self):
        odd = self.session("not-an-address")
        with self.db.transaction():
            self.assertEqual(accounts.end_network_sessions(self.db), 0)
        self.assertIsNone(self.revoked(odd))

    def test_an_already_revoked_session_is_not_counted_twice(self):
        phone = self.session(NETWORK)
        with self.db.transaction():
            self.assertEqual(accounts.end_network_sessions(self.db), 1)
        with self.db.transaction():
            self.assertEqual(accounts.end_network_sessions(self.db), 0, "a second call has nothing left to end")
        self.assertIsNotNone(self.revoked(phone))

    def test_the_loopback_test_is_the_one_that_keeps_this_device(self):
        # the rule in one line: loopback (and its mapped form) is this device, everything else is the network
        for ip in (LOOPBACK, MAPPED_LOOPBACK):
            address = ipaddress.ip_address(ip)
            self.assertTrue((getattr(address, "ipv4_mapped", None) or address).is_loopback)
        for ip in (NETWORK, VPN):
            address = ipaddress.ip_address(ip)
            self.assertFalse((getattr(address, "ipv4_mapped", None) or address).is_loopback)


class TestTheSwitchIsTheTrigger(APICase):
    PATH = "/api/system/network"

    def setUp(self):
        super().setUp()
        self.http_login()
        self.phone = self.session(NETWORK)
        self.here = self.session(LOOPBACK)

    def session(self, ip):
        sid = new_id()
        now = accounts.utcnow()
        with self.db.transaction():
            self.db.execute("INSERT INTO sessions (id, token_hash, user_id, org_id, created_at, expires_at,"
                            " last_seen_at, ip) VALUES (?,?,?,?,?,?,?,?)",
                            (sid, security.token_hash(security.new_token()), self.ctx.user_id, self.ctx.org_id,
                             accounts.iso(now), accounts.iso(now + timedelta(days=1)), accounts.iso(now), ip))
        return sid

    def revoked(self, sid):
        return self.db.one("SELECT revoked_at FROM sessions WHERE id=?", (sid,))["revoked_at"]

    def put(self, **body):
        r = self.c.put(self.PATH, json=body, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_same_value_ends_nothing(self):
        self.put(https=False)                     # a fresh install starts on https: this is the change
        before = {sid: self.revoked(sid) for sid in (self.phone, self.here)}
        self.put(https=False)                     # the same value again: the key did not change
        self.assertEqual({sid: self.revoked(sid) for sid in (self.phone, self.here)}, before,
                         "a write that does not change the https key must not end any session")

    def test_the_same_value_ends_nothing_even_for_a_session_opened_since(self):
        self.put(https=False)
        since = self.session(NETWORK)   # a phone that signed in after the switch was last written
        self.put(https=False)           # the same value: the key did not change
        self.assertIsNone(self.revoked(since),
                          "a write that does not change the https key must not end a session that arrived since")

    def test_changing_the_key_ends_the_phones_and_keeps_this_device(self):
        self.put(https=False)
        self.assertIsNotNone(self.revoked(self.phone), "the switch changed: the phones sign in once")
        self.assertIsNone(self.revoked(self.here), "the cashier window on this PC stays")
