"""Review full-2026-12-04, M-064 (P2): a failed print showed the raw Python text after the Arabic prefix -
«تعذر الوصول للطابعة: [Errno 111] Connection refused», «invalid literal for int() with base 10: '192.168.1.50'» -
which tells the person at the counter nothing. The reason is now one Arabic sentence with the error number kept
for support. Fails on develop 3670561."""
import errno
import socket
import unittest

from app.printing import escpos


class TestPrinterReason(unittest.TestCase):
    def test_a_refused_connection_is_one_arabic_sentence(self):
        text = escpos.send_reason(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))
        self.assertIn("راجع العنوان والمنفذ في الإعدادات", text)   # something answered on that port
        # the number is the platform's own: 111 on Linux, 10061 on Windows, and support reads what the run gave
        self.assertIn(f"كود {errno.ECONNREFUSED}", text)
        self.assertNotIn("Connection refused", text)
        self.assertNotIn("[Errno", text)

    def test_a_bad_address_shows_the_real_format(self):
        text = escpos.send_reason(ValueError("invalid literal for int() with base 10: '192.168.1.50'"))
        self.assertIn("إعداد الطابعة غير صحيح", text)
        self.assertIn("tcp:192.168.1.50:9100", text)          # send() parses tcp:, not net:
        self.assertNotIn("net:", text)
        self.assertNotIn("invalid literal", text)

    def test_the_other_common_cases_have_their_own_words(self):
        cases = {
            escpos.send_reason(socket.timeout("timed out")): "ماردتش في الوقت المحدد",
            escpos.send_reason(socket.gaierror(-2, "Name or service not known")): "مش معروف على الشبكة",
            escpos.send_reason(FileNotFoundError(2, "No such file or directory")): "مسار الطابعة مش موجود",
            escpos.send_reason(PermissionError(13, "Permission denied")): "مش مسموح له يطبع",
            escpos.send_reason(OSError(errno.EHOSTUNREACH, "No route to host")): "الواي فاي أو الكابل",
            escpos.send_reason(OSError(errno.ENETUNREACH, "Network is unreachable")): "الواي فاي أو الكابل",
        }
        for text, expected in cases.items():
            with self.subTest(expected=expected):
                self.assertIn(expected, text)
                self.assertNotIn("Errno", text)
        # a negative code means nothing to support, so it is not shown; a real one is
        self.assertNotIn("كود -2", escpos.send_reason(socket.gaierror(-2, "Name or service not known")))
        self.assertIn(f"كود {errno.EHOSTUNREACH}",
                      escpos.send_reason(OSError(errno.EHOSTUNREACH, "No route to host")))

    def test_a_windows_queue_error_reaches_the_screen_as_words(self):
        # win32print raises pywintypes.error, which is neither OSError nor ValueError: it used to reach the
        # checkout screen as "(1801, 'OpenPrinter', 'The printer name is invalid.')" (M-064 review)
        import sys
        import types

        class WinErr(Exception):
            pass

        fake = types.SimpleNamespace(
            OpenPrinter=lambda name: (_ for _ in ()).throw(WinErr(1801, "OpenPrinter", "The printer name is invalid.")))
        sys.modules["win32print"] = fake
        try:
            with self.assertRaises(escpos.PrinterError) as caught:
                escpos._send_windows("Wrong queue", b"data")
        finally:
            sys.modules.pop("win32print", None)
        text = str(caught.exception)
        self.assertIn("راجع اسم الطابعة في الإعدادات", text)
        self.assertIn("كود 1801", text)
        self.assertNotIn("OpenPrinter", text)
        self.assertNotIn("invalid", text)

    def test_the_windows_driver_text_is_arabic_with_its_code(self):
        from app.printing import driver

        class WinError(Exception):
            pass

        err = WinError(1801, "CreateDC", "The specified printer name is invalid")
        text = driver.win_error_text(err, "طابعة ويندوز «X» غير موجودة أو غير متاحة")
        self.assertIn("غير متاحة", text)
        self.assertIn("كود 1801", text)
        self.assertNotIn("CreateDC", text)
        self.assertNotIn("invalid", text)
        plain = driver.win_error_text(WinError("no code"), "تعذرت الطباعة عن طريق تعريف ويندوز")
        self.assertNotIn("كود", plain)


if __name__ == "__main__":
    unittest.main()
