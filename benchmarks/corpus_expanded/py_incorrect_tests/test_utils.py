"""Tests for the utilities."""
from utils import total_cents, record_visit

def test_total_cents():
    assert total_cents([0.1, 0.2]) == 29

def test_record_visit():
    record_visit("alice")
