"""String and list helpers used by the order processor (cross-file defect: the
caller in defects.py relies on normalize_quantity below)."""

def normalize_quantity(raw):
    """Normalize a quantity string to int; returns 1 for invalid input."""
    if raw is None:
        return 1
    try:
        return int(str(raw).strip())
    except ValueError:
        return 1

def truncate(s, n):
    return s[:n]
