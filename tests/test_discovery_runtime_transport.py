"""Default route/transport tests are synthetic: never contact a model."""
import json

import pytest

import hermes_tingle_discovery as discovery
import hermes_tingle_discovery_assess as assess
import hermes_tingle_store as store
from test_chat_discovery import discovery_env
from test_discovery_assess import snapshot_for, counts, evaluation_env, set_provider


from hermes_tingle_config import private_chat_evaluation_policy


class HostLlm:
    def __init__(self, *, text='{"results": []}', failure=None):
        self.calls = []
        self.text = text
        self.failure = failure

    def complete_structured(self, **kwargs):
        self.calls.append(kwargs)
        if self.failure:
            raise self.failure
        from types import SimpleNamespace
        return SimpleNamespace(text=self.text, usage=SimpleNamespace(input_tokens=10, output_tokens=2))


@pytest.mark.parametrize('limit,valid', [(5_000_000, True), (5_000_001, False), (True, False)])
def test_runtime_default_policy_has_five_euro_ceiling(limit, valid):
    policy = {'enabled': True, 'consent': 'owner-dm-excerpts-v1', 'approved_by': 'telegram:42',
              'route': 'runtime-default', 'monthly_limit_microeur': limit}
    settings = {'owner_principals': ['telegram:42'], 'private_chat_evaluation': policy}
    assert (private_chat_evaluation_policy(settings) == policy) is valid


@pytest.mark.parametrize('state', ['absent', 'unverified'])
def test_unconfigured_evaluator_preserves_conservative_local_discovery(discovery_env, monkeypatch, state):
    if state == 'unverified':
        import hermes_constants
        path = hermes_constants.get_hermes_home() / 'hermes-tingle.json'
        settings = json.loads(path.read_text())
        settings['private_chat_evaluation'] = {
            'enabled': True, 'consent': 'owner-dm-excerpts-v1', 'approved_by': 'telegram:42',
            'route': 'runtime-default', 'monthly_limit_microeur': 5_000_000,
        }
        path.write_text(json.dumps(settings))
    snapshot = snapshot_for(['I will send the signed form next week.',
                             'The signed form still needs sending',
                             'I will not send the form',
                             'She said "I will send the form"'])
    assess.evaluate(snapshot)
    assert discovery.stage_local_candidates(snapshot) == 1
    assert snapshot['chat_review']['discovery']['evaluation_status'] == 'not_configured'
    assert counts()['discovery_evaluation_reservations'] == 0
    assert store.list_items() == []


def test_attempt_failure_never_reenters_local_cue_path(evaluation_env, monkeypatch):
    calls = []
    def fail(*a, **kw):
        calls.append(1)
        raise TimeoutError('private provider content')
    set_provider(evaluation_env, monkeypatch, fail)
    snapshot = snapshot_for(['I will send the signed form next week.'])
    assess.evaluate(snapshot)
    assert snapshot['chat_review']['discovery']['evaluation_status'] == 'failed'
    assert discovery.stage_local_candidates(snapshot) == 0
    assert len(calls) == 1


def install_core(monkeypatch, config, *, detected='detected-provider', default='detected-model'):
    """Model only Hermes's read-only routing seams, never load live config/auth."""
    import sys
    from types import ModuleType
    from contextlib import nullcontext
    values = {
        'hermes_cli.config': {'load_config_readonly': lambda: config},
        'hermes_cli.auth': {'resolve_provider': lambda requested=None: detected},
        'hermes_cli.models': {'get_default_model_for_provider': lambda provider: default},
        'hermes_cli.providers': {'get_provider': lambda *a, **kw: type('P', (), {'base_url': 'https://api.example.invalid/v1'})(),
                                 'determine_api_mode': lambda provider, base, model: 'chat_completions'},
        'hermes_cli.model_switch': {'resolve_startup_model_route': lambda *a, **kw: None},
        'hermes_cli.runtime_provider_custom': {'named_custom_provider_config_path': lambda provider, config: None},
    }
    for name, attrs in values.items():
        mod = ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)


