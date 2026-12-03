# Snapshot Integrity Qualification — v1.1.13 (CR-170/171/172)

Tests: tests/test_cr170_171_snapshot_integrity.py (11) + the uploaded
independent harness + the v1111/v1112 integrity regression suites.

Positive (accepted): internal symlink; escaping (unsafe) symlink; broken
symlink; binary file; excluded entries recorded, never required on disk,
never served by file_content; historical NULL binary hashes size-checked with
limitations disclosed; validation never rewrites manifest identity.

Negative (rejected): unregistered file added; missing file; modified text;
modified BINARY (the 1.1.12 silent pass now fails); deleted index row with
file present; excluded path appearing in the tree; symlink in the published
tree; interrupted publication (incomplete registration).

Result: PASS (11/11 + independent checks).
