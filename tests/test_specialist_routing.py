"""Same-provider specialist model routing (operator-configured only)."""
from __future__ import annotations

from types import SimpleNamespace

from coderaven.agents.profiles import (
    declared_routing_models,
    overlay_specialist_model,
    resolve_specialist_model,
    route_task_for_agent,
)
from coderaven.ai.manager import model_inventory_contains
from coderaven.config import AIProviderConfig


def _pcfg(**kwargs):
    return AIProviderConfig(
        name="ollama-portable", type="ollama", enabled=True,
        base_url="http://10.0.0.45:11434",
        default_model="phi4-mini:latest",
        classification_model="cr-qwen-coder-3b",
        specialist_models={
            "general": "cr-qwen-coder-7b",
            "python_review": "cr-code-review-critic-7b",
            "security": "cr-qwen-coder-7b",
            "logic": "cr-debug-v3-3b",
            "debug": "cr-debug-v3-3b",
            "adversarial": "cr-code-review-critic-7b",
            "cross_file": "cr-qwen-coder-14b",
            "patch": "cr-qwen-coder-7b",
            "false_positive": "cr-qwen-coder-14b",
        },
        **kwargs)


def test_declared_routing_models_are_unique_and_explicit():
    models = declared_routing_models(_pcfg())
    assert "cr-qwen-coder-3b" in models
    assert "cr-qwen-coder-7b" in models
    assert "cr-qwen-coder-14b" in models
    assert models.count("cr-qwen-coder-7b") == 1


def test_security_role_uses_configured_specialist_not_default():
    out = resolve_specialist_model(_pcfg(), role_key="security_reviewer",
                                   task="review")
    assert out["model"] == "cr-qwen-coder-7b"
    assert "same-provider" in out["reason"]


def test_logic_role_prefers_debug_specialist_when_configured():
    out = resolve_specialist_model(_pcfg(), role_key="logic_reviewer",
                                   task="review")
    assert out["model"] == "cr-debug-v3-3b"


def test_adversarial_role_uses_critic_and_verifier_uses_14b():
    adv = resolve_specialist_model(_pcfg(), role_key="adversarial_reviewer")
    ver = resolve_specialist_model(_pcfg(), role_key="finding_verifier")
    assert adv["model"] == "cr-code-review-critic-7b"
    assert ver["model"] == "cr-qwen-coder-14b"


def test_missing_specialist_uses_default_without_substitution():
    pcfg = AIProviderConfig(name="x", default_model="phi4-mini:latest")
    out = resolve_specialist_model(pcfg, role_key="security_reviewer")
    assert out["model"] is None
    assert "default" in out["reason"]


def test_route_task_never_changes_provider():
    pcfg = _pcfg()
    manager = SimpleNamespace(
        config=SimpleNamespace(audit=SimpleNamespace(adaptive_routing=True),
                               providers=[pcfg]),
        get=lambda name: SimpleNamespace(name=pcfg.name),
        default_provider_name=lambda: pcfg.name,
    )
    out = route_task_for_agent(manager, "ollama-portable", "classification")
    assert out["model"] == "cr-qwen-coder-3b"


def test_overlay_keeps_job_model_when_no_map():
    pcfg = AIProviderConfig(name="p", default_model="phi4-mini:latest")
    manager = SimpleNamespace(
        config=SimpleNamespace(providers=[pcfg]),
        default_provider_name=lambda: "p",
    )
    out = overlay_specialist_model(
        manager, "security_reviewer",
        {"provider_name": "p", "model": "phi4-mini:latest"})
    assert out["model"] == "phi4-mini:latest"


def test_overlay_keeps_explicit_non_default_job_model():
    pcfg = _pcfg()
    manager = SimpleNamespace(
        config=SimpleNamespace(providers=[pcfg]),
        default_provider_name=lambda: pcfg.name,
    )
    out = overlay_specialist_model(
        manager, "security_reviewer",
        {"provider_name": pcfg.name, "model": "als-bryce-q4km"})
    assert out["model"] == "als-bryce-q4km"


def test_ollama_latest_tag_matches_bare_model_name():
    offered = {"cr-qwen-coder-7b:latest", "phi4-mini:latest"}
    assert model_inventory_contains(offered, "cr-qwen-coder-7b")
    assert model_inventory_contains(offered, "cr-qwen-coder-7b:latest")
    assert not model_inventory_contains(offered, "cr-qwen-coder-7b:q8")
    assert not model_inventory_contains(offered, "missing")


def test_overlay_applies_specialist_when_job_uses_default():
    pcfg = _pcfg()
    manager = SimpleNamespace(
        # CA-Q7: routing is gated on audit.adaptive_routing — enable it here
        # because this test exercises routing when the feature is ON
        config=SimpleNamespace(providers=[pcfg],
                               audit=SimpleNamespace(adaptive_routing=True)),
        default_provider_name=lambda: pcfg.name,
    )
    out = overlay_specialist_model(
        manager, "logic_reviewer",
        {"provider_name": pcfg.name, "model": "phi4-mini:latest"})
    assert out["model"] == "cr-debug-v3-3b"


def test_specialist_evidence_brief_excludes_current_role():
    from coderaven.agents.orchestrator import AgentOrchestrator

    class _FakeDB:
        def query(self, _sql, _params):
            return [
                {"origin_type": "ai", "origin_tool": None,
                 "origin_agent": "security_reviewer", "title": "SQLi",
                 "severity": "high", "file_path": "sql_vuln.py",
                 "line_start": 7, "ev": "execute(f\"SELECT"},
                {"origin_type": "analyzer", "origin_tool": "bandit",
                 "origin_agent": None, "title": "B602 shell",
                 "severity": "high", "file_path": "subprocess_vuln.py",
                 "line_start": 5, "ev": "shell=True"},
            ]

    orch = AgentOrchestrator(_FakeDB(), None, None, None, None, None, None)
    pack = orch.specialist_evidence_brief(58, exclude_role="security_reviewer")
    assert "B602" in pack
    assert "SQLi" not in pack
    assert "agreement as verification" in pack
