import pytest

from coderaven.benchmarks.external_adapters import (
    BenchmarkImportError,
    validate_reviewbench_manifest,
)
from coderaven.verification.investigation import InvestigationPack


def test_delivery_metadata_matches_rendered_evidence():
    pack = InvestigationPack("fixture")
    pack.add("First", "x" * 150, path="a.py", lines=(1, 4))
    pack.add("Second", "not in restricted delivery", path="b.py", lines=(5, 5))
    assert pack.manifest()["sections"] == []
    text = pack.render(94)
    assert len(text) <= 94
    assert "Second" not in text
    sections = pack.manifest()["sections"]
    assert len(sections) == 1
    assert sections[0]["complete"] is False
    assert sections[0]["lines"] is None
    assert pack.manifest()["delivered_chars"] == len(text.split("\n", 1)[1])
    assert len(pack.render(500)) <= 500
    assert [s["lines"] for s in pack.manifest()["sections"]] == [[1, 4], [5, 5]]
    assert all(s["complete"] for s in pack.manifest()["sections"])
    assert pack.render(0) == ""
    assert pack.manifest()["sections"] == []


@pytest.mark.parametrize("identifier", [17, 0, True, False, ["x"], {"x": 1}, None, " "])
def test_reviewbench_identifier_rejected(identifier):
    row = {"instance_id": identifier, "repo": "example/repo", "findings": []}
    with pytest.raises(BenchmarkImportError, match=r"instance\[0\].*instance_id"):
        validate_reviewbench_manifest(row)


@pytest.mark.parametrize("field,value", [("file", []), ("severity", {}),
                                         ("producer", True), ("message", []),
                                         ("category", 5), ("start_line", 1.5)])
def test_reviewbench_invalid_finding_type_rejected(field, value):
    finding = {"file": "a.py", field: value}
    with pytest.raises(BenchmarkImportError, match=rf"instance\[0\].findings\[0\].*{field}"):
        validate_reviewbench_manifest({"instance_id": "x", "repo": "a/b", "findings": [finding]})


@pytest.mark.asyncio
async def test_focused_verifier_sends_exact_recorded_pack(ctx, monkeypatch):
    from types import SimpleNamespace

    from coderaven.agents import verifier
    from coderaven.ai.base import Message, estimate_tokens
    from coderaven.coverage.tracker import CoverageTracker

    pack = InvestigationPack("fixture")
    pack.add("Large source", "hello code\n" * 4000, path="a.py", lines=(1, 4000))
    pack.add("Omitted test", "not sent", path="test_a.py")
    agent = SimpleNamespace(provider_name="mock", start_run=lambda: None,
                            finish_run=lambda *args: None)
    manager = SimpleNamespace(get=lambda name: SimpleNamespace(
        cfg=SimpleNamespace(context_length=10000)))
    monkeypatch.setattr(verifier, "Agent", lambda *args, **kwargs: agent)
    monkeypatch.setattr(verifier, "agent_role_system", lambda agent: Message("system", "fixture"))
    monkeypatch.setattr(verifier, "build_investigation_pack", lambda *args: pack)
    verdict = verifier.VerificationVerdict(verdict="confirmed", confidence=0.9)

    async def capture(agent, messages, schema, **kwargs):
        delivered = messages[1].content.split("### Focused investigation evidence\n", 1)[1][:-1]
        assert "Omitted test" not in delivered
        metadata = pack.manifest()
        assert len(metadata["sections"]) == 1
        assert metadata["sections"][0]["lines"] is None
        assert metadata["delivered_chars"] == len(delivered.split("\n", 1)[1])
        assert sum(estimate_tokens(message.content) for message in messages) <= 2952
        return verdict, {}

    monkeypatch.setattr(verifier, "ask_json", capture)
    engine = verifier.VerificationEngine(ctx.db, ctx.events, ctx.snapshots, manager,
                                         ctx.config.audit, CoverageTracker(ctx.db))
    monkeypatch.setattr(engine, "_cache_store", lambda *args: None)
    engine.cfg.context_token_reserve = 0.5
    engine.cfg.agent_output_max_tokens = 2048
    assert await engine._ai_verify({"uid": "fixture", "job_id": None, "snapshot_id": 1}, {}) is verdict
    assert not ctx.db.query("SELECT 1 FROM coverage WHERE file_path = ?", ("a.py",))
