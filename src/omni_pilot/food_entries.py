"""What an entry of the food database says about itself. No I/O and only the standard library."""


def is_approved(entry: dict) -> bool:
    """Whether a person or the daily review judged the entry's current match to be the logged food."""
    return entry.get("reviewed_fdc_id") is not None and entry["reviewed_fdc_id"] == entry.get("usda_fdc_id")
