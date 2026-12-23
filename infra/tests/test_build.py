"""The ingest function's package. The first run downloads the locked packages."""
import subprocess
from pathlib import Path

import pytest

BUILD = Path(__file__).parents[1] / "build.sh"


@pytest.fixture(scope="module")
def builds(tmp_path_factory):
    folders = [tmp_path_factory.mktemp("build") / "ingest" for _ in range(2)]
    for folder in folders:
        subprocess.run([str(BUILD), str(folder)], check=True)
    return folders


def _files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_two_builds_are_identical(builds):
    first, second = map(_files, builds)
    assert sorted(first) == sorted(second)
    assert [name for name in first if first[name] != second[name]] == []


def test_every_module_is_compiled_and_never_checked_against_its_source(builds):
    files = _files(builds[0])
    sources = [Path(name) for name in files if name.endswith(".py")]
    assert sources
    for source in sources:
        compiled = files[str(source.parent / "__pycache__" / f"{source.stem}.cpython-314.pyc")]
        assert compiled[4:8] == b"\x01\x00\x00\x00", source


def test_compiled_packages_are_for_lambda(builds):
    libraries = [path.name for path in builds[0].rglob("*.so")]
    assert libraries
    assert [name for name in libraries if "aarch64-linux-gnu" not in name] == []


def test_holds_the_function_and_only_what_lambda_lacks(builds):
    names = {path.name for path in builds[0].iterdir()}
    assert (builds[0] / "omni_pilot_cloud" / "handler.py").is_file()
    assert {"openpyxl", "yaml"} <= names
    assert not {"boto3", "moto", "bin", "omni_pilot"} & names
