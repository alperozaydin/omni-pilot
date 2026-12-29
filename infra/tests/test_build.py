"""The packages of the two functions. The first run downloads the locked packages."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

BUILD = Path(__file__).parents[1] / "build.sh"
SOURCE = Path(__file__).parents[2] / "src"
ENTRIES = {"ingest": "omni_pilot_cloud.handler", "server": "omni_pilot_cloud.server.handler"}
NAMES = list(ENTRIES)
OURS = ("omni_pilot", "omni_pilot_cloud")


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


def test_each_function_has_only_the_code_of_the_app_it_uses(builds):
    held = {name: sorted(path.name for path in (builds[0] / name / "omni_pilot").glob("*.py")) for name in NAMES}
    ingest = ["__init__.py", "analysis_inputs.py", "analyzer.py", "config.py", "custom_foods.py", "enricher.py",
              "food_db_merge.py", "food_entries.py", "macrofactor.py", "matcher.py", "parser.py", "translator.py"]
    server = ["__init__.py", "analysis_inputs.py", "analyzer.py", "matcher.py"]
    assert held == {"ingest": ingest, "server": server}


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("ingest", {"openpyxl", "yaml", "requests", "tenacity", "tinydb"}),
        ("server", {"mcp", "mangum", "tzdata", "jwt", "cryptography"}),
    ],
)
def test_holds_the_function_and_only_what_lambda_lacks(builds, name, wanted):
    folder = builds[0] / name
    names = {path.name for path in folder.iterdir()}
    assert wanted <= names
    assert not {"boto3", "moto", "bin"} & names
    assert (folder / _source(ENTRIES[name]).relative_to(SOURCE)).is_file()


def _source(module: str) -> Path | None:
    """The file of one of our modules (a package's `__init__.py`), None for any other name."""
    path = SOURCE / module.replace(".", "/")
    found = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    return found if module.split(".")[0] in OURS and found.is_file() else None


def _imported_by(module: str) -> set[str]:
    """Every name this module imports, anywhere in its code: modules, and what it takes from them."""
    found = set()
    for node in ast.walk(ast.parse(_source(module).read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{module}: write the import in line {node.lineno} with its full name"
            found |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    return found


def _needed(entry: str) -> set[str]:
    """The modules of ours the entry module needs: everything it imports, in turn, and the packages around each."""
    pending, seen = [entry], set()
    while pending:
        module = pending.pop()
        if module not in seen:
            seen.add(module)
            parts = module.split(".")
            pending += [".".join(parts[:count]) for count in range(1, len(parts))]
            pending += [name for name in _imported_by(module) if _source(name)]
    return seen


@pytest.mark.parametrize(("name", "entry"), ENTRIES.items())
def test_holds_exactly_the_modules_the_function_imports(builds, name, entry):
    """The module lists in build.sh are kept by hand, so a change to a tool can't change the other package."""
    package = builds[0] / name
    held = {path.relative_to(package) for ours in OURS for path in (package / ours).rglob("*.py")}
    needed = {_source(module).relative_to(SOURCE) for module in _needed(entry)}
    assert held == needed


@pytest.mark.parametrize(("name", "entry"), ENTRIES.items())
def test_holds_every_package_the_function_imports(builds, name, entry):
    """No other test can notice one that is missing: the environment of the cloud tests has those of both functions."""
    held = {path.name.partition(".")[0] for path in (builds[0] / name).iterdir()}  # six.py is `six`
    there = held | {"boto3", "botocore"} | sys.stdlib_module_names  # Lambda brings the last two
    missing = {(module, imported) for module in _needed(entry) for imported in _imported_by(module)
               if imported.partition(".")[0] not in there}
    assert missing == set()
