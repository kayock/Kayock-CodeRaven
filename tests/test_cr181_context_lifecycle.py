"""CR-181: shutting an app down must not poison the process-global context.

`lifespan` builds its own AppContext/database and closes both at shutdown. It
used to LEAVE that closed context installed in `coderaven.api.context`, so any
later in-process consumer of `get_context()` — an embedded harness, a
qualification script, a second `TestClient`, or a restart in the same process —
received a terminal handle and failed with `DatabaseClosedError` for a database
it never owned.

That is what made the suite order dependent: a test that entered the app
lifespan poisoned every later test that read the global context
(`test_cr_repairs6::test_propose_binds_validation_hash` failed only when such a
test ran first). This test fails on the pre-repair code.
"""
from fastapi.testclient import TestClient

from coderaven.api.context import get_context, set_context
from coderaven.main import create_app


def test_shutdown_restores_the_previous_context(workspace, ctx):
    set_context(ctx)

    with TestClient(create_app()) as client:
        assert client.get("/api/health").status_code == 200
        # the running app owns its own context while it is up
        assert get_context() is not ctx

    # ... and the previous context is back in the slot, still usable
    assert get_context() is ctx
    assert ctx.db._closed is False
    assert ctx.db.query_one("SELECT 1 AS x")["x"] == 1


def test_closed_context_is_never_left_installed(workspace, ctx):
    set_context(ctx)
    with TestClient(create_app()) as client:
        client.get("/api/system/status")
        running = get_context()
    assert running.db._closed is True, "shutdown closes its own database"
    assert get_context() is not running, (
        "a closed context must not stay installed — later consumers would "
        "receive a terminal DatabaseClosedError")
