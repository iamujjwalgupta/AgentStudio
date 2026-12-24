"""Agents on Google's Agent Development Kit (ADK), behind the platform's own model, tool
and record layers (docs/adr/ADR-002-adk-integration-boundary.md).

Only this package imports google.adk; ADK runs only where ADK_RUNTIME_ENABLED is on
(app/engine/runtime_choice.py). See README.md here.

    llm.py       PlatformLlm: ADK's model calls go through app.llm.step.model_step
    tools.py     PlatformTool: the granted actions, run by app.tools.registry
    project.py   ADK events -> run_steps rows (the only writer of an ADK run's steps)
    compile.py   a published spec -> an ADK LlmAgent
    sessions.py  PlatformSessionService: ADK sessions in the platform's Postgres
    actions.py   actions carried out through the shared action layer (app/engine/actions.py)
    runtime.py   execute/resume: drives a claimed run from its stored session, with classic's
                 end-of-turn checks, lease, cancel and recovery
"""

import os

# ADK makes OpenTelemetry spans of its own and by default puts whole prompts, replies and tool
# arguments in them. Whatever collects spans in this process (Langfuse does, once its keys are set)
# would send those out, past the workspace's masking. The platform's own traces
# (app/observability/otel.py) say what is needed, without content. Read by ADK at each call.
os.environ["ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"] = "false"
os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "NO_CONTENT"
