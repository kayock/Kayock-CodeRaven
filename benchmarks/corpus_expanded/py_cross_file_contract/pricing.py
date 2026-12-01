"""Pricing module: the provider side of the cross-file contract."""
MAX_ITEMS = 100
BULK_MAX_ITEMS = 25

def compute_total(unit_price, quantity):
    return unit_price * quantity

def validate_bulk(count):
    if count > BULK_MAX_ITEMS:
        return False
    return True