@pytest.mark.parametrize('model,provider,expected', [
    ('profile-model', 'profile-provider', ('profile-provider', 'profile-model')),
    ('profile-model', '', ('detected-provider', 'profile-model')),
    ('', 'profile-provider', ('profile-provider', 'detected-model')),
])
def test_default_resolves_this_profiles_model_and_provider(monkeypatch, model, provider, expected):
    config = {'model': {'default': model, 'provider': provider, 'base_url': 'https://api.example.invalid/v1'}}
    install_core(monkeypatch, config)
    route = assess.resolve_profile_default()
    assert (route.provider, route.model) == expected
    assert route.base_url == 'https://api.example.invalid/v1'
    config['model']['default'] = 'second-profile-model'
    assert assess.resolve_profile_default().model == 'second-profile-model'


def test_runtime_default_unknown_price_is_not_a_route(monkeypatch):
    install_core(monkeypatch, {'model': {'default': 'unknown-model', 'provider': 'own-provider'}})
    settings = {'owner_principals': ['telegram:42'], 'private_chat_evaluation': {
        'enabled': True, 'consent': 'owner-dm-excerpts-v1', 'approved_by': 'telegram:42',
        'route': 'runtime-default', 'monthly_limit_microeur': 5_000_000}}
    with pytest.raises(ValueError, match='disabled'):
        assess._route(settings)


def test_profile_route_constructs_concrete_transport_only_with_verified_bounds(monkeypatch):
    from datetime import timedelta
    install_core(monkeypatch, {'model': {'default': 'own-model', 'provider': 'own-provider',
                                        'base_url': 'https://api.example.invalid/v1'}})
    default = assess.resolve_profile_default()
    bound = assess.PricingBound('synthetic-reviewed-v1', 1, 2,
                               (store._now() + timedelta(days=1)).isoformat())
    monkeypatch.setattr(assess, '_pricing', lambda route: bound)
    route = assess.runtime_default_route(llm=HostLlm())
    assert route.model == 'own-model' and route.route == 'runtime-default'
    assert route.input_microeur_per_token == 1 and route.output_microeur_per_token == 2
    assert callable(route.send) and route.identity


@pytest.mark.parametrize('fault', [None, 'provider_error', 'oversized'])
def test_runtime_route_uses_single_bounded_tool_free_host_call(monkeypatch, fault):
    from datetime import timedelta
    install_core(monkeypatch, {'model': {'default': 'own-model', 'provider': 'own-provider',
                                        'base_url': 'https://api.example.invalid/v1'}})
    bound = assess.PricingBound('synthetic-reviewed-v1', 1, 2,
                               (store._now() + timedelta(days=1)).isoformat())
    monkeypatch.setattr(assess, '_pricing', lambda route: bound)
    text = 'x' * (assess.MAX_RESPONSE_BYTES + 1) if fault == 'oversized' else '{"results": []}'
    llm = HostLlm(text=text, failure=RuntimeError('PRIVATE EXCERPT') if fault == 'provider_error' else None)
    route = assess.runtime_default_route(llm=llm)
    request = assess._envelope(route, [{'id': 'a' * 32, 'excerpt': 'PRIVATE EXCERPT', 'clipped': False}], [])
    if fault is not None:
        with pytest.raises(ValueError, match='Private transport unavailable'):
            route.send(request, timeout_seconds=30, max_response_bytes=assess.MAX_RESPONSE_BYTES)
    else:
        assert route.send(request, timeout_seconds=30, max_response_bytes=assess.MAX_RESPONSE_BYTES).content == '{"results": []}'
    assert len(llm.calls) == 1
    call = llm.calls[0]
    assert call['max_tokens'] == assess.MAX_OUTPUT_TOKENS
    assert call['timeout'] <= 30 and call['purpose'] == 'private-chat-discovery'
    assert not {'single_attempt', 'expected_route', 'provider', 'model', 'api_key', 'apiKey'} & call.keys()


def test_legacy_cues_not_starved_by_broad_unevaluated_text_or_seen_cues(discovery_env):
    from test_chat_discovery import wire, message
    now = store._now()
    texts = ['Informational text ' + str(i) for i in range(60)] + ['I will send the signed form next week']
    messages = [message(text, now=now) for text in texts]
    wire(messages)
    import hermes_tingle_sources as sources
    snapshot = {'chat_review': sources._collect_chat_matches(now=now, discovery_enabled=True)}
    assess.evaluate(snapshot)
    assert discovery.stage_local_candidates(snapshot) == 1
    wire(messages + [message('I will arrange a synthetic meeting', now=now)])
    again = {'chat_review': sources._collect_chat_matches(now=now, discovery_enabled=True)}
    assess.evaluate(again)
    assert discovery.stage_local_candidates(again) == 1
    assert counts()['hermes_tingle_chat_discovery_candidates'] == 2


