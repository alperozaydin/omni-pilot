"""The app stays free of the cloud backend: it has to run in a-Shell with pure-Python packages."""
import ast
import re
from pathlib import Path

import omni_pilot_cloud
from omni_pilot import macrofactor

ROOT = Path(__file__).parent.parent
APP_CODE = ("src/omni_pilot", "scripts", ".agents/skills")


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


def test_the_iphone_copy_leaves_the_cloud_code_out():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "--exclude='src/omni_pilot_cloud/'" in makefile
    assert "--exclude='tests_cloud/'" in makefile


def test_requirements_have_no_cloud_packages():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    names = set(re.findall(r"^([a-z0-9._-]+)==", requirements, flags=re.MULTILINE))
    assert "openpyxl" in names
    assert names.isdisjoint({"boto3", "botocore", "moto", "aws-cdk-lib", "mcp", "mangum", "tzdata"})
