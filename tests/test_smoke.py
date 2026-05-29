"""Smoke test that the package imports and reports its version."""

import unittest

import modulith_android


class SmokeTests(unittest.TestCase):
    def test_version_is_declared(self) -> None:
        self.assertEqual(modulith_android.__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
