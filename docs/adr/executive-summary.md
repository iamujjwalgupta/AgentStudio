# Agent Studio ADK programme: executive summary

**Date:** 10 December 2026.

**Decision requested:** approve Phase 1b to start once the Tech Architect has signed off.

## Where we are

We are moving Agent Studio's agents onto Google's Agent Development Kit (ADK), step by step,
with safety checks at each stage. **No user is affected yet:**
- ADK is switched off by default;
- every agent still runs on the existing engine.

## What has been achieved

- **Phase 0 (trial): passed, with conditions.**
  - On Gemini, ADK ran our Finance agents with the same results as today's engine (10 of 10
    cases).
  - Approvals worked across restarts, and no action ran twice after a crash.
  - Three conditions remain: Claude models, a larger equivalence run, and the screen for
    uncertain actions.
- **Phase 1a (safety net): complete.**
  - ADK is part of the application, pinned and audited, behind an off switch.
  - Every change is now checked automatically by replaying recorded Finance agent runs, with
    no network and no cost.
  - All automated checks pass (1,752 tests).
- **Phase 1b: planned and ready for sign-off.** It has been planned in stages, with the
  decisions, risks and migrations reviewed. No Phase 1b code has been written.

## What remains

| Step | What it gives | Before |
|---|---|---|
| **Phase 1b** (about 5 weeks) | No action runs twice without anyone knowing; uncertain actions go to a person ("Did this happen?"); crashed runs recover; runs can be cancelled | Any agent uses ADK |
| Claude validation | Claude-based agents on ADK | Claude agents move (Gemini agents may move without it) |
| Full equivalence run per agent | Evidence that each agent behaves the same | That agent moves |
| Phase 2, then Phase 3 | Ungated agents on ADK, then agents that need approvals | Production use |

## Costs so far

- **Model spend:** about **US$20.90** of the US$25 December cap, all in Phase 0. Phase 1a
  spent nothing, because its tests replay recordings.
- **Spend still needed:**
  - before ADK rollout: Claude validation (US$4–8) and Agent A's equivalence run (US$3–4).
    That is more than the US$4.10 left this month, so it is expected in January;
  - later: Agent B's equivalence run (about US$45), budgeted for Phase 3.
- **Engineering time:** Phase 0 ran from 4 to 10 December, and Phase 1a was completed on
  10 December, against a plan of 13–17 engineer-days. Hours actually spent were not tracked
  in these records.

## Expected Phase 1b effort

- **About 40–52 engineer-days:** two backend engineers and one frontend engineer, for about
  5 weeks.
- **No model spend.**
- **Reviewer time:** about 1 day for the Tech Architect, and 1 hour for product.

## Major risks

| Risk | How it is handled |
|---|---|
| Phase 1b changes the engine every agent uses today | Full automated tests and recorded-run replays before each change merges |
| Crash recovery switched on before the safety net is complete | Built last; enabled only after the safety net and the new screen are in place |
| The old (Next.js) app shares the production database and could show the new checks as ordinary approvals | A database rule refuses its answers; a small guard hides the checks; checks stay off until it is live |
| Outcome checks left unanswered | Reminders, an inbox badge, and Cancel |
| Budget and Claude key not yet available | They do not block Phase 1b; they gate ADK rollout |

## Recommendation

Start Phase 1b as soon as the Tech Architect signs off. That session should also cover the
two input reviews and confirm the production database question with the deploy owner. **No
further review round is needed.**
