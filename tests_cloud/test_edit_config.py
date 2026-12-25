"""`make edit-config`: what is saved, what is printed, and that no copy of the file stays behind."""
from __future__ import annotations

import io
import os
import shutil
import signal
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, NoCredentialsError

from omni_pilot_cloud import RANGES_KEY, SUPPLEMENTS_KEY, commands
from omni_pilot_cloud.edit_config import EditorFailed, edit_config, open_editor
from omni_pilot_cloud.store import Store
from tests_cloud.helpers import VALID_CONFIG, versions

OLD = b"# my supplements\niron_mg: 5\n"
NEW = b"# my supplements, changed\niron_mg: 6  # since May\n"
INVALID = b"iron_mg: 5\nSECRET: 1\n"
REASON = "supplements.yaml can't be used: line 2: unknown nutrient."
UNCHANGED = "Nothing changed, so nothing was saved."
WINDOW = ("If your editor opens a window of its own, it has to wait until you close the file, for example: "
          'export EDITOR="code --wait"')
NOT_SAVED = "Nothing was saved."
SAVED = "supplements.yaml saved to S3."
CHANGED_MEANWHILE = ("supplements.yaml changed in S3 since you opened it. Nothing was saved. "
                     "Run the command again to edit the new version.")
SIGNALS = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)


class Editor:
    """Writes the next of these contents each time it is opened. None leaves the file as it is."""

    def __init__(self):
        self.contents: list[bytes | None] = []
        self.paths: list[Path] = []
        self.opened_with: list[bytes] = []
        self.modes: list[tuple[int, int]] = []  # of the folder and the file
        self.meanwhile = lambda: None  # what happens while it is open

    def __call__(self, path: Path) -> None:
        self.paths.append(path)
        self.opened_with.append(path.read_bytes())
        self.modes.append((path.parent.stat().st_mode & 0o777, path.stat().st_mode & 0o777))
        self.meanwhile()
        content = self.contents.pop(0)
        if content is not None:
            path.write_bytes(content)


class Asked:
    """Gives the next of these answers. An exception is raised."""

    def __init__(self):
        self.answers: list[str | type[BaseException]] = []
        self.questions: list[str] = []

    def __call__(self, question: str) -> str:
        self.questions.append(question)
        answer = self.answers.pop(0)
        if isinstance(answer, str):
            return answer
        raise answer


@pytest.fixture
def editor():
    """After every test, all of its contents were used, and no folder it saw is there any more."""
    fake = Editor()
    yield fake
    assert fake.contents == []
    assert [path for path in fake.paths if path.parent.exists()] == []


@pytest.fixture
def ask():
    fake = Asked()
    yield fake
    assert fake.answers == []


@pytest.fixture
def run(store, editor, ask, capsys):
    """run(…) → the exit code and the printed lines."""

    def command(name: str = "supplements", start_from: Path | None = None) -> tuple[int, list[str]]:
        code = edit_config(store, name, start_from, editor, ask)
        return code, capsys.readouterr().out.splitlines()

    return command


@pytest.fixture
def given(tmp_path) -> Path:
    """A file for FROM."""
    path = tmp_path / "local supplements.yaml"
    path.write_bytes(OLD)
    return path


@pytest.mark.parametrize("name", ["supplements", "supplements.yaml"])
def test_an_edited_file_is_saved_as_it_was_written(store, run, editor, name):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents = [NEW]
    assert run(name) == (0, [SAVED])
    assert store.get(SUPPLEMENTS_KEY).body == NEW
    assert editor.opened_with == [OLD]
    assert [path.name for path in editor.paths] == [SUPPLEMENTS_KEY]
    assert editor.modes == [(0o700, 0o600)]


@pytest.mark.parametrize("name", ["", "SECRET", ".yaml", "exercise_aliases", "../supplements", "supplements.yaml.yaml"])
def test_an_unknown_name(run, name):
    assert run(name) == (1, [
        "There is no config file with this name. Use NAME=supplements or NAME=reference_ranges."])


def test_the_first_upload_is_saved_as_it_is(store, run, editor, given):
    editor.contents = [None]
    assert run(start_from=given) == (0, [SAVED, WINDOW])
    assert store.get(SUPPLEMENTS_KEY).body == OLD
    assert given.read_bytes() == OLD


def test_the_first_upload_can_be_edited(store, run, editor, given):
    editor.contents = [NEW]
    assert run(start_from=given) == (0, [SAVED])
    assert store.get(SUPPLEMENTS_KEY).body == NEW
    assert given.read_bytes() == OLD


