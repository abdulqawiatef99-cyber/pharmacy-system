"""Test defaults shared by HTTP and browser servers, including Windows suite runs."""
import os

os.environ.setdefault("PHARM_TEST_OFFLINE_UPDATE", "1")

# The program counts the day on the pharmacy's clock (Africa/Cairo) and the pharmacy PC runs on that clock.
# Many tests build "today" from the machine clock, so on a UTC runner they disagreed with the program for two
# hours every night (00:00-02:00 Cairo) and the whole suite went red. Run the suite on the pharmacy's clock.
# Windows has no tzset; its runner keeps its own clock (the Cairo-pinned tests there handle it).
import time

if hasattr(time, "tzset"):
    os.environ.setdefault("TZ", "Africa/Cairo")
    time.tzset()

# Existing HTTP tests model the cashier's local browser. LAN tests specify their own peer.
from starlette.testclient import TestClient

test_client_defaults = TestClient.__init__.__defaults__
if test_client_defaults and test_client_defaults[-1] == ("testclient", 50000):
    TestClient.__init__.__defaults__ = (*test_client_defaults[:-1], ("127.0.0.1", 50000))
