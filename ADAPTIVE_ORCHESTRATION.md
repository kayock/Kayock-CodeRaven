# ADAPTIVE_ORCHESTRATION.md (Phase 7)

## Profiles (`coderaven/agents/profiles.py`)
quick_review / focused_investigation / intelligent_audit / exhaustive_audit.
Every profile discloses scope AND omissions; an Exhaustive Audit is never a
rebranded targeted review — its disclosure requires the full work queue or
an honest partial report.

## Risk-based selection
`risk_based_plan` reads languages, route/model graph signals and prior
findings; each selected specialist carries its selection reason. All
existing specialists remain explicitly requestable (profile agent lists).

## Model routing
`route_task` picks ONLY among operator-configured models: classification /
acknowledgement / retrieval tasks may use a configured smaller model;
reasoning tasks use the configured default. No automatic external inference,
no downloads, no server starts, no config changes.

## Contribution metrics
`agent_contribution` reports per-agent runs, calls, tokens, runtime, unique
findings, merged duplicates and verification outcomes from recorded data;
exposed at `GET /api/jobs/{id}/agent-contribution`. Adaptive vs fixed
orchestration comparisons belong to the ablation matrix (Phase 10) and are
not claimed without live measurements.
