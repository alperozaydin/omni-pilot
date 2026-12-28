"""The app stays free of the cloud backend: the food skills run with the app's few packages, without the packages and
the AWS login of the cloud part.
"""
import ast
import re
import tomllib
from pathlib import Path

import omni_pilot_cloud
from omni_pilot import macrofactor

ROOT = Path(__file__).parent.parent
APP_CODE = ("src/omni_pilot", ".agents/skills")


def _imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
    return names


def test_the_app_never_imports_the_cloud_package():
    files = [path for folder in APP_CODE for path in (ROOT / folder).rglob("*.py")]
    assert len(files) >= 10
    offenders = [
        str(path.relative_to(ROOT))
        for path in files
        if any(name.split(".")[0] == "omni_pilot_cloud" for name in _imported_modules(path))
    ]
    assert offenders == []


def test_both_mean_the_same_folder_of_exports():
    assert omni_pilot_cloud.EXPORTS_PREFIX == macrofactor.EXPORTS_PREFIX


def test_the_app_needs_no_package_of_the_cloud():
    """The daily food review runs after a plain `uv sync`."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = {re.match(r"[a-z0-9_-]+", line)[0] for line in project["dependencies"]}
    assert names == {"openpyxl", "pyyaml", "requests", "tenacity", "tinydb"}
