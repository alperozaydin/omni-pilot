"""CLI entry point for Omni Pilot."""
from __future__ import annotations

import argparse
import difflib
import glob
import logging
import os
import sys

from omni_pilot.config import (
    S3ConfigError,
    load_food_mappings,
    load_s3_config,
    load_settings,
    resolve_path,
)
from omni_pilot.custom_foods import CustomFoodsError, load_custom_foods
from omni_pilot.macrofactor import MacroFactorError
from omni_pilot.parser import food_names_in_exports
from omni_pilot.s3 import S3Client, S3Error
from omni_pilot.sync import (
    EXPORTS_DIR,
    DataFile,
    StillChangingError,
    SyncError,
    data_files,
    pull,
    pull_exports,
    push,
    state_path,
    upload_export,
)
from omni_pilot.translator import (
    cached_food_names,
    normalise_query,
    set_mapping,
    stored_mappings,
)

logger = logging.getLogger(__name__)

# Default paths relative to project root
DEFAULT_SETTINGS = "config/settings.yaml"
DEFAULT_MAPPINGS = "config/food_mappings.yaml"
DEFAULT_DB = "db/food_db.json"
DEFAULT_CUSTOM_FOODS = "config/custom_foods.yaml"


def _s3_context(settings: dict) -> tuple[S3Client, list[DataFile], str] | None:
    """The S3 client, the data files and the sync state file; None when S3 is not configured."""
    config = load_s3_config(settings)
    if config is None:
        return None
    db_path = resolve_path("database_path", DEFAULT_DB, settings)
    mappings_path = resolve_path("mappings_path", DEFAULT_MAPPINGS, settings)
    custom_foods_path = resolve_path("custom_foods_path", DEFAULT_CUSTOM_FOODS, settings)
    return S3Client(config), data_files(db_path, mappings_path, custom_foods_path), state_path(db_path)


def _require_s3_context(settings: dict) -> tuple[S3Client, list[DataFile], str]:
    """Like _s3_context, but a missing or broken S3 setup ends the command with exit code 1."""
    try:
        context = _s3_context(settings)
    except S3ConfigError as e:
        print(f"Error: {e}")
        sys.exit(1)
    if context is None:
        print("Error: S3 is not configured (s3 in settings.yaml or OMNI_PILOT_S3_* variables).")
        sys.exit(1)
    return context


def cmd_pull(args: argparse.Namespace) -> None:
    """Download the data files (and with --exports the MacroFactor exports) from S3."""
    settings = load_settings(args.settings or DEFAULT_SETTINGS)
    client, files, state_file = _require_s3_context(settings)
    try:
        labels = pull(client, files, state_file)
        pulled_exports = pull_exports(client) if args.exports else None
    except (S3Error, SyncError) as e:
        print(f"Error: {e}")
        sys.exit(1)
    found = ", ".join(labels) if labels else "nothing there yet"
    print(f"S3: pulled from {client.config.bucket} ({found})")
    if pulled_exports is not None:
        for name in pulled_exports:
            print(f"  export downloaded: {name}")
        if not pulled_exports:
            print("  no new exports")


def cmd_push(args: argparse.Namespace) -> None:
    """Upload the named exports, then the data files that changed."""
    settings = load_settings(args.settings or DEFAULT_SETTINGS)
    client, files, state_file = _require_s3_context(settings)
    try:
        # Exports first: if one fails, no data file goes up.
        for path in args.export or []:
            result = upload_export(client, path)
            if result is None:
                print(f"  {path}: no dates, not uploaded")
                continue
            key, uploaded = result
            print(f"  {key}: {'uploaded' if uploaded else 'already in S3'}")
    except (S3Error, SyncError) as e:
        print(f"Error: {e}")
        sys.exit(1)
    labels = _push_or_exit(client, files, state_file)
    for label in labels:
        print(f"  {label}: uploaded")
    if not labels:
        print(f"S3: data files in {client.config.bucket} are up to date")


PUSH_CONFLICT_HINT = "Run `make pull` (it replaces your local changes), redo them, then push again."
PUSH_AGAIN_HINT = "Your local changes are kept. Run `make push` again."


def _push_or_exit(client: S3Client, files: list[DataFile], state_file: str) -> list[str]:
    """Push the data files that changed; a failure ends the command with exit code 1."""
    try:
        return push(client, files, state_file)
    except (S3Error, SyncError) as e:
        if isinstance(e, S3Error) and e.kind == "conflict":
            print(f"Error: {e} {PUSH_CONFLICT_HINT}")
        elif isinstance(e, StillChangingError):
            print(f"Error: {e} {PUSH_AGAIN_HINT}")
        else:
            print(f"Error: {e}")
        sys.exit(1)


def _close_names(food: str, names: set[str]) -> list[str]:
    """Up to three known names like `food`: the same name in another case first, then similar ones."""
    by_folded: dict[str, list[str]] = {}
    for name in sorted(names):
        by_folded.setdefault(name.casefold(), []).append(name)
    close = list(by_folded.get(food.casefold(), []))
    for folded in difflib.get_close_matches(food.casefold(), by_folded, n=3):
        close += [name for name in by_folded[folded] if name not in close]
    return close[:3]


