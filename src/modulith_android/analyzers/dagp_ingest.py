"""Read the build-health report and surface unused project dependencies.

The Dependency Analysis Gradle Plugin (autonomousapps) writes a single
aggregated JSON at ``<repo>/build/reports/dependency-analysis/build-health-report.json``
when ``./gradlew buildHealth`` runs. We only consume one slice of it here:
the per-project list of declared-but-unused ``project(...)`` dependencies.

External library findings (Maven coordinates) are intentionally ignored —
this tool's scope is project-to-project edges only.

Report JSON shape (the parts we read)::

    {
      "projectAdvice": [
        {
          "projectPath": ":core:logger",
          "dependencyAdvice": [
            {
              "coordinates": {
                "type": "project",
                "identifier": ":core:utils",
                ...
              },
              "fromConfiguration": "implementation",
              "toConfiguration": null
            }
          ],
          ...
        }
      ]
    }

An entry is "unused" when ``fromConfiguration`` is non-null and
``toConfiguration`` is null — i.e. the plugin recommends removing the
declaration on ``fromConfiguration`` with no replacement.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ..core.model import UnusedDep

REPORT_RELATIVE_PATH = Path("build/reports/dependency-analysis/build-health-report.json")


def load(repo_root: Path) -> dict[str, list[UnusedDep]]:
    """Return ``{ ":module:path": [UnusedDep, ...] }``.

    Only project-to-project unused dependencies are returned. External libs
    are filtered out. The result is keyed by Gradle module path; modules
    with no findings are omitted.

    The report is **optional**: if the file is missing we print a warning to
    stderr and return an empty dict, so the HTML report still renders with
    an empty Unused-deps tab. Run ``./gradlew buildHealth`` to populate it.
    """
    report_path = repo_root / REPORT_RELATIVE_PATH
    if not report_path.exists():
        print(
            f"warning: build-health report not found at {report_path}. "
            "Run `./gradlew buildHealth` to populate the Unused-deps tab.",
            file=sys.stderr,
        )
        return {}

    try:
        data = json.loads(report_path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"build-health report at {report_path} is not valid JSON: {exc}"
        ) from exc

    result: dict[str, list[UnusedDep]] = {}
    for project_advice in data.get("projectAdvice", []):
        project_path = project_advice.get("projectPath")
        if not project_path:
            continue
        findings: list[UnusedDep] = []
        for advice in project_advice.get("dependencyAdvice", []):
            if not _is_unused(advice):
                continue
            target = _project_identifier(advice.get("coordinates"))
            if target is None:
                continue  # external lib — out of scope
            findings.append(
                UnusedDep(
                    target_module=target,
                    configuration=advice.get("fromConfiguration") or "",
                    reason=_reason_text(advice),
                )
            )
        if findings:
            result[project_path] = findings
    return result


def _is_unused(advice: dict) -> bool:
    """The plugin marks an unused dep with ``fromConfiguration`` set and
    ``toConfiguration == null``. A "changed" dep would have both set."""
    return (
        advice.get("fromConfiguration") is not None
        and advice.get("toConfiguration") is None
    )


def _project_identifier(coordinates: dict | None) -> str | None:
    """Return the ``:module:path`` identifier for a project coordinate, or
    None for anything that isn't a project dependency.

    Project coordinates are marked with ``type == "project"`` in newer plugin
    versions, and the identifier itself always starts with ``:`` — we treat
    both as positive signals to stay forward-compatible with minor schema
    drift across plugin releases.
    """
    if not isinstance(coordinates, dict):
        return None
    identifier = coordinates.get("identifier")
    if not isinstance(identifier, str):
        return None
    coord_type = coordinates.get("type")
    if coord_type == "project":
        return identifier
    if identifier.startswith(":") and coord_type in (None, "project"):
        return identifier
    return None


def _reason_text(advice: dict) -> str:
    """The plugin doesn't ship a free-form reason field on every advice node;
    when missing, synthesize one from the configuration so the HTML row is
    never blank."""
    explicit = advice.get("reason")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    from_cfg = advice.get("fromConfiguration") or "?"
    return f"Declared on `{from_cfg}` but no compile-time reference found."
