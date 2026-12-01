# INDEPENDENT_AUDIT_v1150.md — Station inspection of 1.1.4 and 1.1.5 repairs

Method: retrieve and checksum Kayock-CodeRaven-1.1.4.zip; extract into an
isolated qualification workspace; re-read the production qualification
and patch-evaluation call chains; confirm three remaining defects;
repair inside the existing architecture; run one uninterrupted pytest
suite plus ruff and bandit; execute live_checks against Station Ollama
and bubblewrap; run the expanded deterministic benchmark; attempt a
genuine production audit (not counted as completed after timeout).

## Package identity (1.1.4 inbound)

- Outer SHA-256: `63a65b9edbaabf1dfa6db6741cc78961da7ada6a78f72d7c6429c3aa64a37f72` (match).
- ZIP test: OK. 457 archive entries. 456 internal checksums: **zero failures**.
- 254 SHA256SUMS.sources paths under `benchmarks/corpus`. VERSION 1.1.4.

## Confirmed remaining defects (1.1.4)

1. Behavioral regression compared **failure counts**, not test identities.
2. Specialized provenance omitted quantization, review profile and
   containment even when those values were available; missing evidence
   was not a specialized qualification refusal beyond the first missing
   equivalence dimension.
3. Experimental configuration comparison used the **intersection** of
   keys, so a field present in only one record was ignored.

All three were repaired in 1.1.5 as CR-139…CR-141.

## Static / functional (1.1.5 tree)

- Single uninterrupted pytest: **788 passed, 11 skipped, 0 failed**
  (799 collected; +7 tests vs 1.1.4's 792).
- ruff: all checks passed.
- bandit production scope (`coderaven/` + `scripts/`): **0 HIGH, 1
  documented MEDIUM** (B310 localhost health probe in
  `package_readiness.py`, unchanged).

## Live Station gates

- Genuine inference (`live_checks.py inference`, Ollama
  `http://127.0.0.1:11434`, `qwen2.5:3b`): **PASS** (6.465s,
  response `QUALIFICATION-OK`, finish=stop).
- Strong containment (`live_checks.py containment`): **PASS**
  (`bwrap` 0.11.1; sentinel invisible; snapshot read-only/immutable;
  network blocked; timeout cleanup).
- Deterministic expanded corpus: completed. Detected 1 / recall
  ~0.019 / 19 unmatched analyzer findings. Execution tier
  `deterministic_only`. Requested containment `bwrap`; observed claim
  `mixed` (deterministic in-process vs bwrap analyzers — labelled, not
  overridden).
- Genuine `logic_audit` on `py_payment_defects` with compact schemas,
  retrieval, graph, intelligent_audit profile: **incomplete**. Analyzers
  completed under `bwrap`. `logic_reviewer` produced 1969 prompt + 2048
  completion tokens (output limit) then the 1200s outer wait cancelled
  the job. **Not counted as a completed intelligence run.**

## Intelligence research targets

90% structured-output reliability, expanded AI-track recall/precision,
duplicate reduction and patch behavioral rates were **not** established
by a completed 52-defect genuine AI benchmark in this session. Negative
or incomplete measurements are not overridden.
