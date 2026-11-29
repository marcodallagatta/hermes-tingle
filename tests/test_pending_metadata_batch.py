"""Active pending metadata route, real host validation, synthetic CLI helper only."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import hermes_tingle_sources as src
import hermes_tingle_store as store
import hermes_constants
from delivery_fakes import bind_synthetic_email

NOW = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)


@pytest.fixture
def bound(synthetic_settings):
    bind_synthetic_email(store)
    account = 'owner@example.invalid'
    import hashlib
    binding = (account, hashlib.sha256(account.encode()).hexdigest(),
               store.source_generation('email'), hermes_constants.get_hermes_home().resolve(),
               src.load_settings())
    token = src._gmail_account.set(binding)
    try:
        yield binding
    finally:
        src._gmail_account.reset(token)


def message(mid, stamp=None, labels=None):
    return {'id': mid, 'threadId': 't' + mid, 'internalDate': stamp or str(int(NOW.timestamp() * 1000)),
            'snippet': 'synthetic', 'labelIds': labels or ['INBOX'],
            'payload': {'headers': [{'name': 'Subject', 'value': 'Synthetic'},
                                    {'name': 'From', 'value': 'Other'}]}}


def install_helper(monkeypatch, calls, *, errors=None, hook=None, dates=None, metadata_dates=None):
    """One CLI call per message; credentials stay in the workspace helper."""
    def bridge(*args, **kwargs):
        params = json.loads(args[-1])
        calls.append(params)
        if hook:
            hook(params)
        mid = params.get('id')
        if params.get('format') == 'minimal':
            return {'id': mid, 'internalDate': (dates or {}).get(mid, str(int(NOW.timestamp() * 1000)))}
        bad = errors or {}
        if mid in bad:
            kind = bad[mid]['kind']
            raise src.SourceReadError('Gmail metadata ' + kind, kind=kind)
        stamp = (metadata_dates or {}).get(mid)
        return message(mid, stamp=stamp)
    monkeypatch.setattr(src, '_gws_bridge', bridge)


def test_hundred_pending_metadata_use_one_bounded_cli_call_each(bound, monkeypatch):
    calls = []
    install_helper(monkeypatch, calls)
    rows = list(src._pending_email_metadata([f'm{i}' for i in range(100)], now=NOW))
    assert len(calls) == 100 and all(c['format'] == 'metadata' for c in calls)
    assert len(rows) == 100 and all(row['source_id'] == mid for mid, row in rows)
    assert all(c['userId'] == bound[0] for c in calls)
    assert all(row['source_version'] == bound[1] + ':' + mid for mid, row in rows)


def test_capped_dates_checked_before_any_rich_metadata(bound, monkeypatch):
    calls = []
    monkeypatch.setattr(store, 'source_lookback_cap', lambda kind: 1)
    old = str(int((NOW - timedelta(days=10)).timestamp() * 1000))
    install_helper(monkeypatch, calls, dates={'old': old})
    out = dict(src._pending_email_metadata(['old', 'new'], now=NOW))
    assert isinstance(out['old'], src.EmailOutsideScope) and out['new']['source_id'] == 'new'
    assert len([c for c in calls if c.get('format') == 'minimal']) == 2
    assert [c['id'] for c in calls if c.get('format') == 'metadata'] == ['new']


def test_revocation_during_chunk_stops_before_any_yield_or_next_chunk(bound, monkeypatch):
    calls = []
    install_helper(monkeypatch, calls,
                   hook=lambda p: store.disable_source('email') if p.get('format') == 'metadata' else None)
    with pytest.raises((src.SourceReadError, store.SourceOptInRevoked)):
        list(src._pending_email_metadata([f'm{i}' for i in range(25)], now=NOW))
    assert len(calls) == 1  # revoked on the first metadata read


def test_mixed_errors_preserve_per_id_outcomes_without_retry(bound, monkeypatch):
    calls = []
    install_helper(monkeypatch, calls, errors={
        'gone': {'kind': 'not_found'}, 'auth': {'kind': 'auth'}, 'rate': {'kind': 'rate_limit'}})
    out = dict(src._pending_email_metadata(['good', 'gone', 'auth', 'rate'], now=NOW))
    assert out['good']['source_id'] == 'good'
    assert src._is_not_found_error(out['gone'])
    assert src._classify_read_error(out['auth']) == 'auth'
    assert src._classify_read_error(out['rate']) == 'transient'
    assert len(calls) == 4


def test_preflight_changed_timestamp_refuses_content_for_staging(bound, monkeypatch):
    calls = []
    monkeypatch.setattr(store, 'source_lookback_cap', lambda kind: 1)
    install_helper(monkeypatch, calls,
                   metadata_dates={'m1': str(int(NOW.timestamp() * 1000) - 1000)})
    out = dict(src._pending_email_metadata(['m1'], now=NOW))
    assert isinstance(out['m1'], src.SourceReadError) and 'date changed' in str(out['m1'])


def test_normalized_metadata_matches_single_reader(bound, monkeypatch):
    calls = []
    install_helper(monkeypatch, calls)
    expected = [src._read_email_message(mid, now=NOW) for mid in ('m1', 'm2')]
    actual = [row for mid, row in src._pending_email_metadata(['m1', 'm2'], now=NOW)]
    assert actual == expected


def test_revocation_between_chunks_prevents_later_request(bound, monkeypatch):
    calls = []
    install_helper(monkeypatch, calls)
    rows = src._pending_email_metadata([f'm{i}' for i in range(25)], now=NOW)
    assert len([next(rows) for _ in range(20)]) == 20
    store.disable_source('email')
    with pytest.raises((src.SourceReadError, store.SourceOptInRevoked)):
        next(rows)
    assert len(calls) == 20  # no second-chunk request after revocation


def test_policy_change_during_chunk_discards_results(bound, monkeypatch):
    calls = []
    install_helper(monkeypatch, calls,
                   hook=lambda p: monkeypatch.setattr(src, 'load_settings', lambda: {})
                   if p.get('format') == 'metadata' else None)
    with pytest.raises(src.SourceReadError, match='policy changed'):
        list(src._pending_email_metadata(['m1'], now=NOW))
    assert len(calls) == 1
