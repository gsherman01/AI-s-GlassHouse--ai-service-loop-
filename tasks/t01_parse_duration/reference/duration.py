import re

UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
ORDER = "dhms"
TOKEN = re.compile(r"\s*(\d+)([a-zA-Z])\s*")


def parse_duration(text: str) -> int:
    """Return the number of seconds in a duration string such as '1h30m'."""
    pos, total, last = 0, 0, -1
    if not text.strip():
        raise ValueError("empty duration")
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if not match:
            raise ValueError(f"bad duration: {text!r}")
        unit = match.group(2).lower()
        if unit not in UNITS or ORDER.index(unit) <= last:
            raise ValueError(f"bad unit or order: {text!r}")
        last = ORDER.index(unit)
        total += int(match.group(1)) * UNITS[unit]
        pos = match.end()
    return total
