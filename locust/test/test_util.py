from locust.util.flags import FALSY_VALUES, env_flag
from locust.util.rounding import proper_round
from locust.util.timespan import parse_timespan
from locust.util.url import is_url

import os
import unittest
from unittest import mock


class TestParseTimespan(unittest.TestCase):
    def test_parse_timespan_invalid_values(self):
        self.assertRaises(ValueError, parse_timespan, None)
        self.assertRaises(ValueError, parse_timespan, "")
        self.assertRaises(ValueError, parse_timespan, "q")

    def test_parse_timespan(self):
        self.assertEqual(7, parse_timespan("7"))
        self.assertEqual(7, parse_timespan("7s"))
        self.assertEqual(60, parse_timespan("1m"))
        self.assertEqual(7200, parse_timespan("2h"))
        self.assertEqual(3787, parse_timespan("1h3m7s"))

    def test_parse_timespan_rejects_trailing_junk(self):
        # Strings with digits after a valid pattern but missing a unit suffix
        # must raise ValueError; before the fix they were silently accepted.
        self.assertRaises(ValueError, parse_timespan, "1h2m3")  # trailing '3' has no unit
        self.assertRaises(ValueError, parse_timespan, "2h3m5s6")  # trailing '6' has no unit
        self.assertRaises(ValueError, parse_timespan, "1h30")  # '30' has no unit
        self.assertRaises(ValueError, parse_timespan, "30m45")  # '45' has no unit


class TestIsUrl(unittest.TestCase):
    def test_url_requires_host(self):
        self.assertFalse(is_url("http://"))


class TestRounding(unittest.TestCase):
    def test_rounding_down(self):
        self.assertEqual(1, proper_round(1.499999999))
        self.assertEqual(5, proper_round(5.499999999))
        self.assertEqual(2, proper_round(2.05))
        self.assertEqual(3, proper_round(3.05))

    def test_rounding_up(self):
        self.assertEqual(2, proper_round(1.5))
        self.assertEqual(3, proper_round(2.5))
        self.assertEqual(4, proper_round(3.5))
        self.assertEqual(5, proper_round(4.5))
        self.assertEqual(6, proper_round(5.5))

    def test_proper_round_integer_input_with_digits(self):
        # proper_round(int, digits) must not corrupt the value by adding an
        # oversized epsilon.  Before the fix, str(0)='0' has length 1, so the
        # epsilon was 10**(-2)=0.01, which survived round(..., 2) intact.
        self.assertEqual(0.0, proper_round(0, 2))
        self.assertEqual(1.0, proper_round(1, 2))
        self.assertEqual(5.0, proper_round(5, 2))
        self.assertEqual(9.0, proper_round(9, 2))


class TestEnvFlag(unittest.TestCase):
    """On/off spelling for the environment variables read before the option parser runs."""

    @mock.patch.dict(os.environ, {}, clear=True)
    def test_unset_is_off(self):
        self.assertFalse(env_flag("LOCUST_SKIP_MONKEY_PATCH"))

    @mock.patch.dict(os.environ, {}, clear=True)
    def test_falsy_values_are_off(self):
        for value in FALSY_VALUES:
            with self.subTest(value=value):
                os.environ["LOCUST_TEST_FLAG"] = value
                self.assertFalse(env_flag("LOCUST_TEST_FLAG"))

    @mock.patch.dict(os.environ, {}, clear=True)
    def test_other_values_are_on(self):
        # LOCUST_SKIP_MONKEY_PATCH=1 is what the documentation tells people to set,
        # and a variable that is only set to switch a feature on may hold anything.
        for value in ("1", "true", "TRUE", "Yes", "on", "please"):
            with self.subTest(value=value):
                os.environ["LOCUST_TEST_FLAG"] = value
                self.assertTrue(env_flag("LOCUST_TEST_FLAG"))
