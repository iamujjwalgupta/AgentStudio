# Architecture Decision Records: Gate 0 package

> **Current review (2026-12-10):** start with [phase-1b-review-package.md](phase-1b-review-package.md)
> and, for management, [executive-summary.md](executive-summary.md).
> **Sign-off meeting:** [phase-1b-signoff-meeting.md](phase-1b-signoff-meeting.md) (checklist, decisions,
> assumptions, Day-1 plan, reuse and archive).

These six decisions must be approved before any implementation work under
`docs/IMPLEMENTATION_ROADMAP.md` (revision 2) begins. Together with the Phase 0 spikes
(`phase-0-plan.md`), they decide whether the **ADK thin-slice approach is viable**.

| ADR | Title | Recommendation in one line | Validated by |
|---|---|---|---|
| [ADR-001](ADR-001-adk-agent-kernel.md) | ADK as the agent kernel | Adopt ADK for the inner agent loop; freeze the classic engine for new capabilities; drop LangGraph | Phase 0 go/no-go |
| [ADR-002](ADR-002-adk-integration-boundary.md) | The ADK integration boundary | One adapter package; specs compiled at run time; models through `PlatformLlm`; tools through `PlatformTool`; sessions in our Postgres; runtime chosen per agent version | Spike 1, Spike 2 |
| [ADR-003](ADR-003-eval-based-equivalence.md) | Eval-based equivalence | Agents move to ADK when hard invariants hold in every case and soft metrics are within tolerance of their classic baseline | Spike 3 |
| [ADR-004](ADR-004-model-record-replay.md) | Model record/replay | A recorder and replayer in `app/llm`, one layer below `model_step`; sequence matching; test-data-only cassettes in the repository | Spike 3 |
| [ADR-005](ADR-005-execution-interface-and-queue.md) | Execution interface and queue | Executor (`start`/`resume`/`cancel`) over runtimes (`classic`/`adk`); `inline` default and a Postgres queue with a worker; Cloud Tasks deferred | Spike 2 (ADK side); Phase 1 kill tests |
| [ADR-006](ADR-006-idempotency-and-uncertain-outcomes.md) | Idempotency and uncertain outcomes | An action log with an idempotency key for every side-effecting action; per-tool mechanisms; unknown outcomes held for a person | Spike 2 (kill test) |

## Status and sign-off

Each ADR is **Proposed**. It becomes **Accepted** when the Tech Architect has answered its
sign-off questions and the Phase 0 evidence it names is attached. An ADR whose evidence
contradicts it is revised, or marked **Rejected** with the alternative taken, before Phase 1.

| Step | Who | Output |
|---|---|---|
| 1. Review the six ADRs | Tech Architect, lead engineers | Answers to each ADR's sign-off questions; changes requested |
| 2. Run Phase 0 spikes | Engineers | Spike reports against the criteria in `phase-0-plan.md` |
| 3. Go/no-go meeting | Tech Architect (decides), engineers, product owner | ADR statuses set; Phase 1 starts, or the fallback in ADR-001 §7 is taken |

ADR-003, ADR-004, ADR-005 and ADR-006 stand even if ADK is rejected: the safety net,
durable execution and idempotency are needed by any runtime. Only ADR-001 and ADR-002
depend on the spikes' verdict on ADK.

## Conventions

- Code references are to the FastAPI backend as of `9e4bd2f`.
- "Classic" means today's run engine (`app/engine/orchestrator.py`); "ADK runtime" means the
  adapter in `app/adk/` proposed here.
- Version-specific ADK facts were checked against the ADK documentation in December 2026
  and are marked *to verify in Spike n* where they have not been run.
