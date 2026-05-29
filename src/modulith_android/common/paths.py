"""Repo and module-path discovery."""

from __future__ import annotations

import re
from pathlib import Path

_INCLUDE_RE = re.compile(r"""^\s*include\s*\(?\s*['"]:([^'"]+)['"]""")


def discover_modules(repo_root: Path) -> list[str]:
    """Return module Gradle paths (e.g. ``":core:logger"``) from the project's
    settings file.

    Tries ``settings.gradle`` (Groovy DSL) first, then ``settings.gradle.kts``
    (Kotlin DSL). The same ``_INCLUDE_RE`` pattern matches both because the
    ``include(":path")`` / ``include ':path'`` syntax is identical across DSLs.

    Deduplicates while preserving first-seen order to mirror what Gradle does
    when the same ``include`` line appears twice.
    """
    settings_groovy = repo_root / "settings.gradle"
    settings_kts = repo_root / "settings.gradle.kts"
    if settings_groovy.exists():
        settings = settings_groovy
    elif settings_kts.exists():
        settings = settings_kts
    else:
        raise FileNotFoundError(
            "Neither settings.gradle nor settings.gradle.kts found at "
            f"{repo_root}. Is this a Gradle project root?"
        )

    seen: set[str] = set()
    modules: list[str] = []
    for raw in settings.read_text().splitlines():
        match = _INCLUDE_RE.match(raw)
        if not match:
            continue
        path = ":" + match.group(1)
        if path in seen:
            continue
        seen.add(path)
        modules.append(path)
    return modules


def module_root(repo_root: Path, module_path: str) -> Path:
    """Map ``":core:logger"`` to ``<repo>/core/logger``."""
    relative = module_path.lstrip(":").replace(":", "/")
    return repo_root / relative


def layer_of(module_path: str) -> str:
    """First segment after the leading colon.

    ``":core:logger"`` -> ``"core"``. ``":app"`` -> ``"app"``.
    """
    return module_path.lstrip(":").split(":", 1)[0]
