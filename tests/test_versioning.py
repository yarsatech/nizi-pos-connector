"""SemVer parsing and precedence shared by application OTA and firmware checks (ISO/IEC 25010 functional correctness)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from ota.versioning import Version, is_newer, parse_version


class TestParseVersion(unittest.TestCase):

    def test_plain_and_prefixed(self):
        self.assertEqual(parse_version("2.0.0"), Version((2, 0, 0)))
        self.assertEqual(parse_version("v1.2.3").release, (1, 2, 3))
        self.assertEqual(parse_version("V1.2.3").release, (1, 2, 3))

    def test_prerelease_identifiers(self):
        v = parse_version("2.3.0-rc.1")
        self.assertEqual(v.release, (2, 3, 0))
        self.assertEqual(v.prerelease, ("rc", 1))

    def test_build_metadata_ignored(self):
        self.assertEqual(parse_version("2.2.0+build.7"), parse_version("2.2.0"))

    def test_firmware_identifier_skips_model_digits(self):
        self.assertEqual(parse_version("FW-B31-v1.2.0").release, (1, 2, 0))

    def test_unparseable(self):
        self.assertIsNone(parse_version(""))
        self.assertIsNone(parse_version(None))
        self.assertIsNone(parse_version("latest"))


class TestPrecedence(unittest.TestCase):

    def test_numeric_ordering(self):
        self.assertTrue(is_newer("2.0.1", "2.0.0"))
        self.assertTrue(is_newer("1.3.0", "1.2.0"))
        self.assertTrue(is_newer("3.0.0", "2.9.9"))
        self.assertTrue(is_newer("2.10.0", "2.9.0"))
        self.assertFalse(is_newer("2.0.0", "2.0.0"))
        self.assertFalse(is_newer("1.9.9", "2.0.0"))

    def test_trailing_zeros_are_equal(self):
        self.assertFalse(is_newer("1.2.0", "1.2"))
        self.assertFalse(is_newer("1.2", "1.2.0"))

    def test_prerelease_sorts_below_release(self):
        self.assertFalse(is_newer("2.3.0-rc1", "2.3.0"))
        self.assertTrue(is_newer("2.3.0", "2.3.0-rc1"))
        self.assertTrue(is_newer("2.3.0-rc1", "2.2.9"))
        # Regression: "2.3.0-rc1" previously parsed as (2, 3, 1).
        self.assertFalse(is_newer("2.3.0-rc1", "2.3.1"))

    def test_prerelease_identifier_ordering(self):
        self.assertTrue(is_newer("1.0.0-rc.2", "1.0.0-rc.1"))
        self.assertTrue(is_newer("1.0.0-rc.10", "1.0.0-rc.2"))
        self.assertTrue(is_newer("1.0.0-beta", "1.0.0-alpha"))
        self.assertTrue(is_newer("1.0.0-alpha", "1.0.0-1"))

    def test_unparseable_inputs(self):
        self.assertFalse(is_newer("garbage", "1.0.0"))
        self.assertTrue(is_newer("1.0.0", "garbage"))


if __name__ == "__main__":
    unittest.main()
