"""String and list helpers used by the order processor."""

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
