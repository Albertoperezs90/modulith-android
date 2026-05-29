"""Interactive ``modulith-android init`` wizard.

Five questions in sequence. Each question auto-detects a default from the
repo and asks the user to confirm with Enter or edit. The wizard writes a
valid ``modulith.toml`` at the repo root. Ctrl-C aborts cleanly without
writing anything.

No external dependencies — only ``input()`` from the stdlib.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

from .common.paths import discover_modules, layer_of

# ---------------------------------------------------------------------------
# Root package detection (Question 1)
# ---------------------------------------------------------------------------

_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)")
_SKIP_DIRS = {"build", ".gradle", ".idea", "generated", "node_modules", ".git", ".venv"}
_VALID_PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


def _detect_root_package(repo_root: Path, sample_limit: int = 200) -> str | None:
    """Walk the repo, collect up to ``sample_limit`` package names from
    Kotlin/Java sources, and return the longest common dot-prefix.

    Returns ``None`` if no packages were found or all packages are
    single-segment (no dot).
    """
    packages: set[str] = set()
    seen = 0
    for path in repo_root.rglob("*"):
        if seen >= sample_limit:
            break
        if not path.is_file():
            continue
        if path.suffix not in (".kt", ".java"):
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        seen += 1
        for line in text.splitlines():
            m = _PACKAGE_RE.match(line)
            if m:
                packages.add(m.group(1))
                break
    return _longest_common_dot_prefix(packages)


def _longest_common_dot_prefix(packages: set[str]) -> str | None:
    if not packages:
        return None
    split_packages = [pkg.split(".") for pkg in packages]
    prefix: list[str] = []
    for segments in zip(*split_packages):
        if len(set(segments)) == 1:
            prefix.append(segments[0])
        else:
            break
    if len(prefix) < 2:
        return None
    return ".".join(prefix)


def _ask_root_package(repo_root: Path) -> str:
    detected = _detect_root_package(repo_root)
    while True:
        if detected:
            prompt = (
                f"Detected root package: `{detected}`. "
                "Press Enter to confirm or type a new value: "
            )
            answer = input(prompt).strip()
            value = answer or detected
        else:
            value = input(
                "Could not auto-detect root package. Please enter it manually "
                "(e.g. com.example): "
            ).strip()
        if _VALID_PACKAGE_RE.match(value):
            return value
        print(
            "Invalid package name. Must be in the form com.example or "
            "com.example.project."
        )


# ---------------------------------------------------------------------------
# Layer names (Question 2)
# ---------------------------------------------------------------------------

_VALID_LAYER_RE = re.compile(r"^[a-z0-9_-]+$")


def _ask_layer_names(repo_root: Path) -> tuple[list[str], list[str]]:
    """Return ``(layer_names, all_modules)``. ``all_modules`` is reused later
    by the visibility-target question."""
    modules: list[str] = []
    layers: list[str] = []
    try:
        modules = discover_modules(repo_root)
        layers = sorted({layer_of(m) for m in modules})
    except FileNotFoundError:
        print(
            "warning: neither settings.gradle nor settings.gradle.kts found. "
            "Falling back to manual entry."
        )

    if not layers:
        while True:
            raw = input(
                "Enter layer names separated by commas (e.g. core,data,feature,app): "
            ).strip()
            parsed = _parse_layer_csv(raw)
            if parsed:
                return parsed, modules
            print("At least one valid layer name is required.")

    prompt = (
        f"Detected layers: {', '.join(layers)}. "
        "Press Enter to use all, or enter a comma-separated subset: "
    )
    while True:
        raw = input(prompt).strip()
        if not raw:
            return list(layers), modules
        parsed = _parse_layer_csv(raw)
        if parsed:
            return parsed, modules
        print("At least one valid layer name is required.")


def _parse_layer_csv(raw: str) -> list[str]:
    seen: list[str] = []
    seen_set: set[str] = set()
    for entry in raw.split(","):
        name = entry.strip()
        if not name:
            continue
        if not _VALID_LAYER_RE.match(name):
            return []
        if name in seen_set:
            continue
        seen.append(name)
        seen_set.add(name)
    return seen


# ---------------------------------------------------------------------------
# DAGP report path (Question 3)
# ---------------------------------------------------------------------------


def _ask_dagp_report(repo_root: Path) -> None:
    report = (
        repo_root / "build" / "reports" / "dependency-analysis" / "build-health-report.json"
    )
    if report.exists():
        input(
            "DAGP report found at "
            "`build/reports/dependency-analysis/build-health-report.json`. "
            "It will be read automatically. Press Enter to continue."
        )
    else:
        input(
            "DAGP report not found. Run `./gradlew buildHealth` before "
            "`modulith-android` to populate unused-dependency data. Press "
            "Enter to continue (the Unused deps tab will be empty until the "
            "report exists)."
        )


# ---------------------------------------------------------------------------
# Visibility target modules (Question 4)
# ---------------------------------------------------------------------------


def _heuristic_visibility_layer(layer_names: list[str], all_modules: list[str]) -> str:
    """Pick the layer with the most modules (proxy for "lowest layer"). On a
    tie, sort alphabetically and take the first."""
    if not all_modules:
        return layer_names[0]
    counts = Counter(layer_of(m) for m in all_modules if layer_of(m) in layer_names)
    if not counts:
        return sorted(layer_names)[0]
    best_count = max(counts.values())
    candidates = sorted(name for name, c in counts.items() if c == best_count)
    return candidates[0]


def _ask_visibility_targets(
    layer_names: list[str], all_modules: list[str]
) -> list[str]:
    if not all_modules:
        while True:
            raw = input(
                "No modules discovered. Enter Gradle module paths for the "
                "visibility audit as a comma-separated list "
                "(e.g. :core:logger,:core:network), or leave blank to skip: "
            ).strip()
            if not raw:
                return []
            entries = [e.strip() for e in raw.split(",") if e.strip()]
            if entries and all(e.startswith(":") for e in entries):
                return entries
            print(
                "Module paths must start with `:` (e.g. `:core:logger`). "
                "Please try again."
            )

    target_layer = _heuristic_visibility_layer(layer_names, all_modules)
    candidates = [m for m in all_modules if layer_of(m) == target_layer]
    if not candidates:
        candidates = list(all_modules)

    print(f"\nModules in the `{target_layer}` layer:")
    for idx, module in enumerate(candidates, start=1):
        print(f"  {idx}. {module}")

    while True:
        raw = input(
            f"Select modules for the visibility audit (comma-separated "
            f"numbers, or Enter to select all in the `{target_layer}` layer): "
        ).strip()
        if not raw:
            return list(candidates)
        try:
            indices = [int(x.strip()) for x in raw.split(",") if x.strip()]
        except ValueError:
            print("Please enter numbers separated by commas.")
            continue
        if any(i < 1 or i > len(candidates) for i in indices):
            print(f"Numbers must be between 1 and {len(candidates)}.")
            continue
        chosen = [candidates[i - 1] for i in indices]
        if chosen:
            return chosen
        print("Pick at least one module.")


# ---------------------------------------------------------------------------
# Forbidden layer pairs (Question 5)
# ---------------------------------------------------------------------------

_CUSTOM_RULE_RE = re.compile(r"^\s*(\w+)\s*->\s*(\w+)\s*$")

_PRESETS: dict[str, list[tuple[str, str]]] = {
    "1": [("core", "data"), ("core", "feature"), ("data", "feature")],
    "2": [("feature", "data"), ("data", "feature")],
}


def _ask_violations(layer_names: list[str]) -> list[tuple[str, str]]:
    print(
        "\nChoose a layer rule preset:\n"
        "  1. Clean Architecture "
        "(core -> data, core -> feature, data -> feature are forbidden)\n"
        "  2. MVI/MVVM (feature -> data, data -> feature are forbidden)\n"
        "  3. Custom — I will enter my own rules"
    )
    while True:
        choice = input("Enter 1, 2, or 3 [default: 1]: ").strip() or "1"
        if choice in _PRESETS:
            return list(_PRESETS[choice])
        if choice == "3":
            return _collect_custom_rules(layer_names)
        print("Please enter 1, 2, or 3.")


def _collect_custom_rules(layer_names: list[str]) -> list[tuple[str, str]]:
    known = set(layer_names)
    print(
        "Enter forbidden pairs, one per line, in the form `from -> to`. "
        "Empty line to finish. Example: `core -> data`."
    )
    rules: list[tuple[str, str]] = []
    while True:
        line = input("> ").strip()
        if not line:
            if rules:
                return rules
            print("At least one forbidden pair is required.")
            continue
        m = _CUSTOM_RULE_RE.match(line)
        if not m:
            print("Bad syntax. Use `from -> to` (e.g. `core -> data`).")
            continue
        frm, to = m.group(1), m.group(2)
        if frm not in known or to not in known:
            print(
                f"Unknown layer in `{line}`. Known layers: "
                f"{', '.join(sorted(known))}."
            )
            continue
        rules.append((frm, to))


# ---------------------------------------------------------------------------
# Rendering and entry point
# ---------------------------------------------------------------------------


def _render_toml(
    root_package: str,
    layer_names: list[str],
    visibility_targets: list[str],
    violations: list[tuple[str, str]],
) -> str:
    lines: list[str] = [
        "# modulith.toml",
        "# Generated by `modulith-android init`. Edit as needed.",
        "# See: https://github.com/Albertoperezs90/modulith-android",
        "",
        "[scan]",
        f'root_package = "{root_package}"',
        "",
        "[layers]",
        "names = [" + ", ".join(f'"{n}"' for n in layer_names) + "]",
        "",
    ]
    if visibility_targets:
        lines.append("[visibility]")
        lines.append("target_modules = [")
        for module in visibility_targets:
            lines.append(f'    "{module}",')
        lines.append("]")
        lines.append("")
    for frm, to in violations:
        lines.append("[[violations]]")
        lines.append(f'from = "{frm}"')
        lines.append(f'to = "{to}"')
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_wizard(repo_root: Path, output_path: Path) -> int:
    """Run the five-question wizard and write ``modulith.toml``.

    Returns 0 on success, 1 on unrecoverable I/O error. Ctrl-C aborts
    cleanly without writing the file.
    """
    try:
        root_package = _ask_root_package(repo_root)
        layer_names, all_modules = _ask_layer_names(repo_root)
        _ask_dagp_report(repo_root)
        visibility_targets = _ask_visibility_targets(layer_names, all_modules)
        violations = _ask_violations(layer_names)
    except (KeyboardInterrupt, EOFError):
        print("\nAborted; modulith.toml not written.", file=sys.stderr)
        return 0

    rendered = _render_toml(root_package, layer_names, visibility_targets, violations)
    print("\nGenerated modulith.toml:\n")
    print(rendered)
    confirm = input(f"Write modulith.toml to `{output_path}`? [Y/n]: ").strip().lower()
    if confirm not in ("", "y", "yes"):
        print("Not written.")
        return 0
    try:
        output_path.write_text(rendered)
    except OSError as exc:
        print(f"error: could not write {output_path}: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {output_path}")
    return 0
