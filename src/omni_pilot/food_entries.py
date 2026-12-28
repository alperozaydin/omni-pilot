"""What an entry of the food database says about itself. No I/O and only the standard library."""

import sys

MACROS = ("protein_g", "fat_g", "carbs_g", "fiber_g")
# Old key -> new key. The values of the old ones are in grams, whatever their names say.
_KEYS_IN_GRAMS = {"omega3_epa_mg": "epa_mg", "omega3_dha_mg": "dha_mg"}


def is_approved(entry: dict) -> bool:
    """Whether a person or the daily review judged the entry's current match to be the logged food."""
    return entry.get("reviewed_fdc_id") is not None and entry["reviewed_fdc_id"] == entry.get("usda_fdc_id")


def is_kept(entry: dict) -> bool:
    """Whether the entry's match stays for as long as its lookup text does: it is approved and not damaged."""
    return not entry.get("not_found") and is_approved(entry) and is_usable_match(entry)


def needs_no_lookup_text(entry: dict) -> bool:
    """Whether the food can do without a lookup text, because the match that stays was found by its own name."""
    return is_kept(entry) and entry.get("usda_query") == entry.get("original_name")


def text_of_kept_match(entry: dict) -> str | None:
    """The lookup text that found the match that stays. None when its food needs none, or when it is no usable text."""
    text = entry.get("usda_query")
    usable = is_kept(entry) and not needs_no_lookup_text(entry) and is_storable_text(text) and text.strip()
    return text if usable else None


def is_usable_match(entry: dict) -> bool:
    """Whether every field of a match that gets used has a usable value. A damaged match counts as none.

    A match from before the app stored macros has none, and is usable.
    """
    macros = entry.get("usda_macros")
    return (
        _has_usable_nutrients(entry)
        and (macros is None or _are_figures(macros))
        and type(entry.get("usda_fdc_id")) in (int, type(None))
        and isinstance(entry.get("confidence"), str | None)
        and _is_figure(entry.get("macro_distance"))
    )


def is_usable_ingredient(entry: dict) -> bool:
    """The same for an ingredient. It has to name all four macros, because a recipe needs them."""
    macros = entry.get("usda_macros")
    return _has_usable_nutrients(entry) and _are_figures(macros) and macros.keys() >= set(MACROS)


def with_key_units(entry: dict) -> dict:
    """The match or ingredient with EPA and DHA in mg, as their keys say. Older code stored them in grams.

    The same object when there is nothing to convert or its nutrients are damaged. A value that is there under the new
    key stays.
    """
    figures = entry.get("per_100g")
    if not _are_figures(figures) or figures.keys().isdisjoint(_KEYS_IN_GRAMS):
        return entry
    converted = {new: None if figures[old] is None else figures[old] * 1000
                 for old, new in _KEYS_IN_GRAMS.items() if old in figures}
    others = {key: value for key, value in figures.items() if key not in _KEYS_IN_GRAMS}
    return {**entry, "per_100g": {**converted, **others}}


def is_storable_text(value: object) -> bool:
    """Whether it is a text without half characters: no request can send one, and SQLite refuses it."""
    if not isinstance(value, str):
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _has_usable_nutrients(entry: dict) -> bool:
    return isinstance(entry.get("usda_name"), str | None) and _are_figures(entry.get("per_100g"))


def _are_figures(value: object) -> bool:
    return isinstance(value, dict) and all(map(_is_figure, value.values()))


def _is_figure(value: object) -> bool:
    """Whether it is a finite number, or None: USDA has no value."""
    return value is None or type(value) in (int, float) and abs(value) <= sys.float_info.max
