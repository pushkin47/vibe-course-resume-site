"""Тесты обработчика формы. Запуск: python3 -m unittest discover -s app -v"""

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import server


class ValidateTest(unittest.TestCase):
    def good(self, **over):
        fields = {"name": "Павел", "contact": "@pavel", "message": "Падают продажи в корзине"}
        fields.update(over)
        return fields

    def test_good_lead_passes(self):
        lead, error = server.validate(self.good())
        self.assertIsNone(error)
        self.assertEqual(lead["name"], "Павел")

    def test_spaces_only_name_is_rejected(self):
        _, error = server.validate(self.good(name="   "))
        self.assertEqual(error, server.ERRORS["name"])

    def test_short_message_is_rejected(self):
        _, error = server.validate(self.good(message="привет"))
        self.assertEqual(error, server.ERRORS["message"])

    def test_too_long_message_is_rejected(self):
        _, error = server.validate(self.good(message="а" * 3001))
        self.assertEqual(error, server.ERRORS["message"])

    def test_missing_contact_is_rejected(self):
        fields = self.good()
        del fields["contact"]
        _, error = server.validate(fields)
        self.assertEqual(error, server.ERRORS["contact"])

    def test_honeypot(self):
        self.assertTrue(server.is_bot({"website": "http://spam"}))
        self.assertFalse(server.is_bot({"website": ""}))


class RateLimiterTest(unittest.TestCase):
    def test_sixth_lead_in_window_is_blocked_and_window_expires(self):
        now = [0.0]
        limiter = server.RateLimiter(window=600, limit=5, clock=lambda: now[0])
        self.assertTrue(all(limiter.allow("1.2.3.4") for _ in range(5)))
        self.assertFalse(limiter.allow("1.2.3.4"))
        self.assertTrue(limiter.allow("5.6.7.8"), "другой адрес не страдает")
        now[0] = 601
        self.assertTrue(limiter.allow("1.2.3.4"), "после окна снова можно")


class HttpTest(unittest.TestCase):
    """Поднимает настоящий сервер на свободном порту и шлёт в него запросы."""

    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {"SERVE_STATIC": "1"}, clear=False)
        cls.env.start()
        for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "SMTP_HOST"):
            os.environ.pop(key, None)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.env.stop()

    def setUp(self):
        server.limiter = server.RateLimiter()

    def post(self, data, accept="application/json"):
        body = urllib.parse.urlencode(data).encode()
        request = urllib.request.Request(
            self.base + "/api/lead", data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": accept},
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_valid_lead_is_accepted(self):
        with self.assertLogs("lead", "WARNING"):
            status, data = self.post({"name": "Павел", "contact": "@pavel", "message": "Падают продажи в корзине"})
        self.assertEqual((status, data), (200, {"ok": True}))

    def test_invalid_lead_returns_human_error(self):
        status, data = self.post({"name": "Павел", "contact": "", "message": "Падают продажи в корзине"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], server.ERRORS["contact"])

    def test_bot_is_silently_dropped(self):
        with mock.patch.object(server, "deliver") as deliver:
            status, _ = self.post({"name": "x", "contact": "xxx", "message": "spam spam spam", "website": "http://x"})
        self.assertEqual(status, 200)
        deliver.assert_not_called()

    def test_delivery_failure_is_reported(self):
        with mock.patch.object(server, "deliver", return_value=False):
            status, data = self.post({"name": "Павел", "contact": "@pavel", "message": "Падают продажи в корзине"})
        self.assertEqual(status, 502)
        self.assertIn("почту", data["error"])

    def test_rate_limit(self):
        lead = {"name": "Павел", "contact": "@pavel", "message": "Падают продажи в корзине"}
        with mock.patch.object(server, "deliver", return_value=True):
            codes = [self.post(lead)[0] for _ in range(6)]
        self.assertEqual(codes, [200] * 5 + [429])

    def test_multipart_from_browser_keeps_cyrillic(self):
        # Так отправляет форму fetch с FormData: multipart без указания кодировки у частей.
        boundary = "----test"
        parts = {"name": "Павел", "contact": "@pavel", "message": "Падают продажи в корзине"}
        body = "".join(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n" for k, v in parts.items()
        ) + f"--{boundary}--\r\n"
        fields = server.parse_form(f"multipart/form-data; boundary={boundary}", body.encode("utf-8"))
        self.assertEqual(fields, parts)

    def test_unknown_page_gets_custom_404(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/net-takoy-stranicy")
        self.assertEqual(caught.exception.code, 404)
        self.assertIn("Такой страницы нет", caught.exception.read().decode())


if __name__ == "__main__":
    unittest.main()