def test_the_file_of_the_first_upload_can_be_in_the_home_folder(store, run, editor, given, monkeypatch):
    monkeypatch.setenv("HOME", str(given.parent))
    editor.contents = [None]
    assert run(start_from=Path("~") / given.name)[0] == 0
    assert store.get(SUPPLEMENTS_KEY).body == OLD


def test_a_file_that_cannot_be_read(store, run, tmp_path):
    for path in (tmp_path / "SECRET.yaml", tmp_path):
        assert run(start_from=path) == (1, ["The file given with FROM can't be read."])
    assert store.list_keys("") == []


def test_a_file_in_s3_is_not_replaced_by_the_first_upload(store, run, given):
    store.put(SUPPLEMENTS_KEY, NEW)
    assert run(start_from=given) == (1, [
        "S3 has supplements.yaml already, so FROM isn't used. Run the command without FROM to edit it."])
    assert store.get(SUPPLEMENTS_KEY).body == NEW


def test_without_a_file_it_starts_from_the_example(store, run, editor):
    example = VALID_CONFIG[RANGES_KEY]
    editor.contents = [None]
    assert run("reference_ranges") == (0, [UNCHANGED, WINDOW])
    assert editor.opened_with == [example]
    assert store.list_keys("") == []

    edited = example.replace(b"body_weight_kg: 70", b"body_weight_kg: 81.5")
    editor.contents = [edited]
    assert run("reference_ranges") == (0, ["reference_ranges.yaml saved to S3."])
    assert store.get(RANGES_KEY).body == edited


def test_nothing_changed(store, run, editor):
    """Also what an editor looks like that opens a window and returns at once."""
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents = [None]
    assert run() == (0, [UNCHANGED, WINDOW])
    assert versions(store, SUPPLEMENTS_KEY) == 1


@pytest.mark.parametrize("answer", ["", "y", " YES "])
def test_an_invalid_file_can_be_corrected(store, run, editor, ask, answer):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents, ask.answers = [INVALID, NEW], [answer]
    assert run() == (0, [REASON, SAVED])
    assert editor.opened_with == [OLD, INVALID]
    assert ask.questions == ["Open the editor again? [Y/n] "]
    assert store.get(SUPPLEMENTS_KEY).body == NEW


@pytest.mark.parametrize("answer", ["n", "no", "what?", EOFError])
def test_an_invalid_file_is_not_saved(store, run, editor, ask, answer):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents, ask.answers = [INVALID], [answer]
    assert run() == (1, [REASON, NOT_SAVED])
    assert versions(store, SUPPLEMENTS_KEY) == 1


def test_an_invalid_file_in_s3_that_is_not_changed(store, run, editor, ask):
    store.put(SUPPLEMENTS_KEY, INVALID)
    editor.contents, ask.answers = [None], ["n"]
    assert run() == (1, [REASON, WINDOW, NOT_SAVED])


def test_the_untouched_example_of_the_supplements(store, run, editor, ask):
    editor.contents, ask.answers = [None], ["n"]
    assert run() == (1, [
        "supplements.yaml can't be used: the file is empty; write {} for no supplements.", WINDOW, NOT_SAVED])
    assert store.list_keys("") == []


@pytest.mark.parametrize("before", [OLD, None])
def test_a_file_that_changed_meanwhile_is_not_overwritten(store, run, editor, before):
    if before is not None:
        store.put(SUPPLEMENTS_KEY, before)
    editor.meanwhile = lambda: store.put(SUPPLEMENTS_KEY, b"zinc_mg: 1\n")
    editor.contents = [NEW]
    assert run() == (1, [CHANGED_MEANWHILE])
    assert store.get(SUPPLEMENTS_KEY).body == b"zinc_mg: 1\n"


EXPIRED = ClientError({"Error": {"Code": "ExpiredToken", "Message": "The provided token has expired."}}, "GetObject")
LOGIN_ERRORS = [
    (NoCredentialsError(), "Unable to locate credentials"),
    (EXPIRED, "An error occurred (ExpiredToken) when calling the GetObject operation: The provided token has expired."),
]


def _raise(error: Exception):
    def fail(*_, **__):
        raise error

    return fail


@pytest.mark.parametrize(("error", "text"), LOGIN_ERRORS)
def test_without_a_login_nothing_is_read(run, monkeypatch, store, error, text):
    monkeypatch.setattr(store, "get", _raise(error))
    assert run() == (1, [f"Could not read supplements.yaml from S3: {text}"])


