from providers.selection import select_transport


CONFIG = {"providers": {"openai": {"transports": {
    "api": {"enabled": True, "default_model": "gpt-6-luna"},
    "cli": {"enabled": True, "default_model": "gpt-6-luna"},
}}}}


def _select(mode="auto", **updates):
    values = {"api_credentials_available": False, "api_execution_authorized": False,
              "cli_available": True, "cli_authenticated": True,
              "cli_execution_authorized": True}
    values.update(updates)
    return select_transport(CONFIG, mode=mode, provider="openai", **values)


def test_auto_uses_api_only_when_credentials_and_runtime_authorization_exist():
    result = _select(api_credentials_available=True, api_execution_authorized=True)
    assert (result.status, result.transport, result.fallback_reason) == ("selected", "api", None)


def test_auto_falls_back_to_authenticated_cli_before_dispatch():
    result = _select()
    assert (result.status, result.provider, result.transport, result.fallback_reason) == (
        "selected", "openai", "cli", "api_credentials_unavailable")


def test_api_only_rejects_unavailable_configuration():
    result = _select("api_only")
    assert (result.status, result.transport, result.fallback_reason) == (
        "blocked", "api", "api_credentials_unavailable")


def test_cli_only_never_selects_api():
    result = _select("cli_only", api_credentials_available=True, api_execution_authorized=True)
    assert (result.status, result.transport, result.fallback_reason) == ("selected", "cli", None)


def test_runtime_denial_or_missing_cli_auth_does_not_fallback():
    denied = _select(api_credentials_available=True, api_execution_authorized=False,
                     cli_execution_authorized=True)
    assert (denied.status, denied.transport, denied.fallback_reason) == (
        "blocked", "api", "api_execution_not_authorized")
    unauthenticated = _select(cli_authenticated=False)
    assert (unauthenticated.status, unauthenticated.fallback_reason) == (
        "blocked", "cli_authentication_unavailable")
    permission_denied = _select(api_credentials_available=True, api_permission_denied=True)
    assert (permission_denied.status, permission_denied.fallback_reason) == (
        "blocked", "api_permission_denied")


def test_auto_does_not_fallback_when_configured_api_transport_is_unavailable():
    config = {"providers": {"openai": {"transports": {
        "api": {"enabled": False, "default_model": "gpt-6-luna"},
        "cli": {"enabled": True, "default_model": "gpt-6-luna"},
    }}}}
    result = select_transport(config, mode="auto", provider="openai",
                              api_credentials_available=True, api_execution_authorized=True,
                              cli_available=True, cli_authenticated=True,
                              cli_execution_authorized=True)
    assert (result.status, result.transport, result.fallback_reason) == (
        "blocked", "api", "transport_not_configured")


def test_cross_provider_fallback_is_impossible():
    result = select_transport(CONFIG, mode="auto", provider="anthropic",
                              api_credentials_available=False, api_execution_authorized=False,
                              cli_available=True, cli_authenticated=True, cli_execution_authorized=True)
    assert result.status == "rejected"
    assert result.provider is None


def test_operator_provider_configuration_keeps_api_execution_disabled():
    import json
    from pathlib import Path

    config = json.loads((Path(__file__).resolve().parents[1] / "config/providers.json").read_text())
    result = select_transport(
        config,
        mode="api_only",
        provider="openai",
        api_credentials_available=True,
        api_execution_authorized=True,
        cli_available=False,
        cli_authenticated=False,
        cli_execution_authorized=False,
    )
    assert result.status == "blocked"
    assert (result.provider, result.transport) == ("openai", "api")
    assert result.fallback_reason == "transport_not_configured"


def test_production_selection_requires_enabled_provider_exact_model_and_cli_controls():
    from providers.selection import select_coding_transport
    from copy import deepcopy
    config=deepcopy(CONFIG)
    config['providers']['openai'].update(enabled=True,models={'gpt-6-luna':{}})
    def select(**kw):
        args=dict(mode='auto',provider='openai',model='gpt-6-luna',api_credentials_available=True,
                  api_execution_authorized=True,cli_available=True,cli_authenticated=True,
                  cli_execution_authorized=True);args.update(kw)
        return select_coding_transport(config,**args)
    assert select().transport=='cli'
    assert select(api_credentials_available=True).transport=='cli'
    assert select(mode='api_only').transport=='api'
    assert select(mode='api_only',api_execution_authorized=False).fallback_reason=='api_execution_not_authorized'
    assert select(mode='cli_only').transport=='cli'
    assert select(mode='cli_only',cli_available=False).fallback_reason=='cli_unavailable'
    assert select(mode='cli_only',cli_authenticated=False).fallback_reason=='cli_authentication_unavailable'
    assert select(mode='cli_only',cli_execution_authorized=False).fallback_reason=='cli_execution_not_authorized'
    assert select(provider='claude').status=='blocked'
    assert select(model='unapproved').status=='blocked'
    config['providers']['openai']['enabled']=False
    assert select().status=='blocked'


def test_subscription_default_is_cli_only_and_uses_canonical_cli_selection():
    from providers.selection import select_coding_transport
    from copy import deepcopy
    config=deepcopy(CONFIG)
    config['providers']['openai'].update(enabled=True,
        models={'subscription-default': {'billing_type':'subscription','transport_only':'cli'}},
        transports={'api':{'enabled':True,'default_model':'gpt-6-luna'},
                    'cli':{'enabled':True,'default_model':'subscription-default'}})
    common=dict(provider='openai',model='subscription-default',api_credentials_available=False,
                api_execution_authorized=False,cli_available=True,cli_authenticated=True,
                cli_execution_authorized=True)
    selected=select_coding_transport(config,mode='cli_only',**common)
    assert (selected.status,selected.transport,selected.model)==('selected','cli','subscription-default')
    denied=select_coding_transport(config,mode='api_only',**common)
    assert (denied.status,denied.transport,denied.fallback_reason)==('blocked','api','model_transport_mismatch')
