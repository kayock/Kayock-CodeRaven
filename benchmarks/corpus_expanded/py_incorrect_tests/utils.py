"""Utility helpers."""

def record_visit(visitor, log=[]):                 # mutable default argument shared across calls
    log.append(visitor)
    return log

def build_handlers():
    handlers = []
    for i in range(3):
        handlers.append(lambda: i * 10)            # late binding: all handlers capture final i
    return handlers

def compare_tag(value):
    if value is "primary":
        return True
    return False

def total_cents(amounts):
    total = 0.0
    for a in amounts:
        total += a
    return int(total * 100)
