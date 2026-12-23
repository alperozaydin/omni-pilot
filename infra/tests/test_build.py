"""The packages of the two functions. The first run downloads the locked packages."""
import ast
import subprocess
from pathlib import Path

import pytest

BUILD = Path(__file__).parents[1] / "build.sh"
SOURCE = Path(__file__).parents[2] / "src"
ENTRIES = {"ingest": "omni_pilot_cloud.handler", "server": "omni_pilot_cloud.server.handler"}
NAMES = list(ENTRIES)


@pytest.fixture(scope="module")
def builds(tmp_path_factory):
    folders = [tmp_path_factory.mktemp("build") for _ in range(2)]
    for folder in folders:
        subprocess.run([str(BUILD), str(folder)], check=True)
    return folders


def _files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.mark.parametrize("name", NAMES)
def test_two_builds_are_identical(builds, name):
    first, second = (_files(folder / name) for folder in builds)
    assert sorted(first) == sorted(second)
    assert [file for file in first if first[file] != second[file]] == []


def test_the_build_makes_nothing_but_the_packages(builds):
    assert sorted(path.name for path in builds[0].iterdir()) == sorted(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_every_module_is_compiled_and_never_checked_against_its_source(builds, name):
    files = _files(builds[0] / name)
    sources = [Path(file) for file in files if file.endswith(".py")]
    assert sources
    for source in sources:
        compiled = files[str(source.parent / "__pycache__" / f"{source.stem}.cpython-314.pyc")]
        assert compiled[4:8] == b"\x01\x00\x00\x00", source


@pytest.mark.parametrize("name", NAMES)
def test_compiled_packages_are_for_lambda(builds, name):
    libraries = list((builds[0] / name).rglob("*.so"))
    assert libraries
    # Some packages don't have the platform in the file name: bytes 18 and 19 of an ELF file hold the machine.
    assert [path.name for path in libraries if path.read_bytes()[18:20] != b"\xb7\x00"] == []  # ARM 64


@pytest.mark.parametrize(
    ("name", "wanted"), [("ingest", {"openpyxl", "yaml"}), ("server", {"mcp", "mangum", "tzdata"})]
)
def test_holds_the_function_and_only_what_lambda_lacks(builds, name, wanted):
    folder = builds[0] / name
    names = {path.name for path in folder.iterdir()}
    assert wanted <= names
    assert not {"boto3", "moto", "bin", "omni_pilot"} & names
    assert (folder / _source(ENTRIES[name]).relative_to(SOURCE)).is_file()


def _source(module: str) -> Path | None:
    """The file of one of our modules (a package's `__init__.py`), None for any other name."""
    path = SOURCE / module.replace(".", "/")
    found = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    return found if module.split(".")[0] == "omni_pilot_cloud" and found.is_file() else None


def _imported_by(module: str) -> set[str]:
    """The modules of ours that this module imports, anywhere in its code."""
    found = set()
    for node in ast.walk(ast.parse(_source(module).read_text())):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        else:
            continue
        found |= {name for name in names if _source(name)}
    return found


def _needed(entry: str) -> set[Path]:
    """The files the entry module needs: everything it imports, in turn, and the packages around each."""
    pending, seen = [entry], set()
    while pending:
        module = pending.pop()
        if module not in seen:
            seen.add(module)
            parts = module.split(".")
            pending += [".".join(parts[:count]) for count in range(1, len(parts))]
            pending += _imported_by(module)
    return {_source(module) for module in seen}


@pytest.mark.parametrize(("name", "entry"), ENTRIES.items())
def test_holds_exactly_the_modules_the_function_imports(builds, name, entry):
    """The module lists in build.sh are kept by hand, so a change to a tool can't change the other package."""
    package = builds[0] / name / "omni_pilot_cloud"
    held = {path.relative_to(package.parent) for path in package.rglob("*.py")}
    needed = {path.relative_to(SOURCE) for path in _needed(entry)}
    assert held == needed
