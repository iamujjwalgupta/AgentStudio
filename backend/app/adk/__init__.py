"""Agents on Google's Agent Development Kit (ADK), behind the platform's own model, tool
and record layers (docs/adr/ADR-002-adk-integration-boundary.md).

Proven in Phase 0, not yet production code (docs/adr/evidence/spike-code-triage.md). Only
this package imports google.adk; ADK runs only where ADK_RUNTIME_ENABLED is on
(app/engine/runtime_choice.py). See README.md here.

    llm.py       PlatformLlm: ADK's model calls go through app.llm.step.model_step
    tools.py     PlatformTool: the granted actions, run by app.tools.registry
    project.py   ADK events -> run_steps rows (the only writer of an ADK run's steps)
    compile.py   a published spec -> an ADK LlmAgent
    sessions.py  PlatformSessionService: ADK sessions in the platform's Postgres
    actions.py   approved actions carried out at most once (the action log, ADR-006)
    runtime.py   execute/resume/recover: drives a run, with classic's end-of-turn checks
"""
