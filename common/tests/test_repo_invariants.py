"""Executable repository invariants replacing prose rules in AGENTS.md."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from deal_common.http import SHOPIFY_USER_AGENT

REPO_ROOT = Path(__file__).resolve().parents[2]
DEAL_COMMON_ROOT = REPO_ROOT / "common" / "deal_common"
FORBIDDEN_CATALOG_MODULES = {
    "catalogs",
    "snow_deal",
    "cycling_deal",
    "tools_deal",
    "camp_deal",
    "water_deal",
}


def test_deal_common_never_imports_any_catalog() -> None:
    for py_file in sorted(DEAL_COMMON_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    assert root_mod not in FORBIDDEN_CATALOG_MODULES, (
                        f"{py_file.relative_to(REPO_ROOT)} imports catalog module {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".")[0]
                assert root_mod not in FORBIDDEN_CATALOG_MODULES, (
                    f"{py_file.relative_to(REPO_ROOT)} imports catalog module {node.module}"
                )


def test_dockerfile_places_release_atom_cache_buster_before_render_prepare() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    atom_idx = dockerfile.find("ADD https://github.com/lifan-builds/clearcut-data/releases.atom")
    prep_idx = dockerfile.find("scripts/render_prepare.py")
    assert atom_idx != -1, "Dockerfile missing clearcut-data releases.atom cache-buster"
    assert prep_idx != -1, "Dockerfile missing scripts/render_prepare.py step"
    assert atom_idx < prep_idx, "releases.atom ADD must appear immediately before render_prepare.py"
    between = dockerfile[atom_idx:prep_idx]
    assert between.count("\nADD ") == 0 and between.count("\nCOPY ") == 0


def test_clearcut_data_upload_workflows_edit_release_notes_and_stagger_crons() -> None:
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    crons: dict[str, list[str]] = {}
    for wf in sorted(workflows_dir.glob("*.yml")):
        text = wf.read_text(encoding="utf-8")
        if "gh release upload" in text and "lifan-builds/clearcut-data" in text:
            assert "gh release edit latest-data" in text and "--notes" in text, (
                f"{wf.name} uploads to clearcut-data without updating release notes for Render cache busting"
            )
        if "refresh --database" in text and "| tee" in text:
            assert "set -o pipefail" in text, f"{wf.name} pipes refresh output without set -o pipefail"
        found = re.findall(r"cron:\s*['\"]([^'\"]+)['\"]", text)
        if found:
            crons[wf.name] = found

    all_crons = [c for vals in crons.values() for c in vals]
    assert len(all_crons) == len(set(all_crons)), f"Overlapping workflow crons: {crons}"


def test_shopify_user_agent_never_spoofs_chrome() -> None:
    lowered = SHOPIFY_USER_AGENT.lower()
    assert "chrome/" not in lowered
    assert "mozilla/5.0" not in lowered


def test_shopify_http_refresh_jobs_use_windows_bash_and_utf8() -> None:
    workflows = REPO_ROOT / ".github" / "workflows"
    for filename, jobs in (
        ("scrape.yml", ("scrape-shopify", "retry-shopify")),
        ("catalog-refresh.yml", ("refresh",)),
    ):
        workflow = (workflows / filename).read_text(encoding="utf-8")
        for job in jobs:
            body = workflow.split(f"\n  {job}:\n", 1)[1].split("    steps:\n", 1)[0]
            assert "    runs-on: windows-latest\n" in body
            assert "    defaults:\n      run:\n        shell: bash\n" in body
            assert '      PYTHONUTF8: "1"\n' in body

    restore = (REPO_ROOT / "scripts" / "restore_catalog.py").read_text(encoding="utf-8")
    assert "with closing(sqlite3.connect(" in restore