@pytest.mark.parametrize(("error", "text"), LOGIN_ERRORS)
def test_without_a_login_nothing_is_saved(run, monkeypatch, store, editor, ask, error, text):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents, ask.answers = [NEW], ["", "n"]
    monkeypatch.setattr(store, "put", _raise(error))
    assert run() == (1, [f"Could not save supplements.yaml: {text}"] * 2)
    assert ask.questions == ["Try again? [Y/n] "] * 2


@pytest.mark.parametrize("before", [OLD, None])
def test_a_new_login_saves_the_edit(store, editor, ask, capsys, monkeypatch, given, before):
    """The first client keeps its expired login, so the second attempt needs a new one."""
    if before is not None:
        store.put(SUPPLEMENTS_KEY, before)
    expired = Store(store._client, "omni-pilot-data")
    monkeypatch.setattr(expired, "put", _raise(EXPIRED))
    logins = [NoCredentialsError(), store]

    def log_in_again() -> Store:
        login = logins.pop(0)
        if isinstance(login, Exception):
            raise login
        return login

    editor.contents, ask.answers = [NEW], ["y", ""]
    start_from = given if before is None else None
    assert edit_config(expired, "supplements", start_from, editor, ask, log_in_again) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Could not save supplements.yaml: {EXPIRED}",
        "Could not save supplements.yaml: Unable to locate credentials", SAVED]
    assert (store.get(SUPPLEMENTS_KEY).body, logins) == (NEW, [])


def test_a_write_whose_answer_got_lost_is_no_change_by_somebody_else(store, run, editor, ask, monkeypatch):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents, ask.answers = [NEW], [""]
    put = store.put

    def lose_the_answer(*arguments, **options):
        put(*arguments, **options)
        raise EXPIRED

    monkeypatch.setattr(store, "put", lose_the_answer)
    assert run() == (0, [f"Could not save supplements.yaml: {EXPIRED}", SAVED])
    assert versions(store, SUPPLEMENTS_KEY) == 2


def test_a_change_by_somebody_else_before_the_second_attempt(store, run, editor, ask, monkeypatch):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents, ask.answers = [NEW], [""]
    put = store.put

    def fail_once(*arguments, **options):
        monkeypatch.setattr(store, "put", put)
        put(SUPPLEMENTS_KEY, b"iron_mg: 7")
        raise EXPIRED

    monkeypatch.setattr(store, "put", fail_once)
    assert run() == (1, [f"Could not save supplements.yaml: {EXPIRED}", CHANGED_MEANWHILE])
    assert store.get(SUPPLEMENTS_KEY).body == b"iron_mg: 7"


@pytest.mark.parametrize(("answer", "more"), [(EOFError, []), (KeyboardInterrupt, [
    "Stopped while supplements.yaml was being saved. Run the command again to see which version S3 has."])])
def test_no_second_attempt(store, run, editor, ask, monkeypatch, answer, more):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents, ask.answers = [NEW], [answer]
    monkeypatch.setattr(store, "put", _raise(EXPIRED))
    assert run() == (1, [f"Could not save supplements.yaml: {EXPIRED}", *more])


def test_an_editor_that_fails(store, capsys):
    store.put(SUPPLEMENTS_KEY, OLD)
    seen = []

    def edit(path: Path) -> None:
        seen.append(path)
        raise EditorFailed("made-up-editor")

    assert edit_config(store, "supplements", edit=edit) == 1
    assert capsys.readouterr().out == "The editor made-up-editor failed. Nothing was saved.\n"
    assert not seen[0].parent.exists()


def test_a_file_that_is_gone_after_the_editor(store, run, editor):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents = [None]
    editor.meanwhile = lambda: editor.paths[0].unlink()
    assert run() == (1, ["supplements.yaml can't be read any more after the editor. Nothing was saved."])


@pytest.mark.parametrize("in_editor", [True, False])
@pytest.mark.parametrize("number", SIGNALS)
def test_a_stopped_command_leaves_nothing_behind(store, run, editor, monkeypatch, number, in_editor):
    """Also when a signal comes, for the first or the second time, while the folder is being removed."""
    store.put(SUPPLEMENTS_KEY, OLD)
    before = [signal.getsignal(one) for one in SIGNALS]
    if in_editor:
        editor.meanwhile = lambda: os.kill(os.getpid(), number)
    else:
        editor.contents = [NEW]
    real = shutil.rmtree

    def rmtree(*arguments, **options):
        os.kill(os.getpid(), number)
        real(*arguments, **options)

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    assert run() == (1, [NOT_SAVED])
    assert [signal.getsignal(one) for one in SIGNALS] == before
    assert versions(store, SUPPLEMENTS_KEY) == 1


