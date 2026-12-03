"""CR-124: request-budget arithmetic.

The 1.1.9 computation derived a time-based prefill budget and then
manufactured capacity with minimum-value clamps:

    effective_budget = max(1200, min(item_budget, time_budget_tokens))
    source_budget    = max(600, effective_budget - fixed_overhead
                                        - retrieval_budget)

Job 66: 4096-token generation at the assumed 8 tok/s costs an estimated
512 s; with the 90 s margin that already exceeds the 600 s request
timeout, so ``time_budget_tokens`` was 0 and BOTH clamps fired — a 1200
token budget when the measured fixed instruction overhead alone was
~1287 tokens. No batch could ever fit, yet the arithmetic reported a
viable budget and the queue split forever.

The repaired arithmetic (this module) separates the two constraints:

* CAPACITY (hard): the model context (32768) bounds the prompt physically.
  No clamp may create room beyond it.
* TIME (soft, estimated): prefill + generation + margin should fit inside
  the provider request timeout. These are ESTIMATES — a pessimistic
  estimate must never stall the audit, and an optimistic one must never
  hide timeouts. When the time estimate leaves no prefill room the plan
  sizes requests to the capacity bound, discloses that requests may hit
  the request timeout (an honest per-batch failure), and suggests the
  configuration changes that would restore time feasibility.

The plan never raises the configured generation budget, context capacity
or request timeout, and never lowers them silently. When even the capacity
bound cannot cover the measured fixed overhead plus one minimal source
piece, the workload is declared INFEASIBLE with an actionable reason and
the caller defers the work explicitly instead of splitting forever.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# the smallest source allocation worth sending: a minimal piece must be
# able to carry at least a few lines plus its delivery overhead, otherwise
# the request would be pure instructions (an inspection request with no
# source content is not an inspection)
MIN_SOURCE_TOKENS = 64
# CR-192: minimum viable SOURCE allowance per batch. The 1.1.15 planner let
# the retrieval budget consume everything above MIN_SOURCE_TOKENS, leaving a
# 64-token source budget (reproduced: batch_budget source_budget_tokens=64
# with 1853 retrieval tokens inside a 2696 effective prefill) — every real
# work item then fragments into 1-line segments that can never complete
# (the audited request-budget-enforcement failure). The planner's own
# contract (see module docstring) floors the source allowance at 600 tokens
# and shrinks retrieval to make room.
SOURCE_FLOOR_TOKENS = 600
FRAMING_TOKENS = 40       # per-file delivery framing in assemble_group
# CR-142: ESTIMATES, not guarantees — every plan value derives from the
# character-based approximation (chars/4), which under- and over-counts
# real tokenizers. The submission choke (measured per request, fail
# closed) is the enforcement boundary; the plan only SIZES work.
# CR-142: ESTIMATES, not guarantees — every plan value derives from the
# character-based approximation (chars/4), which under- and over-counts
# real tokenizers. The submission choke (measured per request, fail
# closed) is the enforcement boundary; the plan only SIZES work.
# CR-142: ESTIMATES, not guarantees — every plan value derives from the
# character-based approximation (chars/4), which under- and over-counts
# real tokenizers. The submission choke (measured per request, fail
# closed) is the enforcement boundary; the plan only SIZES work.
# CR-142: ESTIMATES, not guarantees — every plan value derives from the
# character-based approximation (chars/4), which under- and over-counts
# real tokenizers. The submission choke (measured per request, fail
# closed) is the enforcement boundary; the plan only SIZES work.
# CR-142: ESTIMATES, not guarantees — every plan value derives from the
# character-based approximation (chars/4), which under- and over-counts
# real tokenizers. The submission choke (measured per request, fail
# closed) is the enforcement boundary; the plan only SIZES work.
MAX_RETRIEVAL_TOKENS = 2500


@dataclass
class BudgetPlan:
    """Resolved request-size plan for one role run. Immutable once computed;
    every field is reported in the batch-budget event and diagnostics."""
    feasible: bool
    effective_prefill: int     # submission-gate budget for the FULL request
    source_budget: int         # net allowance for source content per batch
    retrieval_budget: int
    fixed_overhead: int        # MEASURED estimate of the assembled preamble
    item_capacity: int         # context-derived hard capacity
    time_budget_tokens: int    # 0 when the time estimate leaves no room
    time_feasible: bool        # time estimate leaves prefill room
    reason: str | None = None  # actionable diagnostic when not feasible
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "feasible": self.feasible,
            "prefill_budget_tokens": self.effective_prefill,
            "source_budget_tokens": self.source_budget,
            "retrieval_budget_tokens": self.retrieval_budget,
            "fixed_overhead_tokens": self.fixed_overhead,
            "context_item_budget_tokens": self.item_capacity,
            "time_budget_tokens": self.time_budget_tokens,
            "time_feasible": self.time_feasible,
            "reason": self.reason,
            "notes": self.notes,
        }


def compute_request_budget(
    *,
    item_capacity: int,
    fixed_overhead: int,
    timeout_s: float,
    max_output: int,
    gen_rate_tok_s: float,
    prefill_rate_tok_s: float,
    margin_s: float,
    retrieval_max: int = MAX_RETRIEVAL_TOKENS,
) -> BudgetPlan:
    """Resolve the request-size plan. All rates are ESTIMATES; the plan
    treats them as such (never as guaranteed execution times)."""
    item_capacity = max(1, int(item_capacity))
    fixed_overhead = max(0, int(fixed_overhead))

    gen_time_s = float(max_output) / max(1.0, float(gen_rate_tok_s))
    prefill_time_s = float(timeout_s) - gen_time_s - float(margin_s)
    time_budget_tokens = int(max(0.0, prefill_time_s)
                             * max(1.0, float(prefill_rate_tok_s)))

    # minimum request that can carry any inspection at all
    min_viable = fixed_overhead + MIN_SOURCE_TOKENS + FRAMING_TOKENS
    notes: list[str] = []

    if time_budget_tokens >= min_viable:
        effective = min(item_capacity, time_budget_tokens)
        time_feasible = True
    else:
        # CR-124: the time estimate leaves no usable prefill room. Do NOT
        # clamp up to a fabricated minimum and do NOT stall: the context
        # capacity is the hard physical bound, so size to it and disclose
        # that requests may hit the request timeout. The per-batch failure
        # path records timeouts honestly; the measured generation rate
        # adapts future plans (measured > assumed restores feasibility).
        effective = item_capacity
        time_feasible = False
        notes.append(
            f"time estimate infeasible: {max_output}-token generation at "
            f"{gen_rate_tok_s:.1f} tok/s = {gen_time_s:.0f}s + margin "
            f"{margin_s:.0f}s exceeds the {timeout_s:.0f}s request timeout; "
            "requests are sized to the context-derived capacity instead and "
            "may time out (recorded per batch). Restores: raise the provider "
            "timeout, lower the generation budget, or supply a measured "
            "generation rate above the assumed one.")
        if effective < min_viable:
            return BudgetPlan(
                feasible=False, effective_prefill=effective,
                source_budget=0, retrieval_budget=0,
                fixed_overhead=fixed_overhead, item_capacity=item_capacity,
                time_budget_tokens=time_budget_tokens, time_feasible=False,
                reason=(
                    "infeasible workload: even the full context-derived "
                    f"capacity ({item_capacity} tokens) is below the measured "
                    f"fixed instruction overhead plus one minimal source "
                    f"piece ({min_viable} tokens). Reduce the fixed overhead "
                    "(shorter specialist brief/standards/manifests), shrink "
                    "the retrieval budget, or raise the context capacity — "
                    "no segmentation can fix this."),
                notes=notes)

    # retrieval: bounded by its configured budget and by what the effective
    # budget can carry after instructions and one minimal source piece
    # IR-067 (1.1.17): a NEGATIVE retrieval allocation (a mis-derived
    # retrieval_max upstream) propagated straight into the source budget —
    # subtracting a negative number MANUFACTURED source capacity beyond
    # the effective budget. Retrieval is clamped to [0, ...].
    retrieval_budget = max(0, min(
        int(retrieval_max),
        max(0, effective - fixed_overhead - SOURCE_FLOOR_TOKENS - FRAMING_TOKENS)))
    source_budget = effective - fixed_overhead - retrieval_budget - FRAMING_TOKENS
    if source_budget < SOURCE_FLOOR_TOKENS:
        # CR-192: the floor outranks retrieval — drop retrieval before
        # shrinking the source allowance below SOURCE_FLOOR_TOKENS
        retrieval_budget = 0
        source_budget = effective - fixed_overhead - FRAMING_TOKENS
        if source_budget < SOURCE_FLOOR_TOKENS:
            notes.append("retrieval dropped: it cannot fit beside the fixed "
                         "overhead and the minimum source allowance")
        if source_budget < MIN_SOURCE_TOKENS:
            notes.append("retrieval dropped: it cannot fit beside the fixed "
                         "overhead and source content")
            return BudgetPlan(
                feasible=False, effective_prefill=effective,
                source_budget=max(0, source_budget), retrieval_budget=0,
                fixed_overhead=fixed_overhead, item_capacity=item_capacity,
                time_budget_tokens=time_budget_tokens,
                time_feasible=time_feasible,
                reason=(
                    "infeasible workload: measured fixed instruction overhead "
                    f"({fixed_overhead} tokens) leaves no source room inside "
                    f"the effective prefill budget ({effective} tokens). "
                    "Reduce the fixed overhead (shorter specialist brief/"
                    "standards/manifests) or raise the effective budget "
                    "(larger context capacity or a feasible timeout) — "
                    "no segmentation can fix this."),
                notes=notes)
    return BudgetPlan(
        feasible=True, effective_prefill=effective,
        source_budget=source_budget, retrieval_budget=retrieval_budget,
        fixed_overhead=fixed_overhead, item_capacity=item_capacity,
        time_budget_tokens=time_budget_tokens, time_feasible=time_feasible,
        reason=None, notes=notes)
