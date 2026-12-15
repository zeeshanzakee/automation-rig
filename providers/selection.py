"""Deterministic provider and transport selection before any dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class Selection:
    status: str
    provider: str | None = None
    transport: str | None = None
    model: str | None = None
    fallback_reason: str | None = None


def select_transport(
    config: Mapping[str, object], *, mode: str, provider: str,
    api_credentials_available: bool, api_execution_authorized: bool,
    cli_available: bool, cli_authenticated: bool, cli_execution_authorized: bool,
    api_permission_denied: bool = False,
) -> Selection:
    """Choose one configured transport; never invoke a provider or cross providers.

    Auto fallback is permitted only for pre-dispatch API unavailability. An
    unavailable CLI is reported as blocked, leaving security/budget decisions
    to the gateway and never triggering a second attempt.
    """
    if mode not in {"auto", "api_only", "cli_only"}:
        return Selection("rejected", fallback_reason="invalid_execution_mode")
    providers = config.get("providers")
    provider_spec = providers.get(provider) if isinstance(providers, Mapping) else None
    if not isinstance(provider_spec, Mapping):
        return Selection("rejected", fallback_reason="provider_unconfigured")
    transports = provider_spec.get("transports")
    transports = transports if isinstance(transports, Mapping) else {}

    def result(transport: str, fallback: str | None = None) -> Selection:
        spec = transports.get(transport)
        if not isinstance(spec, Mapping) or spec.get("enabled") is not True:
            return Selection("blocked", provider=provider, transport=transport, fallback_reason="transport_not_configured")
        model = spec.get("default_model")
        if not isinstance(model, str) or not model:
            return Selection("blocked", provider=provider, transport=transport, fallback_reason="model_unconfigured")
        return Selection("selected", provider=provider, transport=transport, model=model, fallback_reason=fallback)

    if mode in {"auto", "api_only"}:
        if api_permission_denied:
            return Selection("blocked", provider=provider, transport="api", fallback_reason="api_permission_denied")
        if api_credentials_available:
            if not api_execution_authorized:
                return Selection("blocked", provider=provider, transport="api", fallback_reason="api_execution_not_authorized")
            chosen = result("api")
            return chosen
        else:
            api_reason = "api_credentials_unavailable"
        if mode == "api_only":
            return Selection("blocked", provider=provider, transport="api", fallback_reason=api_reason)
    else:
        api_reason = "api_skipped_by_mode"

    if mode in {"auto", "cli_only"}:
        if not cli_available:
            return Selection("blocked", provider=provider, transport="cli", fallback_reason="cli_unavailable")
        if not cli_authenticated:
            return Selection("blocked", provider=provider, transport="cli", fallback_reason="cli_authentication_unavailable")
        if not cli_execution_authorized:
            return Selection("blocked", provider=provider, transport="cli", fallback_reason="cli_execution_not_authorized")
        return result("cli", fallback=api_reason if mode == "auto" else None)
    return Selection("blocked", provider=provider, transport="api", fallback_reason=api_reason)


def select_coding_transport(config, *, mode, provider, model,
                            api_credentials_available, api_execution_authorized,
                            cli_available=False, cli_authenticated=False,
                            cli_execution_authorized=False):
    """Select one configured route; CLI is never an implicit paid API fallback."""
    if mode not in {'auto','api_only','cli_only'}:
        return Selection('rejected',fallback_reason='invalid_execution_mode')
    spec=config.get('providers',{}).get(provider,{})
    if provider!='openai' or not spec.get('enabled'):
        return Selection('blocked',provider=provider,fallback_reason='provider_disabled_or_unconfigured')
    model_spec=spec.get('models',{}).get(model)
    if not isinstance(model_spec,Mapping) or model_spec.get('requires_separate_authorization'):
        return Selection('blocked',provider=provider,fallback_reason='model_unavailable_or_separate_authorization_required')
    transport_only=model_spec.get('transport_only')
    if transport_only not in (None,'api','cli'):
        return Selection('blocked',provider=provider,fallback_reason='model_transport_policy_invalid')
    if mode=='api_only' and transport_only=='cli':
        return Selection('blocked',provider=provider,transport='api',fallback_reason='model_transport_mismatch')
    if mode=='cli_only' and transport_only=='api':
        return Selection('blocked',provider=provider,transport='cli',fallback_reason='model_transport_mismatch')
    if mode in {'auto','api_only'} and not api_execution_authorized:
        return Selection('blocked',provider=provider,transport='api',fallback_reason='api_execution_not_authorized')
    if mode == "api_only":
        chosen = select_transport(config, mode="api_only", provider=provider,
            api_credentials_available=api_credentials_available,
            api_execution_authorized=api_execution_authorized,
            cli_available=False, cli_authenticated=False, cli_execution_authorized=False)
    else:
        # Coding dispatch does not auto-route to a metered API. The API route
        # requires an explicit api_only request and its own authorization.
        chosen = select_transport(config, mode="cli_only", provider=provider,
            api_credentials_available=False, api_execution_authorized=False,
            cli_available=cli_available, cli_authenticated=cli_authenticated,
            cli_execution_authorized=cli_execution_authorized)
    if chosen.status=='selected' and chosen.model!=model:
        return Selection('blocked',provider=provider,transport=chosen.transport,
                         fallback_reason='explicit_model_transport_mismatch')
    return chosen
