"""A clean module with no seeded defects (false-positive control)."""

def add(a, b):
    return a + b


def median(values):
    if not values:
        raise ValueError("empty list")
    return sorted(values)[len(values) // 2]
