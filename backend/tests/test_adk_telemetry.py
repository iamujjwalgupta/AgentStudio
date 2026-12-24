"""ADK makes OpenTelemetry spans of its own. Langfuse collects any library's model spans once its
keys are set, so none of them may hold what was said (app/adk/__init__.py)."""

import os

import pytest

import app.adk  # noqa: F401


def test_adks_own_spans_hold_no_content():
    pytest.importorskip("google.adk")
    from google.adk.telemetry import context

    assert os.environ["ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"] == "false"
    assert context._read_add_content_to_legacy_spans() is False
    assert context._read_content_capturing_mode() is context.ContentCapturingMode.NO_CONTENT
