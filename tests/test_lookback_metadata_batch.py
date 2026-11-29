"""Look-back metadata reads through the workspace CLI, one message at a time."""
import json
from datetime import timedelta

import pytest

import hermes_tingle_lookback as lb
import hermes_tingle_sources as src
from test_lookback import env, run


def metadata_message(mid, stamp):
    return {'id': mid, 'threadId': 't' + mid, 'internalDate': stamp,
            'labelIds': ['INBOX'], 'snippet': 'synthetic',
            'payload': {'headers': [{'name': 'Subject', 'value': 'Synthetic'},
                                    {'name': 'List-Id', 'value': 'synthetic-list'}]}}


def test_hundred_lookback_metadata_use_one_cli_call_each(env, monkeypatch):
    old_bridge = src._gws_bridge
    ids = [f'm{i}' for i in range(100)]
    calls = []

    def bridge(*args, **kwargs):
        params = json.loads(args[-1])
        if args[3] == 'list':
            return {'messages': [{'id': mid} for mid in ids]}
        if params.get('format') == 'minimal':
            return {'id': params['id'], 'internalDate': env[4]}
        if params.get('format') == 'metadata':
            calls.append(params['id'])
            return metadata_message(params['id'], env[4])
        return old_bridge(*args)

    monkeypatch.setattr(src, '_gws_bridge', bridge)
    scan, candidate = run(env)
    assert scan['checked'] == scan['staged'] == 100
    assert calls == ids
    assert not any(p.get('format') == 'full' for _, p in env[2])


def test_metadata_provider_cap_reserves_before_unknown_attempt(monkeypatch):
    monkeypatch.setattr(lb, 'authorize_scan', lambda *a, **k: None)
    monkeypatch.setattr(src, '_metadata_messages',
                        lambda *a, **kw: (_ for _ in ()).throw(src.SourceReadError('timeout')))
    token = lb._read_budget.set({'deadline': lb.now() + timedelta(seconds=120),
                                 'calls': 248, 'inner_calls': 5})
    try:
        with pytest.raises(src.SourceReadError):
            list(lb.provider_metadata(None, 'scan', None, None, ['m1', 'm2']))
        assert lb._read_budget.get()['calls'] == 250
        assert lb._read_budget.get()['inner_calls'] == 7
    finally:
        lb._read_budget.reset(token)


def test_metadata_provider_budget_stops_before_helper(monkeypatch):
    monkeypatch.setattr(lb, 'authorize_scan', lambda *a, **k: None)
    monkeypatch.setattr(src, '_metadata_messages',
                        lambda *a, **kw: pytest.fail('no helper allowed'))
    token = lb._read_budget.set({'deadline': lb.now() + timedelta(seconds=120),
                                 'calls': 250, 'inner_calls': 5})
    try:
        with pytest.raises(src.SourceReadError, match='budget'):
            list(lb.provider_metadata(None, 'scan', None, None, ['m1']))
        assert lb._read_budget.get()['inner_calls'] == 5
    finally:
        lb._read_budget.reset(token)


def test_revocation_during_metadata_cannot_stage_or_read_bodies(env, monkeypatch):
    import hermes_tingle_store as store
    import hermes_tingle as plugin
    old_bridge = src._gws_bridge
    seen = []

    def bridge(*args, **kwargs):
        params = json.loads(args[-1])
        if params.get('format') == 'metadata':
            seen.append(params['id'])
            store.disable_source('email')
        return old_bridge(*args)

    monkeypatch.setattr(src, '_gws_bridge', bridge)
    text = plugin.handle_command(env[1], 'lookback start 7', source=env[0])
    assert 'consent changed' in text
    conn = lb.connect()
    candidate = conn.execute('SELECT * FROM candidates').fetchone()
    conn.close()
    assert seen == ['m1'] and candidate is None
    assert not any(p.get('format') == 'full' for _, p in env[2])
