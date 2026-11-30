"""Tests for the order processor — deliberately insufficient and one broken."""
from defects import apply_discount, StateMachine, normalize_quantity


def test_apply_discount():
    assert apply_discount(100, 10) == 90


def test_state_machine_happy():
    sm = StateMachine()
    assert sm.transition("paid")
    assert sm.transition("shipped")


def test_normalize_quantity():
    # BROKEN TEST: asserts wrong behavior (normalize_quantity("x") returns 1, not 0)
    assert normalize_quantity("x") == 0


def test_truncate():
    from utils import truncate
    assert truncate("hello", 3) == "hel"