def cmd_update_mapping(args: argparse.Namespace) -> None:
    """Set a food's USDA lookup text in the database and food_mappings.yaml, through S3 when configured."""
    food = args.food.strip()
    query = normalise_query(args.query)
    if not food or not query:
        print("Error: FOOD and QUERY must not be empty.")
        sys.exit(1)

    settings = load_settings(args.settings or DEFAULT_SETTINGS)
    db_path = resolve_path("database_path", DEFAULT_DB, settings)
    mappings_path = resolve_path("mappings_path", DEFAULT_MAPPINGS, settings)
    custom_foods_path = resolve_path("custom_foods_path", DEFAULT_CUSTOM_FOODS, settings)
    try:
        s3 = _s3_context(settings)
    except S3ConfigError as e:
        print(f"Error: {e}")
        sys.exit(1)
    if s3 is None:
        print("S3: not configured — local files only")
    else:
        client, files, state_file = s3
        try:
            pull(client, files, state_file)
            pull_exports(client)
        except (S3Error, SyncError) as e:
            print(f"Error: {e}")
            sys.exit(1)
        print(f"S3: pulled from {client.config.bucket}")

    recipe_error = None
    try:
        recipe_of = load_custom_foods(custom_foods_path)["by_food"]
    except CustomFoodsError as e:
        recipe_of, recipe_error = {}, e

    stored = stored_mappings(db_path, mappings_path)
    names = cached_food_names(db_path) | set(stored) | set(load_food_mappings(mappings_path)) | set(recipe_of)
    if food not in names:
        # Only here, as reading every export is slow: a food that was never
        # translated is stored nowhere else.
        names |= food_names_in_exports(sorted(glob.glob(os.path.join(EXPORTS_DIR, "*.xlsx"))))
    if food not in names:
        close = _close_names(food, names)
        hint = " Did you mean: " + ", ".join(f'"{name}"' for name in close) + "?" if close else ""
        print(f'Error: Unknown food "{food}".{hint}')
        sys.exit(1)

    old = stored.get(food)
    if old == query:
        print(f'"{food}" is already "{query}" — nothing changed.')
        return
    if food in recipe_of:
        print(
            f'Note: "{food}" is in the custom recipe "{recipe_of[food]}", which takes precedence: '
            "the new lookup text has no effect while the recipe lists it."
        )
    elif recipe_error is not None:
        print(f"Note: custom_foods.yaml is invalid ({recipe_error}), so it was not checked for a recipe.")

    set_mapping(food, query, db_path, mappings_path)
    print(f'"{food}": "{old}" → "{query}"' if old is not None else f'"{food}": "{query}" (set)')
    if s3 is not None:
        for label in _push_or_exit(*s3):
            print(f"  {label}: uploaded")
    if food in recipe_of:
        return  # the note above says that nothing changes for it
    if s3 is None:
        print("Only the local files have changed.")
    elif recipe_error is not None:  # the cloud uses no food file while one of them is broken
        print("This has no effect in the cloud until custom_foods.yaml is corrected.")
    elif query == "skip":
        print("The cloud leaves it out now, which can take a few minutes.")
    else:
        print("The cloud looks it up now, which can take a few minutes. `make pull` then brings the new match.")


def main() -> None:
    """Main CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    parser = argparse.ArgumentParser(
        prog="omni_pilot",
        description="Omni Pilot: the food files shared through S3",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    pull_parser = subparsers.add_parser("pull", help="Download the data files from S3")
    pull_parser.add_argument(
        "--exports", action="store_true", help="Also download MacroFactor exports missing from data/"
    )
    pull_parser.add_argument(
        "--settings", default=None, help=f"Path to settings (default: {DEFAULT_SETTINGS})"
    )

    push_parser = subparsers.add_parser("push", help="Upload changed data files to S3")
    push_parser.add_argument(
        "--export", action="extend", nargs="+", metavar="FILE", help="MacroFactor exports to upload first"
    )
    push_parser.add_argument(
        "--settings", default=None, help=f"Path to settings (default: {DEFAULT_SETTINGS})"
    )

    update_parser = subparsers.add_parser("update-mapping", help="Set a food's USDA lookup text")
    update_parser.add_argument("food", help="The food's name exactly as logged in MacroFactor")
    update_parser.add_argument("query", help='The USDA lookup text, or "skip" to leave the food out')
    update_parser.add_argument(
        "--settings", default=None, help=f"Path to settings (default: {DEFAULT_SETTINGS})"
    )

    args = parser.parse_args()

    try:
        if args.command == "pull":
            cmd_pull(args)
        elif args.command == "push":
            cmd_push(args)
        elif args.command == "update-mapping":
            cmd_update_mapping(args)
    except MacroFactorError as e:
        print(f"Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
