# API End-to-End Qualification — v1.1.13 (CR-169 acceptance)

Test: tests/test_cr169_api_e2e.py against the REAL application (create_app()
+ production lifespan + JobManager + engine), operator provider configured
in coderaven.yaml, recording HTTP inference fixture. No manual job rows; no
pre-created audit snapshots.

Executed lifecycle:
1. POST /api/repositories (dashboard import) -> repository row.
2. POST /api/audits (the exact dashboard request; snapshot_id NOT supplied).
3. The lifecycle creates the snapshot in preparation and the integrity gate
   validates the real published snapshot.
4. Specialists run as real Agents through the provider adapter (structured
   schemas on the wire).
5. The seeded defect is discovered; verification attaches an AI verdict to
   the seeded finding.
6. Coverage records full acknowledgements; completeness=complete with a clean
   obligations block.
7. write_report_files generates the report containing the seeded finding and
   the completeness verdict.

Result: PASS. The primary acceptance path — an ordinary operator imports a
repository, launches an audit through the dashboard-equivalent API, receives
successful AI inspection, and obtains an accurate report. The station
qualification (12/12) runs the same route-based creation with the
strengthened gate (effective 32768/600/4096, verification bound to the seeded
finding, token accounting tied to recorded HTTP volume).
