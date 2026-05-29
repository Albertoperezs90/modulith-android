from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.config import load_config

_VALID_TOML = """\
[scan]
root_package = "com.example"

[layers]
names = ["core", "data", "feature", "app"]

[visibility]
target_modules = [":core:logger", ":core:network"]

[[violations]]
from = "core"
to = "data"

[[violations]]
from = "core"
to = "feature"

[[violations]]
from = "data"
to = "feature"
"""


class LoadConfigTest(unittest.TestCase):
    def test_parses_minimal_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modulith.toml"
            path.write_text(_VALID_TOML)
            config = load_config(path)
        self.assertEqual(config.scan.root_package, "com.example")
        self.assertEqual(config.layers.names, ("core", "data", "feature", "app"))
        self.assertEqual(
            config.visibility.target_modules, (":core:logger", ":core:network")
        )
        self.assertEqual(len(config.violations), 3)

    def test_missing_file_raises_with_init_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modulith.toml"
            with self.assertRaises(FileNotFoundError) as ctx:
                load_config(path)
        self.assertIn("modulith-android init", str(ctx.exception))

    def test_missing_scan_section_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modulith.toml"
            path.write_text('[layers]\nnames = ["core"]\n')
            with self.assertRaises(ValueError) as ctx:
                load_config(path)
        self.assertIn("[scan]", str(ctx.exception))

    def test_empty_layers_list_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modulith.toml"
            path.write_text('[scan]\nroot_package = "com.example"\n\n[layers]\nnames = []\n')
            with self.assertRaises(ValueError) as ctx:
                load_config(path)
        self.assertIn("[layers].names", str(ctx.exception))

    def test_violations_as_frozenset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modulith.toml"
            path.write_text(_VALID_TOML)
            config = load_config(path)
        self.assertEqual(
            config.violations_as_frozenset(),
            frozenset(
                {("core", "data"), ("core", "feature"), ("data", "feature")}
            ),
        )

    def test_missing_visibility_section_is_allowed(self) -> None:
        toml = '[scan]\nroot_package = "com.example"\n\n[layers]\nnames = ["core"]\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modulith.toml"
            path.write_text(toml)
            config = load_config(path)
        self.assertEqual(config.visibility.target_modules, ())
        self.assertEqual(config.violations, ())


if __name__ == "__main__":
    unittest.main()
