from __future__ import annotations

import json
from io import BytesIO

import pytest

from providers.openai_responses import (
    API_ORIGIN,
    INPUT_TOKENS_PATH,
    RESPONSES_PATH,
    OpenAIResponsesAdapter,
    ProviderResponseError,
    ProviderUnavailable,
)


SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}},
          "required": ["answer"], "additionalProperties": False}


class Response(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def test_responses_adapter_counts_then_generates_with_caps_and_no_tools():
    calls = []
    bodies = [
        {"input_tokens": 17},
        {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": '{"answer":"mock result"}'}]}],
         "usage": {"input_tokens": 17, "input_tokens_details": {"cached_tokens": 5},
                   "output_tokens": 9, "output_tokens_details": {"reasoning_tokens": 3}}},
    ]

    def opener(request, timeout):
        raw_request = request.data.decode("utf-8")
        calls.append((request.full_url, request.get_method(), json.loads(raw_request), timeout,
                      request.get_header("Authorization")))
        return Response(json.dumps(bodies.pop(0)).encode())

    adapter = OpenAIResponsesAdapter(api_key="test-secret", opener=opener)
    payload = {"input": {"prompt": "change code"}, "context_refs": [], "reason": "novel task",
               "edit_scope": ["src/example.py"], "output_schema": SCHEMA}
    assert adapter.count_input_tokens(payload, model="gpt-6-luna", timeout_seconds=20,
                                      output_schema=SCHEMA) == 17
    result = adapter.invoke(payload, model="gpt-6-luna", timeout_seconds=19, max_output_tokens=8,
                            idempotency_key="exec-1:1", cancellation_token="cancel-1")

    assert [call[0] for call in calls] == [API_ORIGIN + INPUT_TOKENS_PATH, API_ORIGIN + RESPONSES_PATH]
    assert all(call[1] == "POST" and call[4] == "Bearer test-secret" for call in calls)
    assert calls[1][2]["max_output_tokens"] == 8
    assert calls[1][2]["store"] is False
    assert "tools" not in calls[1][2] and "background" not in calls[1][2]
    assert result["output"] == {"answer": "mock result"}
    assert result["usage"] == {"input_tokens": 17, "cached_tokens": 5, "output_tokens": 9,
                               "reasoning_tokens": 3, "cost_amount": None, "cost_currency": None}


def test_adapter_requires_secret_without_exposing_it():
    adapter = OpenAIResponsesAdapter(api_key=None, opener=lambda *_a, **_kw: pytest.fail("must not call"))
    with pytest.raises(ProviderUnavailable, match="openai_api_key_unavailable"):
        adapter.count_input_tokens({"input": "x"}, model="gpt-6-luna", timeout_seconds=1,
                                   output_schema=SCHEMA)


def test_adapter_rejects_unapproved_destination_and_bad_token_count():
    with pytest.raises(ValueError, match="provider_destination_not_approved"):
        OpenAIResponsesAdapter(api_key="test-secret", base_url="https://example.invalid")
    adapter = OpenAIResponsesAdapter(api_key="test-secret",
        opener=lambda *_a, **_kw: Response(b'{"input_tokens":"unknown"}'))
    with pytest.raises(ProviderResponseError, match="provider_token_count_unavailable"):
        adapter.count_input_tokens({"input": "x"}, model="gpt-6-luna", timeout_seconds=1,
                                   output_schema=SCHEMA)


def test_adapter_rejects_malformed_provider_output():
    adapter = OpenAIResponsesAdapter(api_key="test-secret", opener=lambda *_a, **_kw: Response(b"bad json"))
    with pytest.raises(ProviderResponseError, match="provider_response_malformed"):
        adapter.count_input_tokens({"input": "x"}, model="gpt-6-luna", timeout_seconds=1,
                                   output_schema=SCHEMA)


def test_input_token_request_uses_configured_model_and_approved_endpoint():
    seen = []

    def opener(request, timeout):
        seen.append((request.full_url, json.loads(request.data), timeout))
        return Response(b'{"input_tokens":23}')

    adapter = OpenAIResponsesAdapter(api_key="test-secret", opener=opener)
    count = adapter.count_input_tokens(
        {"input": "bounded task", "context_refs": [], "reason": "test", "edit_scope": ["src/a.py"]},
        model="gpt-6.2-sol",
        timeout_seconds=11,
        output_schema=SCHEMA,
    )
    assert count == 23
    assert seen[0][0] == API_ORIGIN + INPUT_TOKENS_PATH
    assert seen[0][1]["model"] == "gpt-6.2-sol"
    assert seen[0][1]["text"]["format"]["schema"] == SCHEMA
    assert seen[0][2] == 11


def test_incomplete_response_preserves_usage_without_claiming_output():
    adapter = OpenAIResponsesAdapter(
        api_key="test-secret",
        opener=lambda *_a, **_kw: Response(json.dumps({
            "status": "incomplete",
            "output": [],
            "usage": {"input_tokens": 23, "output_tokens": 4},
        }).encode()),
    )
    result = adapter.invoke(
        {"input": "bounded task", "output_schema": SCHEMA},
        model="gpt-6-luna",
        timeout_seconds=7,
        max_output_tokens=5,
        idempotency_key="execution:1",
        cancellation_token="cancel-token",
    )
    assert result["outcome"] == "incomplete"
    assert result["output"] is None
    assert result["usage"]["input_tokens"] == 23
    assert result["usage"]["output_tokens"] == 4


def test_timeout_is_ambiguous_and_never_exposes_credentials():
    def timeout(*_args, **_kwargs):
        raise TimeoutError("test-secret transport detail")

    adapter = OpenAIResponsesAdapter(api_key="test-secret", opener=timeout)
    with pytest.raises(ProviderResponseError, match="provider_transport_outcome_unknown") as caught:
        adapter.count_input_tokens({"input": "x"}, model="gpt-6-luna", timeout_seconds=2,
                                   output_schema=SCHEMA)
    assert "test-secret" not in str(caught.value)


def test_structured_output_must_be_valid_json():
    payload = {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": "not-json"}]}],
        "usage": {"input_tokens": 3, "output_tokens": 2}}
    adapter = OpenAIResponsesAdapter(api_key="test-secret",
        opener=lambda *_a, **_kw: Response(json.dumps(payload).encode()))
    with pytest.raises(ProviderResponseError, match="provider_structured_output_malformed"):
        adapter.invoke({"input": "x", "output_schema": SCHEMA}, model="gpt-6-luna",
                       timeout_seconds=2, max_output_tokens=8, idempotency_key="run:1",
                       cancellation_token="cancel")


def test_default_opener_constructs_and_disables_redirects_without_any_request():
    from urllib.request import HTTPRedirectHandler
    from providers.openai_responses import _NoRedirect
    adapter=OpenAIResponsesAdapter(api_key='')
    handlers=adapter._opener.__self__.handlers
    assert any(isinstance(h,_NoRedirect) for h in handlers)
    assert not any(type(h) is HTTPRedirectHandler for h in handlers)
    assert _NoRedirect().redirect_request(None,None,302,'Found',{},'https://example.invalid') is None
    with pytest.raises(ProviderUnavailable,match='openai_api_key_unavailable'):
        adapter._headers()
