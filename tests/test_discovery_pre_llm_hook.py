from __future__ import annotations

import json
from types import SimpleNamespace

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
