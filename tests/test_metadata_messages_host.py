"""Metadata reads go through the google-workspace CLI helper, one message at a time."""
import json

import pytest

import hermes_tingle_sources as src


def synthetic_message(mid='m1'):
    return {'id': mid, 'threadId': 't1', 'internalDate': '1763300000000',
            'labelIds': ['INBOX'], 'snippet': 'synthetic',
            'payload': {'headers': [{'name': 'Subject', 'value': 'Synthetic'}]}}


def test_metadata_reads_each_message_through_cli_helper(monkeypatch):
    calls = []

    def bridge(*args, **kwargs):
        calls.append(args)
        return synthetic_message(args[-1] and json.loads(args[-1])['id'])

    monkeypatch.setattr(src, '_gws_bridge', bridge)
    monkeypatch.setattr(src, '_run_json', lambda *a, **k: pytest.fail('no direct helper'))

    out = src._metadata_messages('owner@example.invalid', ['m1', 'm2'], 'standing',
                                 check=lambda: None)

    assert list(out) == ['m1', 'm2']
    assert [json.loads(args[-1])['id'] for args in calls] == ['m1', 'm2']
    assert all(args[:4] == ('gmail', 'users', 'messages', 'get') for args in calls)
    assert all(json.loads(args[-1])['userId'] == 'owner@example.invalid' for args in calls)
    assert all(json.loads(args[-1])['format'] == 'metadata' for args in calls)


def test_metadata_timeout_is_passed_to_cli_helper(monkeypatch):
    seen = {}

    def bridge(*args, **kwargs):
        seen.update(kwargs)
        return synthetic_message(json.loads(args[-1])['id'])

    monkeypatch.setattr(src, '_gws_bridge', bridge)

    src._metadata_messages('owner@example.invalid', ['m1'], 'standing',
                           check=lambda: None, timeout=7)

    assert seen.get('timeout') == 7


def test_authority_is_rechecked_around_every_message(monkeypatch):
    checks = []
    def bridge(*args, **kwargs):
        return synthetic_message(json.loads(args[-1])['id'])
    monkeypatch.setattr(src, '_gws_bridge', bridge)

    src._metadata_messages('owner@example.invalid', ['m1', 'm2'], 'standing',
                           check=lambda: checks.append(1))

    assert len(checks) == 4


def test_revocation_after_read_discards_output(monkeypatch):
    state = []

    def check():
        if state:
            raise src.SourceReadError('consent changed')

    def bridge(*args, **kwargs):
        state.append(1)
        return synthetic_message()

    monkeypatch.setattr(src, '_gws_bridge', bridge)

    with pytest.raises(src.SourceReadError, match='consent changed'):
        src._metadata_messages('owner@example.invalid', ['m1'], 'standing', check=check)


def test_per_message_failure_is_typed_and_never_retried(monkeypatch):
    calls = []

    def bridge(*args, **kwargs):
        calls.append(args)
        raise src.SourceReadError('authorization could not be verified', kind='auth')

    monkeypatch.setattr(src, '_gws_bridge', bridge)

    out = src._metadata_messages('owner@example.invalid', ['m1'], 'standing',
                                 check=lambda: None)

    assert len(calls) == 1
    assert isinstance(out['m1'], src.SourceReadError)
    assert src._classify_read_error(out['m1']) == 'auth'


@pytest.mark.parametrize('mutate', [
    lambda item: item.update(id='other'),
    lambda item: item.update(threadId='../bad'),
    lambda item: item.update(internalDate='untrustworthy'),
    lambda item: item.update(body='not allowed'),
    lambda item: item['payload'].update(body='not allowed'),
    lambda item: item['payload']['headers'].append({'name': 'Unexpected', 'value': 'x'}),
    lambda item: item.update(labelIds='INBOX'),
])
def test_corrupt_message_fields_fail_closed(monkeypatch, mutate):
    item = synthetic_message()
    mutate(item)
    monkeypatch.setattr(src, '_gws_bridge', lambda *a, **k: item)

    with pytest.raises(src.SourceReadError):
        src._metadata_messages('owner@example.invalid', ['m1'], 'standing',
                               check=lambda: None)


@pytest.mark.parametrize('ids', [[], ['a'] * 2, ['../x'], ['x y'],
                                 [f'm{i}' for i in range(21)]])
def test_bad_request_is_rejected_before_any_cli_call(monkeypatch, ids):
    monkeypatch.setattr(src, '_gws_bridge',
                        lambda *a, **k: pytest.fail('no CLI call'))

    with pytest.raises(src.SourceReadError):
        src._metadata_messages('owner@example.invalid', ids, 'standing', check=lambda: None)
