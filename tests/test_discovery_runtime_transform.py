import json
from datetime import timedelta
from types import SimpleNamespace

import hermes_tingle_plugin_input as private_input


def test_private_discovery_transform_evaluates_and_sanitizes_before_shared_input(monkeypatch):
    calls = []
    llm = object()
    monkeypatch.setattr(private_input, "evaluate", lambda snapshot, *, llm: calls.append(("evaluate", snapshot, llm)))
    monkeypatch.setattr(private_input, "stage_local_candidates", lambda snapshot, *, llm: calls.append(("stage", snapshot, llm)))
    snapshot = {
        "due_items": [{"id": "DUE-1"}], "emails": [], "calendar_events": [], "errors": [],
        "chat_review": {"matches": [], "discovery": {"matches": [
            {"excerpt": "PRIVATE SYNTHETIC EXCERPT", "source_locator": "private-locator"}
        ]}},
    }

    result = private_input.transform_private_discovery(
        "hermes-tingle.private-discovery.v1",
        {"snapshot": snapshot, "profile_timezone": "Etc/UTC"},
        llm=llm,
    )

    assert [call[0] for call in calls] == ["evaluate", "stage"]
    assert calls[0][1] is snapshot and calls[0][2] is llm
    assert calls[1][1] is snapshot and calls[1][2] is llm
    shared = json.dumps(result)
    assert "PRIVATE SYNTHETIC EXCERPT" not in shared
    assert "private-locator" not in shared
    assert result["source_snapshot"]["due_items"] == [{"id": "DUE-1"}]
    assert "discovery" not in result["source_snapshot"]["chat_review"]


def test_real_evaluator_accepts_host_llm_and_unconfigured_route_stays_local(monkeypatch):
    import hermes_tingle_discovery_assess as assess

    monkeypatch.setattr(assess, "configured", lambda llm: False)
    monkeypatch.setattr(private_input, "evaluate", assess.evaluate)
    monkeypatch.setattr(private_input, "stage_local_candidates", lambda snapshot, *, llm=None: 0)
    snapshot = {
        "due_items": [], "emails": [], "calendar_events": [], "errors": [], "diagnostics": [],
        "chat_review": {"matches": [], "discovery": {"matches": [
            {"excerpt": "PRIVATE SYNTHETIC EXCERPT", "source_locator": "private-locator"}
        ]}},
    }

    result = private_input.transform_private_discovery(
        "hermes-tingle.private-discovery.v1",
        {"snapshot": snapshot, "profile_timezone": "Etc/UTC"},
        llm=object(),
    )

    assert snapshot["chat_review"]["discovery"]["evaluation_status"] == "not_configured"
    assert snapshot["diagnostics"] == []
    assert result == {"wakeAgent": False}


def test_runtime_route_calls_host_structured_api_with_configured_routing(monkeypatch):
    import hermes_tingle_discovery_assess as assess
    import hermes_tingle_store as store

    default = assess.DefaultRoute(
        "openai-api", "gpt-4o-mini", "https://api.openai.com/v1", "chat_completions",
    )
    pricing = assess.PricingBound(
        "synthetic-pricing", 1, 2, (store._now() + timedelta(hours=1)).isoformat()
    )
    monkeypatch.setattr(assess, "resolve_profile_default", lambda: default)
    monkeypatch.setattr(assess, "_pricing", lambda route: pricing)
    calls = []

    class HostLlm:
        def complete_structured(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                text='{"results": []}',
                usage=SimpleNamespace(input_tokens=7, output_tokens=3),
            )

    llm = HostLlm()
    route = assess.runtime_default_route(llm)
    request = assess._envelope(route, [{
        "id": "a" * 32, "excerpt": "PRIVATE SYNTHETIC EXCERPT", "clipped": False,
    }], ["synthetic approved rule"])
    assert len(request) + 1024 <= assess.MAX_INPUT_TOKENS
    before_dispatch = []
    result = route.send(
        request, timeout_seconds=20, max_response_bytes=assess.MAX_RESPONSE_BYTES,
        before_dispatch=lambda: before_dispatch.append(True),
    )

    assert before_dispatch == [True]
    assert len(calls) == 1
    call = calls[0]
    assert 0 < call["timeout"] <= 20
    assert call["max_tokens"] == assess.MAX_OUTPUT_TOKENS
    assert call["purpose"] == "private-chat-discovery"
    assert not {"single_attempt", "expected_route", "provider", "model"} & call.keys()
    assert not hasattr(default, "api_key")
    assert "PRIVATE SYNTHETIC EXCERPT" in call["input"][0]["text"]
    assert call["json_schema"] == assess.SCHEMA
    assert result.content == '{"results": []}'
    assert result.input_tokens == 7 and result.output_tokens == 3


def test_stage_passes_host_llm_through_to_private_persistence(monkeypatch):
    import hermes_tingle_discovery as discovery
    import hermes_tingle_discovery_assess as assess

    calls = []
    llm = object()
    assessment = object()
    snapshot = {"chat_review": {"discovery": {"_assessment": assessment}}}
    monkeypatch.setattr(assess, "persist", lambda got, private, *, llm, now=None: calls.append((got, llm)) or 3)

    assert discovery.stage_local_candidates(snapshot, llm=llm) == 3
    assert calls == [(assessment, llm)]


def test_private_discovery_transform_rejects_wrong_type_and_malformed_payload():
    for input_type, payload in (
        ("other.plugin.private-input", {"snapshot": {}}),
        ("hermes-tingle.private-discovery.v1", {"snapshot": []}),
    ):
        try:
            private_input.transform_private_discovery(input_type, payload, llm=SimpleNamespace())
        except ValueError:
            pass
        else:
            raise AssertionError("malformed private transform input was accepted")
