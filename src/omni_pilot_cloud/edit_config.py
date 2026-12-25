"""`make edit-config`: edit supplements.yaml or reference_ranges.yaml in S3, on the Mac with the user's own AWS login.

The file is only saved when it passes the check the ingest function uses, and when nobody else changed it meanwhile. No
value of it is ever printed, and its copy for the editor is deleted however the command ends.
"""
from __future__ import annotations

import os
import shlex
import signal
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from botocore.exceptions import BotoCoreError, ClientError

from omni_pilot_cloud import CONFIG_KEYS
from omni_pilot_cloud.config_files import read_config
from omni_pilot_cloud.errors import FieldError, WriteConflict
from omni_pilot_cloud.store import Store

_EXAMPLES = Path(__file__).parents[2] / "config"
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # the last one: the terminal was closed

_NOT_SAVED = "Nothing was saved."
_WINDOW = ("If your editor opens a window of its own, it has to wait until you close the file, for example: "
           'export EDITOR="code --wait"')


class EditorFailed(Exception):
    """The editor couldn't be started or ended with an error. The text is its name."""


def open_editor(path: Path) -> None:
    """Open the user's editor and wait until it ends. Raises EditorFailed."""
    setting = next((found for name in ("VISUAL", "EDITOR") if (found := os.environ.get(name, "").strip())), "nano")
    try:
        command = shlex.split(setting)
    except ValueError:  # a quote without its second one
        raise EditorFailed(setting.split()[0]) from None
    try:
        failed = subprocess.run([*command, str(path)]).returncode != 0
    except OSError:
        failed = True
    if failed:
        raise EditorFailed(command[0])


def edit_config(
    store: Store,
    name: str,
    start_from: Path | None = None,
    edit: Callable[[Path], None] = open_editor,
    ask: Callable[[str], str] = input,
    log_in_again: Callable[[], Store] | None = None,
) -> int:
    """Let the user edit the file and save it. `start_from` is only for the first upload. Returns the exit code.

    `log_in_again` gives a store with the user's login as it is now, for another attempt to save. Without it, the
    same store is used again.
    """
    key = f"{name.removesuffix('.yaml')}.yaml"
    if key not in CONFIG_KEYS:
        print("There is no config file with this name. Use NAME=supplements or NAME=reference_ranges.")
        return 1
    try:
        with _signals_stop_it():
            return _edit(store, key, start_from, edit, ask, log_in_again or (lambda: store))
    except KeyboardInterrupt:
        print(_NOT_SAVED)
        return 1


@contextmanager
def _signals_stop_it() -> Iterator[None]:
    """Let every signal that ends the command raise KeyboardInterrupt, so that the copy is deleted."""
    before = {number: signal.signal(number, signal.default_int_handler) for number in _SIGNALS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@contextmanager
def _private_folder() -> Iterator[Path]:
    """A folder that only the user can read. A signal that comes while it is being deleted has to wait.

    A closed terminal can send several, so it may also be the second one.
    """
    try:
        with TemporaryDirectory() as folder:
            try:
                yield Path(folder)
            finally:
                signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, _SIGNALS)


def _edit(
    store: Store, key: str, start_from: Path | None, edit: Callable[[Path], None], ask: Callable[[str], str],
    log_in_again: Callable[[], Store],
) -> int:
    given = None
    if start_from is not None:
        try:
            given = start_from.expanduser().read_bytes()
        except OSError:
            print("The file given with FROM can't be read.")
            return 1
    try:
        stored = store.get(key)
    except (BotoCoreError, ClientError) as error:
        print(f"Could not read {key} from S3: {error}")
        return 1
    if stored is not None and given is not None:
        print(f"S3 has {key} already, so FROM isn't used. Run the command without FROM to edit it.")
        return 1
    if stored is not None:
        start = stored.body
    else:
        start = given if given is not None else (_EXAMPLES / f"{Path(key).stem}.example.yaml").read_bytes()

    body = _edited(key, start, edit, ask)
    if body is None:
        return 1
    if body == start and given is None:
        print(f"Nothing changed, so nothing was saved.\n{_WINDOW}")
        return 0
    if not _save(store, key, body, stored.etag if stored else None, ask, log_in_again):
        return 1
    if body == start:  # what was given, untouched: maybe the editor returned before the user was done
        print(_WINDOW)
    return 0


def _edited(key: str, start: bytes, edit: Callable[[Path], None], ask: Callable[[str], str]) -> bytes | None:
    """The file as the user left it, once it passes the check. None when it isn't to be saved, after saying why."""
    with _private_folder() as folder:  # an editor's backup files go with it
        path = folder / key
        path.touch(mode=0o600)
        path.write_bytes(start)
        before = start
        while True:
            try:
                edit(path)
                body = path.read_bytes()
            except EditorFailed as failed:
                print(f"The editor {failed} failed. {_NOT_SAVED}")
                return None
            except OSError:
                print(f"{key} can't be read any more after the editor. {_NOT_SAVED}")
                return None
            try:
                read_config(key, body)
                return body
            except FieldError as error:
                print(f"{key} can't be used: {error}.")
            if body == before:
                print(_WINDOW)
            before = body
            if not _yes(ask, "Open the editor again?"):
                print(_NOT_SAVED)
                return None


def _yes(ask: Callable[[str], str], question: str) -> bool:
    try:
        return ask(f"{question} [Y/n] ").strip().casefold() in ("", "y", "yes")
    except EOFError:  # there is nobody to ask
        return False


def _save(store: Store, key: str, body: bytes, etag: str | None, ask: Callable[[str], str],
          log_in_again: Callable[[], Store]) -> bool:
    """Write the file if S3 still has the version with this ETag, or none. Prints how it went.

    After an error the user can try again, for example after a new login: the edit is only in memory by now.
    """
    try:
        saved = _attempt(lambda: store, key, body, etag)
        while saved is None and _yes(ask, "Try again?"):
            saved = _attempt(log_in_again, key, body, etag, is_first=False)
    except KeyboardInterrupt:
        print(f"Stopped while {key} was being saved. Run the command again to see which version S3 has.")
        return False
    return bool(saved)


def _attempt(connect: Callable[[], Store], key: str, body: bytes, etag: str | None, *, is_first: bool = True
             ) -> bool | None:
    """Whether the file is saved. None after an error that another attempt may not have."""
    try:
        store = connect()
        stored = None if is_first else store.get(key)
        if stored is None or stored.body != body:  # else the last attempt worked, and only its answer got lost
            store.put(key, body, if_match=etag, if_absent=etag is None)
    except WriteConflict:
        print(f"{key} changed in S3 since you opened it. {_NOT_SAVED} Run the command again to edit the new version.")
        return False
    except (BotoCoreError, ClientError) as error:
        print(f"Could not save {key}: {error}")
        return None
    print(f"{key} saved to S3.")
    return True
