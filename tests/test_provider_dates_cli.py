"""Date eligibility reads use the workspace CLI one message at a time."""
import json
from datetime import timedelta

import pytest

import hermes_tingle_lookback as lb
import hermes_tingle_sources as sources


@pytest.fixture(autouse=True)
def no_authority(monkeypatch):
    monkeypatch.setattr(lb, 'authorize_scan', lambda *a, **k: None)


def test_dates_use_per_message_cli_and_report_unverified(monkeypatch):
    calls = []

    def bridge(*args, **kwargs):
        params = json.loads(args[-1])
        calls.append(params)
        if params['id'] == 'm2':
            raise sources.SourceReadError('transient failure', kind='transient')
        return {'id': params['id'], 'internalDate': '1763300000000'}

    monkeypatch.setattr(sources, '_gws_bridge', bridge)
    monkeypatch.setattr(sources, '_run_json',
                        lambda *a, **k: pytest.fail('no batch helper'))

    stamps, gaps = lb.provider_dates(None, 'LB-FAKE', None, None,
                                     ['m1', 'm2', 'm3'])

    assert stamps == {'m1': '1763300000000', 'm3': '1763300000000'}
    assert len(gaps) == 1 and '1/3' in gaps[0]
    assert [params['id'] for params in calls] == ['m1', 'm2', 'm3']
    assert all(params['format'] == 'minimal' and params['fields'] == 'id,internalDate'
               for params in calls)


def test_mismatched_date_identity_fails_closed(monkeypatch):
    monkeypatch.setattr(sources, '_gws_bridge',
                        lambda *a, **k: {'id': 'other', 'internalDate': '1763300000000'})

    with pytest.raises(sources.SourceReadError):
        lb.provider_dates(None, 'LB-FAKE', None, None, ['m1'])


def test_budget_charges_every_message(monkeypatch):
    monkeypatch.setattr(sources, '_gws_bridge',
                        lambda *a, **k: {'id': json.loads(a[-1])['id'],
                                         'internalDate': '1763300000000'})
    token = lb._read_budget.set({'deadline': lb.now() + timedelta(seconds=120),
                                 'calls': 5})
    try:
        stamps, gaps = lb.provider_dates(None, 'LB-FAKE', None, None,
                                         ['m1', 'm2', 'm3'])
        assert len(stamps) == 3 and not gaps
        assert lb._read_budget.get()['calls'] == 8
    finally:
        lb._read_budget.reset(token)


def test_budget_exhaustion_skips_chunk(monkeypatch):
    monkeypatch.setattr(sources, '_gws_bridge',
                        lambda *a, **k: pytest.fail('no read after budget exhaustion'))
    token = lb._read_budget.set({'deadline': lb.now() + timedelta(seconds=120),
                                 'calls': 250})
    try:
        stamps, gaps = lb.provider_dates(None, 'LB-FAKE', None, None, ['m1'])
        assert not stamps and gaps
        assert lb._read_budget.get()['calls'] == 250
    finally:
        lb._read_budget.reset(token)
