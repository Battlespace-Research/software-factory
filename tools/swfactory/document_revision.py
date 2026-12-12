"""One canonical representation per orchestrated document revision."""
import re


def parse_revision(text: str) -> int | str:
    """Dotted amendments are labels, so 2.10 is distinct from 2.1."""
    if not isinstance(text, str) or not re.fullmatch(r"[1-9][0-9]*(?:\.[1-9][0-9]*)?", text):
        raise ValueError("use a document revision such as 2 or 2.10 (positive parts without leading zeros)")
    return text if "." in text else int(text)
