"""Tests for the settings and the log hygiene of the hosted agents. Standard library only."""
import sys
import unittest
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENTS_DIR))
import runtime_config  # noqa: E402

URL = "https://example-gateway.invalid/mcp"


class ConfigTests(unittest.TestCase):
    def test_the_gateway_address_is_required(self):
        for environ in ({}, {"GATEWAY_URL": ""}, {"GATEWAY_URL": "   "}):
            with self.subTest(environ=environ):
                with self.assertRaises(runtime_config.ConfigError):
                    runtime_config.load_config(environ)

    def test_the_gateway_address_must_be_one_https_address(self):
        for bad in ("http://example.invalid/mcp", "example.invalid/mcp", "https://a b.invalid", "https://" + "a" * 400):
            with self.subTest(bad=bad[:30]):
                with self.assertRaises(runtime_config.ConfigError):
                    runtime_config.load_config({"GATEWAY_URL": bad})

    def test_the_approval_wait_defaults_to_600_seconds(self):
        config = runtime_config.load_config({"GATEWAY_URL": URL})
        self.assertEqual(config, {"gateway_url": URL, "approval_wait_seconds": 600})

    def test_the_approval_wait_can_be_set_within_limits(self):
        for value, expected in (("30", 30), ("900", 900), (" 120 ", 120)):
            with self.subTest(value=value):
                config = runtime_config.load_config({"GATEWAY_URL": URL, "APPROVAL_WAIT_SECONDS": value})
                self.assertEqual(config["approval_wait_seconds"], expected)

    def test_the_approval_wait_outside_the_limits_or_not_a_number_is_refused(self):
        for value in ("29", "901", "0", "-5", "ten", "1.5"):
            with self.subTest(value=value):
                with self.assertRaises(runtime_config.ConfigError):
                    runtime_config.load_config({"GATEWAY_URL": URL, "APPROVAL_WAIT_SECONDS": value})

    def test_an_error_message_does_not_repeat_the_address(self):
        try:
            runtime_config.load_config({"GATEWAY_URL": "http://secret-host.invalid/x"})
        except runtime_config.ConfigError as err:
            self.assertNotIn("secret-host", str(err))


class HostSettingsTests(unittest.TestCase):
    def test_the_default_is_the_runtime_mode_with_10_seconds(self):
        for environ in ({}, {"HOST_MODE": "", "POLL_SECONDS": " "}):
            with self.subTest(environ=environ):
                self.assertEqual(runtime_config.load_host_settings(environ), {"mode": "runtime", "poll_seconds": 10})

    def test_each_mode_can_be_chosen(self):
        for value, expected in (("poll", "poll"), (" poll ", "poll"), ("runtime", "runtime")):
            with self.subTest(value=value):
                self.assertEqual(runtime_config.load_host_settings({"HOST_MODE": value})["mode"], expected)

    def test_an_unknown_mode_is_refused(self):
        for value in ("Poll", "web", "polling", "poll,runtime"):
            with self.subTest(value=value):
                with self.assertRaises(runtime_config.ConfigError):
                    runtime_config.load_host_settings({"HOST_MODE": value})

    def test_the_poll_seconds_can_be_set_within_limits(self):
        for value, expected in (("5", 5), ("60", 60), (" 30 ", 30)):
            with self.subTest(value=value):
                self.assertEqual(runtime_config.load_host_settings({"POLL_SECONDS": value})["poll_seconds"], expected)

    def test_poll_seconds_outside_the_limits_or_not_a_number_are_refused(self):
        for value in ("4", "61", "0", "-5", "ten", "1.5"):
            with self.subTest(value=value):
                with self.assertRaises(runtime_config.ConfigError):
                    runtime_config.load_host_settings({"POLL_SECONDS": value})


class RedactorTests(unittest.TestCase):
    def test_a_secret_is_hidden_everywhere_it_appears(self):
        redact = runtime_config.Redactor()
        redact.add("my-secret-key-value")
        self.assertEqual(redact("a my-secret-key-value b my-secret-key-value"), "a *** b ***")

    def test_account_numbers_are_hidden(self):
        redact = runtime_config.Redactor()
        text = "role " + "1234" + "5678" + "9012" + " and 1234567890 (ten digits)"
        self.assertEqual(redact(text), "role ACCOUNT and 1234567890 (ten digits)")

    def test_a_short_or_empty_secret_is_ignored(self):
        redact = runtime_config.Redactor()
        redact.add("")
        redact.add(None)
        redact.add("abc")
        self.assertEqual(redact("abc and more"), "abc and more")

    def test_text_that_is_not_a_string_is_made_into_one(self):
        self.assertEqual(runtime_config.Redactor()(42), "42")


if __name__ == "__main__":
    unittest.main()