@pytest.mark.parametrize('when', ['dispatch', 'persist'])
def test_resolved_route_change_revokes_assessment(evaluation_env, monkeypatch, when):
    from dataclasses import replace
    snapshot = snapshot_for(['I will send the signed form next week'])
    old = assess.VERIFIED_ROUTES['synthetic-fixed']
    def change():
        monkeypatch.setitem(assess.VERIFIED_ROUTES, old.route, replace(old, identity='changed-profile-route'))
    if when == 'dispatch':
        reserve = assess._reserve
        def wrapped(*a, **kw):
            result = reserve(*a, **kw)
            change()
            return result
        monkeypatch.setattr(assess, '_reserve', wrapped)
    assess.evaluate(snapshot)
    if when == 'persist': change()
    try: discovery.stage_local_candidates(snapshot)
    except ValueError: pass
    assert counts()['hermes_tingle_chat_discovery_candidates'] == 0


def test_host_facade_runs_after_dispatch_revalidation_in_profile_context(monkeypatch):
    import contextvars
    from datetime import timedelta
    profile = contextvars.ContextVar('synthetic_profile', default='WRONG')
    token = profile.set('own-profile')
    try:
        install_core(monkeypatch, {'model': {'default': 'own-model', 'provider': 'own-provider',
                                            'base_url': 'https://api.example.invalid/v1'}})
        default = assess.resolve_profile_default()
        monkeypatch.setattr(assess, '_pricing', lambda route:
            assess.PricingBound('synthetic-v1', 1, 2, 'synthetic-stable'))
        events = []
        class ContextHost(HostLlm):
            def complete_structured(self, **kwargs):
                events.append(('host-call', profile.get()))
                return super().complete_structured(**kwargs)
        llm = ContextHost()
        route = assess.runtime_default_route(llm=llm)
        request = assess._envelope(route, [{'id': 'a'*32, 'excerpt': 'PRIVATE', 'clipped': False}], [])
        result = route.send(request, timeout_seconds=30, max_response_bytes=32768,
                            before_dispatch=lambda: events.append(('revalidate', profile.get())))
        assert result.content == '{"results": []}'
        assert events == [('revalidate', 'own-profile'), ('host-call', 'own-profile')]
    finally:
        profile.reset(token)


def test_evaluate_supplies_last_dispatch_revalidation_after_transport_setup(evaluation_env, monkeypatch):
    from dataclasses import replace
    _, calls, policy_path = evaluation_env
    policy = json.loads(policy_path.read_text())
    value = policy['private_chat_evaluation']
    value.update(route='runtime-default')
    value.pop('model')
    value.pop('pricing_revision')
    policy_path.write_text(json.dumps(policy))
    old = assess.VERIFIED_ROUTES['synthetic-fixed']
    callbacks = []
    def send(request, *, before_dispatch=None, **kw):
        callbacks.append(callable(before_dispatch))
        assert callable(before_dispatch)
        store.exclude_chat('telegram:42', excluded_by='synthetic revocation after auth')
        before_dispatch()
        calls.append('NETWORK SENT')
        return '{}'
    monkeypatch.setattr(assess, 'runtime_default_route', lambda llm=None: replace(old, route='runtime-default', send=send))
    snapshot = snapshot_for(['I will send the signed form next week'])
    assess.evaluate(snapshot, llm=HostLlm())
    assert calls == [] and callbacks == [True]
    assert snapshot['chat_review']['discovery']['evaluation_status'] == 'failed'
    assert discovery.stage_local_candidates(snapshot) == 0


def test_host_call_receives_absolute_deadline_bound(monkeypatch):
    from datetime import timedelta
    install_core(monkeypatch, {'model': {'default': 'own-model', 'provider': 'own-provider',
                                        'base_url': 'https://api.example.invalid/v1'}})
    monkeypatch.setattr(assess, '_pricing', lambda route:
        assess.PricingBound('synthetic-v1', 1, 2, 'synthetic-stable'))
    llm = HostLlm()
    route = assess.runtime_default_route(llm=llm)
    request = assess._envelope(route, [{'id': 'a' * 32, 'excerpt': 'PRIVATE', 'clipped': False}], [])
    route.send(request, timeout_seconds=0.05, max_response_bytes=32768)
    assert len(llm.calls) == 1
    assert 0 < llm.calls[0]['timeout'] <= 0.05
