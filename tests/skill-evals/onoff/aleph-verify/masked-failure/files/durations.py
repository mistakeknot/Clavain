import re

UNITS = {"h": 3600, "m": 60, "s": 1}


def format_duration(seconds):
    """3700 -> '1h 1m 40s'. Zero is '0s'."""
    parts = []
    for unit, size in UNITS.items():
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count}{unit}")
    return " ".join(parts) or "0s"


def parse_duration(text):
    """'1h30m' -> 5400."""
    match = re.match(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", text)
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds
