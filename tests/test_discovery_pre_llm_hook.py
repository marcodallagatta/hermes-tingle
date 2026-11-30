from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import hermes_tingle_sources as sources
import hermes_tingle_plugin_input as private_input
from scripts import source_snapshot


def test_source_review_trigger_is_content_free_and_wakes_cron():
    trigger = source_snapshot.build_review_trigger()
    assert json.loads(trigger) == {"wakeAgent": True, "tingle_source_review": True}
    assert not any(token in trigger for token in ("excerpt", "snapshot", "message", "body"))


def test_private_source_review_hook_is_marker_and_cron_scoped(monkeypatch):
    marker = source_snapshot.build_review_trigger()
    calls = []
    llm = object()
    expected = '{"source_snapshot":{"chat_review":{"matches":[]}}}'
    monkeypatch.setattr(sources, "collect_snapshot", lambda **kwargs: calls.append(kwargs) or {"chat_review": {"matches": []}})
    monkeypatch.setattr(private_input, "prepare_private_discovery_review", lambda snapshot, *, profile_timezone, llm: expected)
    ctx = SimpleNamespace(llm=llm)

    assert private_input.handle_private_source_review(ctx, platform="telegram", user_message=marker) is None
    assert private_input.handle_private_source_review(ctx, platform="cron", user_message='{"other":true}') is None
    assert calls == []

    result = private_input.handle_private_source_review(ctx, platform="cron", user_message=marker)
    assert result == {"context": expected}
    assert calls == [{"now": calls[0]["now"], "discovery_enabled": True}]
    assert calls[0]["now"].tzinfo is not None


def test_private_review_hook_requires_a_standalone_trigger_object(monkeypatch):
    calls = []
    marker = source_snapshot.build_review_trigger()
    monkeypatch.setattr(sources, "collect_snapshot", lambda **kwargs: calls.append(kwargs) or {})
    monkeypatch.setattr(private_input, "prepare_private_discovery_review", lambda *args, **kwargs: "{}")
    ctx = SimpleNamespace(llm=object())

    assert private_input.handle_private_source_review(
        ctx, platform="cron", user_message=f"prefix {marker} suffix",
    ) is None
    assert calls == []

    spaced_marker = json.dumps({"wakeAgent": True, "tingle_source_review": True})
    assert private_input.handle_private_source_review(
        ctx, platform="cron", user_message=spaced_marker,
    ) == {"context": "{}"}
    assert len(calls) == 1


def _cron_script_block(body, heading="Script Output"):
    return (f"## {heading}\nThe following data was collected by a pre-run script. "
            f"Use it as context for your analysis.\n\n```\n{body}\n```\n\n")


def test_private_review_hook_accepts_exact_cron_script_output(monkeypatch):
    marker = source_snapshot.build_review_trigger()
    message = "Scheduled task context\n\n" + _cron_script_block(marker) + "Review the JSON payload."
    calls = []
    monkeypatch.setattr(sources, "collect_snapshot", lambda **kwargs: calls.append(kwargs) or {})
    monkeypatch.setattr(private_input, "prepare_private_discovery_review", lambda *args, **kwargs: "{}")
    result = private_input.handle_private_source_review(
        SimpleNamespace(llm=object()), platform="cron", user_message=message,
    )
    assert result == {"context": "{}"}
    assert len(calls) == 1 and calls[0]["discovery_enabled"] is True


@pytest.mark.parametrize("message", [
    "ordinary text {marker}",
    "```\n{marker}\n```",
    _cron_script_block("prefix {marker} suffix"),
    _cron_script_block('{"wakeAgent":true,"tingle_source_review":true,"extra":true}'),
    _cron_script_block('{"wakeAgent":false,"tingle_source_review":true}'),
    _cron_script_block('{"wakeAgent":1,"tingle_source_review":true}'),
    _cron_script_block("[{marker}]"),
    _cron_script_block("{marker}\n{marker}"),
    _cron_script_block("{marker}", heading="Script Error"),
    _cron_script_block("{marker}", heading="Run Context"),
    _cron_script_block('{"other":true}') + "Review this example: {marker}",
    _cron_script_block("{marker}") + _cron_script_block("{marker}"),
    _cron_script_block("{marker}").replace("\n```\n\n", "\n"),
])
def test_private_review_hook_rejects_nonexact_wrapped_marker(monkeypatch, message):
    message = message.replace("{marker}", source_snapshot.build_review_trigger())
    calls = []
    monkeypatch.setattr(sources, "collect_snapshot", lambda **kwargs: calls.append(kwargs) or {})
    monkeypatch.setattr(private_input, "prepare_private_discovery_review", lambda *args, **kwargs: "{}")
    assert private_input.handle_private_source_review(
        SimpleNamespace(llm=object()), platform="cron", user_message=message,
    ) is None
    assert calls == []


@pytest.mark.parametrize("heading,intro", [
    ("Script Error", "The data-collection script failed. Report this to the user."),
    ("Output from job 'abcdef'", "The following is the most recent output from a preceding cron job. Use it as context for your analysis."),
])
def test_nested_script_output_does_not_authorize_collection(monkeypatch, heading, intro):
    nested = _cron_script_block(source_snapshot.build_review_trigger())
    message = f"## {heading}\n{intro}\n\n```\n{nested}\n```\n\nReview the JSON payload."
    calls = []
    monkeypatch.setattr(sources, "collect_snapshot", lambda **kwargs: calls.append(kwargs) or {})
    monkeypatch.setattr(private_input, "prepare_private_discovery_review", lambda *args, **kwargs: "{}")
    assert private_input.handle_private_source_review(
        SimpleNamespace(llm=object()), platform="cron", user_message=message,
    ) is None
    assert calls == []


@pytest.mark.parametrize("platform", ["telegram", "", None, "webhook"])
def test_wrapped_marker_does_not_authorize_noncron_collection(monkeypatch, platform):
    calls = []
    message = _cron_script_block(source_snapshot.build_review_trigger())
    monkeypatch.setattr(sources, "collect_snapshot", lambda **kwargs: calls.append(kwargs) or {})
    assert private_input.handle_private_source_review(
        SimpleNamespace(llm=object()), platform=platform, user_message=message,
    ) is None
    assert calls == []
