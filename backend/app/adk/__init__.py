"""Phase 0, Spike 1: agents run on Google's Agent Development Kit (ADK) behind the
platform's own model, tool and record layers (docs/adr/ADR-002-adk-integration-boundary.md).

Spike code, not production code (docs/adr/phase-0-plan.md §5). Only this package imports
google.adk, and only when a run's spec says `runtime: "adk"`; the app's own environment does
not install it. Run the API for ADK runs from the spike environment (see README.md here).

    llm.py       PlatformLlm: ADK's model calls go through app.llm.step.model_step
    tools.py     PlatformTool: the granted actions, run by app.tools.registry
    project.py   ADK events -> run_steps rows (the only writer of an ADK run's steps)
    compile.py   a published spec -> an ADK LlmAgent
    runtime.py   execute(): drives a run, with classic's end-of-turn checks between turns
"""
