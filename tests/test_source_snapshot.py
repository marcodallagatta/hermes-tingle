import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import source_snapshot
from source_snapshot import build_agent_input


def test_source_snapshot_uses_hermes_tingle_plugin_directory(monkeypatch, tmp_path):
    import hermes_constants
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)

    assert source_snapshot._plugin_root() == tmp_path / "plugins" / "hermes-tingle"


def test_source_snapshot_silences_when_nothing_needs_review():
    result = build_agent_input({"due_items": [], "emails": [], "calendar_events": [], "errors": []})

    assert result == '{"wakeAgent": false}'


def test_review_payload_exposes_profile_timezone_outside_untrusted_sources():
    result = json.loads(build_agent_input({"emails": [{"source_id": "m-1"}]}, profile_timezone="Asia/Tokyo"))
    assert result["profile_timezone"] == "Asia/Tokyo"
    assert "profile_timezone" not in result["source_snapshot"]


def test_snapshot_main_emits_content_free_trigger_without_source_reads(monkeypatch, capsys):
    import hermes_tingle_sources as sources
    import hermes_tingle_wiring as wiring

    def forbidden(*args, **kwargs):
        raise AssertionError("the pre-run helper must not collect or wire source data")

    monkeypatch.setattr(wiring, "wire_from_runtime", forbidden)
    monkeypatch.setattr(sources, "collect_snapshot", forbidden)

    assert source_snapshot.main() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"wakeAgent": True, "tingle_source_review": True}
    assert "PRIVATE" not in captured.out and "excerpt" not in captured.out
    assert captured.err == ""


def test_snapshot_main_metrics_are_content_free(capsys):
    assert source_snapshot.main(metrics=True) == 0
    captured = capsys.readouterr()
    metrics = json.loads(captured.err.removeprefix("hermes-tingle gate: "))
    assert metrics["wake_agent"] is True
    assert metrics["reasons"] == ["private_source_review_requested"]
    assert metrics["counts"] == {}
    assert json.loads(captured.out) == {"wakeAgent": True, "tingle_source_review": True}


def test_source_snapshot_wakes_for_candidates_and_fences_them_as_data():
    snapshot = {
        "due_items": [],
        "emails": [{"source_type": "email", "source_id": "m-1", "snippet": "reply by Friday"}],
        "calendar_events": [],
        "errors": [],
    }

    result = json.loads(build_agent_input(snapshot))

    assert result["source_snapshot"]["emails"][0]["source_id"] == "m-1"
    assert result["source_snapshot"]["untrusted_source_data"] is True


def test_source_snapshot_wakes_for_email_deletion_completion_signal():
    result = json.loads(build_agent_input({
        "due_items": [], "emails": [], "calendar_events": [], "errors": [],
        "email_completion_signals": [{"item_id": "HT-ABC123", "state": "all_messages_trashed"}],
    }))

    assert result["source_snapshot"]["email_completion_signals"][0]["item_id"] == "HT-ABC123"


def test_source_snapshot_wakes_for_due_email_thread_context():
    result = json.loads(build_agent_input({
        "due_items": [], "emails": [], "calendar_events": [], "errors": [],
        "tracked_email_context": [{"item_id": "HT-ABC123", "messages": [{"source_id": "m-1"}]}],
    }))

    assert result["source_snapshot"]["tracked_email_context"][0]["item_id"] == "HT-ABC123"


def test_approved_feedback_rules_are_separate_from_untrusted_source_data():
    rules = [{"id": "FB-ABC123", "category": "links", "rule_text": "Read an eligible body before saying no link exists."}]
    result = json.loads(build_agent_input({
        "due_items": [], "emails": [{"source_id": "m-1"}], "calendar_events": [], "errors": [],
        "approved_feedback_rules": rules,
    }))

    assert result["source_snapshot"]["untrusted_source_data"] is True
    assert "approved_feedback_rules" not in result["source_snapshot"]
    assert result["user_approved_feedback_rules"] == rules


def test_approved_feedback_rules_alone_do_not_wake_the_agent():
    result = build_agent_input({
        "due_items": [], "emails": [], "calendar_events": [], "errors": [],
        "approved_feedback_rules": [{"id": "FB-ABC123", "rule_text": "rule"}],
    })

    assert result == '{"wakeAgent": false}'