def test_ctrl_c_at_the_question(run, editor, ask):
    editor.contents, ask.answers = [INVALID], [KeyboardInterrupt]
    assert run() == (1, [REASON, NOT_SAVED])


def test_ctrl_c_while_saving_does_not_say_that_nothing_was_saved(store, run, editor, monkeypatch):
    store.put(SUPPLEMENTS_KEY, OLD)
    editor.contents = [NEW]
    monkeypatch.setattr(store, "put", _raise(KeyboardInterrupt()))
    assert run() == (1, [
        "Stopped while supplements.yaml was being saved. Run the command again to see which version S3 has."])


@pytest.fixture
def script(tmp_path) -> Path:
    """An editor that notes its arguments, and fails when one of them is `fail`."""
    path = tmp_path / "test editor.py"
    path.write_text("import sys\nwith open(sys.argv[-1], 'a') as file: file.write(repr(sys.argv[1:-1]))\n"
                    "sys.exit('fail' in sys.argv)\n")
    return path


@pytest.mark.parametrize(("visual", "editor_setting", "expected"), [
    ("visual --wait", "editor", ["visual", "--wait"]), (None, "editor", ["editor"]), ("", "editor", ["editor"])])
def test_open_editor(monkeypatch, tmp_path, script, visual, editor_setting, expected):
    for name, arguments in (("VISUAL", visual), ("EDITOR", editor_setting)):
        monkeypatch.setenv(name, f"'{sys.executable}' '{script}' {arguments}" if arguments else "")
    file = tmp_path / "file.yaml"
    open_editor(file)
    assert file.read_text() == repr(expected)


def test_without_a_setting_it_is_nano(monkeypatch, tmp_path):
    for name in ("VISUAL", "EDITOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(EditorFailed, match="^nano$"):
        open_editor(tmp_path / "file.yaml")
    nano = tmp_path / "nano"
    nano.write_text('#!/bin/sh\necho nano > "$1"\n')
    nano.chmod(0o755)
    open_editor(tmp_path / "file.yaml")
    assert (tmp_path / "file.yaml").read_text() == "nano\n"


def test_an_editor_that_exits_with_an_error(monkeypatch, tmp_path, script):
    monkeypatch.setenv("VISUAL", f"'{sys.executable}' '{script}' fail")
    with pytest.raises(EditorFailed) as raised:
        open_editor(tmp_path / "file.yaml")
    assert str(raised.value) == sys.executable


def test_a_setting_that_is_no_command(monkeypatch, tmp_path):
    monkeypatch.setenv("VISUAL", "code '--wait")
    with pytest.raises(EditorFailed, match="^code$"):
        open_editor(tmp_path / "file.yaml")


def test_the_command_line(store, monkeypatch, tmp_path, script, given, capsys):
    """With the real editor, and the client the command makes itself."""
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))
    monkeypatch.setenv("VISUAL", f"'{sys.executable}' '{script}' '# --wait'")
    assert commands.main(["edit-config", f"--from={given}", "--", "supplements"]) == 1  # the script breaks the file
    assert "can't be used" in capsys.readouterr().out
    monkeypatch.setenv("VISUAL", "true")
    assert commands.main(["edit-config", f"--from={given}", "--", "supplements"]) == 0
    assert store.get(SUPPLEMENTS_KEY).body == OLD
    assert commands.main(["edit-config", "--", "supplements"]) == 0
    assert capsys.readouterr().out.splitlines() == [SAVED, WINDOW, UNCHANGED, WINDOW]


def test_the_command_never_writes_twice():
    """A repeated write after a lost answer would look like a change by somebody else."""
    assert commands.s3_client().meta.config.retries["total_max_attempts"] == 1


def test_every_client_reads_the_login_again(monkeypatch):
    for key in ("made-up-1", "made-up-2"):
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", key)
        assert commands.s3_client()._request_signer._credentials.access_key == key


def test_a_profile_that_does_not_exist(monkeypatch, capsys):
    monkeypatch.setenv("AWS_PROFILE", "made-up")
    assert commands.main(["edit-config", "--", "supplements"]) == 1
    assert capsys.readouterr().out == "Could not log in to AWS: The config profile (made-up) could not be found\n"
