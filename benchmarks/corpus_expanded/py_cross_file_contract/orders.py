"""Order checkout service."""
from pricing import compute_total, MAX_ITEMS

def checkout(cart):
    return compute_total(len(cart), cart[0].price) if cart else 0

def bulk_limit(cart):
    # enforce the bulk ordering limit
    if len(cart) > MAX_ITEMS:
        raise ValueError("cart too large")
    return True
