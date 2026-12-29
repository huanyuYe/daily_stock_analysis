# -*- coding: utf-8 -*-
"""Distribution contracts for the globally bundled Futu SDK."""

from __future__ import annotations

import re
import shlex
from fnmatch import fnmatchcase
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (REPO_ROOT / relative_path).read_text(encoding="utf-8")


def _workflow(relative_path: str) -> dict:
    return yaml.load(_read(relative_path), Loader=yaml.BaseLoader)


def _job_run_text(job: dict) -> str:
    return "\n".join(
        str(step.get("run", ""))
        for step in job.get("steps", [])
        if isinstance(step, dict)
    )


def test_futu_sdk_is_pinned_and_verified_across_linux_distributions() -> None:
    requirements = _read("requirements.txt")
    dockerfile = _read("docker/Dockerfile")
    ci = _workflow(".github/workflows/ci.yml")
    daily = _workflow(".github/workflows/00-daily-analysis.yml")
    docker_publish = _workflow(".github/workflows/docker-publish.yml")
    manual_publish = _workflow(".github/workflows/ghcr-dockerhub.yml")

    assert requirements.count("futu-api==10.8.6808") == 1
    assert (
        'python -c "import src.services.screening.pipeline; import futu"'
        in dockerfile
    )
    assert "import futu" in _job_run_text(ci["jobs"]["backend-tests"])
    assert "import futu" in _job_run_text(ci["jobs"]["docker-build"])
    assert "import futu" in _job_run_text(daily["jobs"]["analyze"])
    assert "import futu" in _job_run_text(docker_publish["jobs"]["build-and-push"])
    assert "import futu" in _job_run_text(manual_publish["jobs"]["build-and-push"])


def test_desktop_jobs_cover_shared_and_platform_specific_build_inputs() -> None:
    """Check actual desktop path groups independently of the Docker filter."""
    ci = _workflow(".github/workflows/ci.yml")
    changes_job = ci["jobs"]["changes"]
    filter_step = next(
        step for step in changes_job["steps"] if step.get("id") == "filter"
    )
    filters = yaml.safe_load(filter_step["with"]["filters"])
    platforms = {"windows", "macos"}
    assert changes_job["outputs"]["futu_packaging"] == "${{ steps.filter.outputs.futu_packaging }}"
    for platform in platforms:
        key = f"{platform}_packaging"
        assert changes_job["outputs"][key] == "${{ steps.filter.outputs." + key + " }}"
        job = ci["jobs"][f"desktop-futu-package-{platform}"]
        assert job["needs"] == ["changes", "ai-governance"]
        assert job["if"] == (
            "needs.changes.outputs.futu_packaging == 'true' || "
            f"needs.changes.outputs.{key} == 'true'"
        )
        assert "build-backend" in _job_run_text(job)

    def targets(*paths: str) -> set[str]:
        return {
            platform for platform in platforms
            for rule in filters["futu_packaging"] + filters[f"{platform}_packaging"]
            if any(fnmatchcase(path, rule) for path in paths)
        }

    for path in (
        "requirements.txt", "main.py", "src/brokers/futu/__init__.py",
        "scripts/check_akshare_calendar.py", "scripts/check_static_assets.py",
        "scripts/pyinstaller_runtime_compat.py", "apps/dsa-desktop/package.json",
        ".github/workflows/ci.yml", ".github/workflows/desktop-release.yml",
    ):
        assert targets(path) == platforms, path
    for name in ("build-backend.ps1", "build-all.ps1"):
        assert targets(f"scripts/{name}") == {"windows"}, name
    for name in (
        "build-backend-macos.sh", "build-desktop-macos.sh",
        "build-all-macos.sh", "macos-signature-audit.sh",
    ):
        assert targets(f"scripts/{name}") == {"macos"}, name
    assert targets("scripts/build-backend.ps1", "scripts/build-desktop-macos.sh") == platforms
    assert targets("docs/desktop-package.md") == set()


def test_futu_sdk_is_collected_and_probed_in_desktop_backends() -> None:
    macos_script = _read("scripts/build-backend-macos.sh")
    windows_script = _read("scripts/build-backend.ps1")

    assert '"${PYTHON_BIN}" -c "import futu"' in macos_script
    assert 'cmd+=("--collect-all" "futu")' in macos_script

    assert 'Test-PythonCode -Python $pythonBin -Code "import futu"' in windows_script
    assert "'--collect-all', 'futu'" in windows_script

    # Check the probe loops themselves, allowing both platforms to add imports.
    macos_loop = re.search(
        r"for module in ([^;]+); do\s+if DSA_PACKAGED_IMPORT_PROBE=", macos_script
    )
    windows_loop = re.search(
        r"foreach \(\$module in @\(([^)]+)\)\) \{\s+\$env:DSA_PACKAGED_IMPORT_PROBE =", windows_script
    )
    assert macos_loop and windows_loop
    macos_modules = set(shlex.split(macos_loop[1]))
    windows_modules = {name.strip().strip("'\"") for name in windows_loop[1].split(",")}
    assert {"src.services.screening.pipeline", "futu", "orjson", "akshare.data"} <= macos_modules
    assert windows_modules == macos_modules
