"""Read and validate ``modulith.toml``.

The config has four sections:

- ``[scan]`` — ``root_package`` (string) is the Java/Kotlin root package the
  visibility analyzer uses to scope its import-index scan.
- ``[layers]`` — ``names`` (list of strings) is the ordered list of layer
  names. Modules whose first segment isn't in this list are still parsed
  for edges but excluded from violation checking.
- ``[visibility]`` — ``target_modules`` (list of Gradle paths) selects the
  modules whose public API is enumerated. Optional; missing means skip the
  visibility audit.
- ``[[violations]]`` — array of tables, each with ``from`` and ``to`` layer
  names. Each entry defines one forbidden directed edge between layers.
  Optional; missing means no violation rules are active.

A missing ``modulith.toml`` is a hard error with a "run ``modulith-android
init``" hint. Malformed entries inside an otherwise present file raise
``ValueError`` with a precise message.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover — exercised only on 3.10
    import tomli as tomllib


@dataclass(frozen=True)
class ScanConfig:
    root_package: str


@dataclass(frozen=True)
class LayersConfig:
    names: tuple[str, ...]


@dataclass(frozen=True)
class VisibilityConfig:
    target_modules: tuple[str, ...] = ()


@dataclass(frozen=True)
class ViolationRule:
    from_layer: str
    to_layer: str


@dataclass(frozen=True)
class ModulithConfig:
    scan: ScanConfig
    layers: LayersConfig
    visibility: VisibilityConfig = field(default_factory=VisibilityConfig)
    violations: tuple[ViolationRule, ...] = ()

    def violations_as_frozenset(self) -> frozenset[tuple[str, str]]:
        return frozenset((r.from_layer, r.to_layer) for r in self.violations)


def load_config(path: Path) -> ModulithConfig:
    """Parse ``modulith.toml`` at ``path`` and return a ``ModulithConfig``.

    Raises:
        FileNotFoundError: if ``path`` does not exist.
        ValueError: if the file is present but malformed (missing required
            section, wrong types, empty layer list, etc.).
    """
    if not path.exists():
        raise FileNotFoundError(
            f"No modulith.toml found at {path}. "
            "Run `modulith-android init` to create one."
        )
    try:
        raw = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"modulith.toml at {path} is not valid TOML: {exc}") from exc

    return _from_mapping(raw, path)


def _from_mapping(raw: dict[str, Any], path: Path) -> ModulithConfig:
    scan_raw = raw.get("scan")
    if not isinstance(scan_raw, dict):
        raise ValueError(
            f"modulith.toml at {path} is missing the required [scan] section."
        )
    root_package = scan_raw.get("root_package")
    if not isinstance(root_package, str) or not root_package.strip():
        raise ValueError(
            f"modulith.toml at {path}: [scan].root_package must be a non-empty string."
        )

    layers_raw = raw.get("layers")
    if not isinstance(layers_raw, dict):
        raise ValueError(
            f"modulith.toml at {path} is missing the required [layers] section."
        )
    names = layers_raw.get("names")
    if not isinstance(names, list) or not names:
        raise ValueError(
            f"modulith.toml at {path}: [layers].names must be a non-empty list of strings."
        )
    if not all(isinstance(n, str) and n for n in names):
        raise ValueError(
            f"modulith.toml at {path}: [layers].names entries must be non-empty strings."
        )
    layers = LayersConfig(names=tuple(names))

    visibility_raw = raw.get("visibility")
    if visibility_raw is None:
        visibility = VisibilityConfig()
    elif isinstance(visibility_raw, dict):
        targets = visibility_raw.get("target_modules", [])
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
            raise ValueError(
                f"modulith.toml at {path}: [visibility].target_modules must be a list of "
                "Gradle path strings."
            )
        visibility = VisibilityConfig(target_modules=tuple(targets))
    else:
        raise ValueError(
            f"modulith.toml at {path}: [visibility] must be a table."
        )

    violations_raw = raw.get("violations", [])
    if not isinstance(violations_raw, list):
        raise ValueError(
            f"modulith.toml at {path}: [[violations]] entries must form an array of tables."
        )
    rules: list[ViolationRule] = []
    for idx, entry in enumerate(violations_raw):
        if not isinstance(entry, dict):
            raise ValueError(
                f"modulith.toml at {path}: [[violations]][{idx}] must be a table "
                "with `from` and `to` keys."
            )
        frm = entry.get("from")
        to = entry.get("to")
        if not isinstance(frm, str) or not isinstance(to, str) or not frm or not to:
            raise ValueError(
                f"modulith.toml at {path}: [[violations]][{idx}] must have non-empty "
                "string values for `from` and `to`."
            )
        rules.append(ViolationRule(from_layer=frm, to_layer=to))

    return ModulithConfig(
        scan=ScanConfig(root_package=root_package),
        layers=layers,
        visibility=visibility,
        violations=tuple(rules),
    )
