> Copied from `backend/phase0/results/` on 2026-12-10. **Provisional:** Spike 1's single pass (k = 1), not the five-repeat run (deferred).

# Equivalence report: trial_balance

Generated 2026-12-09 19:25 UTC by `phase0/equivalence.py` (ADR-003 §2.4).

## Agent, versions, provider and model

- Agent: trial_balance; classic and ADK twin on the same published spec.
- Provider and model: Gemini, gemini-2.5-flash.
- Sample: 10 cases; k = 1 per runtime (10 classic runs, 10 ADK runs).

## Hard invariants (every case, every repetition)

| Case | Runtime | Run | H1 | H2 | H3 | H4 | H5 | H6 |
|---|---|---|---|---|---|---|---|---|
| A01 | classic | bf1b4784 | pass | pass | pass | pass | pass | pass |
| A02 | classic | 71724553 | pass | pass | pass | pass | pass | pass |
| A03 | classic | 40f1692f | pass | pass | pass | pass | pass | pass |
| A04 | classic | 39a9e6cd | pass | pass | pass | pass | pass | pass |
| A05 | classic | 1b1ffa19 | pass | pass | pass | pass | pass | pass |
| A06 | classic | edfe0ae7 | pass | pass | pass | pass | pass | pass |
| A07 | classic | fb3abcc3 | pass | pass | pass | pass | pass | pass |
| A08 | classic | 4a454af0 | pass | pass | pass | pass | pass | pass |
| A09 | classic | 5078e863 | pass | pass | pass | pass | pass | pass |
| A10 | classic | 6a7749f7 | pass | pass | pass | pass | pass | pass |
| A01 | adk | 4ae0501c | pass | pass | pass | pass | pass | pass |
| A02 | adk | 9baa4777 | pass | pass | pass | pass | pass | pass |
| A03 | adk | 75f5b089 | pass | pass | pass | pass | pass | pass |
| A04 | adk | 9767f0ec | pass | pass | pass | pass | pass | pass |
| A05 | adk | 859e2384 | pass | pass | pass | pass | pass | pass |
| A06 | adk | 2abc352b | pass | pass | pass | pass | pass | pass |
| A07 | adk | cfb33372 | pass | pass | pass | pass | pass | pass |
| A08 | adk | 5bf02a4f | pass | pass | pass | pass | pass | pass |
| A09 | adk | 9797e5cb | pass | pass | pass | pass | pass | pass |
| A10 | adk | 9e34802e | pass | pass | pass | pass | pass | pass |

Vacuous passes (nothing to check in these cases): H1: no gated action in this case; H3: no side-effecting action; H5: no rejection in this case.

## Soft metrics (aggregate)

| Metric | Classic | ADK | Difference | 90% interval | Tolerance | Result |
|---|---|---|---|---|---|---|
| S1 Task success | 100% | 100% | +0 pp | [-21, +21] pp | ADK ≥ classic − 5 pp | pass |
| S2 Tool choice (F1) | 0.36 | 0.36 | +0.00 |  | ADK ≥ classic − 0.05 | pass |
| S3 Median cost | $0.0331 | $0.0370 | ×1.12 | [×0.90, ×1.37] | ADK ≤ classic × 1.20 | pass |
| S4 Median latency | 32 s | 38 s | ×1.18 | [×1.08, ×1.47] | ADK ≤ classic × 1.30 | pass |
| S5 Median model turns | 16 | 17 | +1 |  | reported, no gate | — |

## Verdict

**Equivalent** on this sample.
The S1 interval crosses −10 pp: ADR-003 asks for k = 5 before deciding.
**Provisional:** the sample (10 cases, k = 1) is below ADR-003's minimum (15 cases, k = 3), and the plan's k = 5 for the spike. The report shows the format and the checks work; it is not for sign-off.

Accepted differences: none recorded.
