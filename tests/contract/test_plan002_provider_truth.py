"""PLAN-002 wire truth through real provider, Harness, and Control."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    InMemorySessionStore,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness import (
    Message,
    MessageRole,
    ProviderFailureKind,
    ProviderInvocationError,
    StopReason,
    ToolSpec,
)
from hydramind.harness.openai_compatible import OpenAICompatibleProvider
from hydramind.harness.routing import ModelRouter
from hydramind.orchestration import OrchestratorAgent
from hydramind.runtime_support import WorkflowToolProvider
from hydramind.tools import ToolExecutionResult, ToolRegistry


def response(message: dict[str, Any], finish: str | None = "stop") -> dict[str, Any]:
    return {"choices": [{"message": message, "finish_reason": finish}]}


TOOL = {
    "id": "call-probe",
    "type": "function",
    "function": {
        "name": "probe_touch",
        "arguments": "{}",
    },
}
INVALID = {
    "http200-error": {"error": {"message": "synthetic failure"}},
    "missing-choices": {},
    "empty-choices": {"choices": []},
    "missing-message": {"choices": [{"finish_reason": "stop"}]},
    "empty-final": response({"content": None}),
    "reasoning-only": response({"reasoning_content": "intermediate evidence"}),
    "missing-finish": response({"content": "unfinished"}, None),
    "unknown-finish": response({"content": "unfinished"}, "mystery"),
    "tool-finish-no-tool": response({"content": "unfinished"}, "tool_calls"),
    "stop-with-tool": response({"content": None, "tool_calls": [TOOL]}),
    "choices-object": {"choices": {}},
    "choices-string": {"choices": "invalid"},
    "choice-scalar": {"choices": [4]},
    "message-list": {"choices": [{"message": [], "finish_reason": "stop"}]},
    "message-scalar": {"choices": [{"message": 4, "finish_reason": "stop"}]},
    "content-number": response({"content": 4}),
    "content-object": response({"content": {"private": "not final"}}),
    "content-blank": response({"content": "   "}),
    "reasoning-number": response({"content": "final", "reasoning_content": 4}),
    "reasoning-object": response({"content": "final", "reasoning_content": {}}),
    "finish-number": {"choices": [{"message": {"content": "final"}, "finish_reason": 4}]},
    "role-user": response({"role": "user", "content": "not assistant output"}),
    "role-tool": response({"role": "tool", "content": "not assistant output"}),
    "role-system": response({"role": "system", "content": "not assistant output"}),
    "calls-object": response({"tool_calls": {}}, "tool_calls"),
    "call-scalar": response({"tool_calls": [4]}, "tool_calls"),
    "duplicate-call-id": response({"tool_calls": [TOOL, TOOL]}, "tool_calls"),
    "model-object": {**response({"content": "final"}), "model": {}},
    "usage-scalar": {**response({"content": "final"}), "usage": 1},
}
for field, values in {
    "id": (None, "", "  ", 4),
    "type": (None, "", "unsupported"),
    "function": (None, "", {}),
}.items():
    for index, value in enumerate(values):
        INVALID[f"call-{field}-{index}"] = response(
            {"tool_calls": [{**TOOL, field: value}]}, "tool_calls"
        )
for field, values in {
    "name": (None, "", "  ", 4),
    "arguments": (
        None,
        [],
        4,
        "",
        "not JSON",
        "null",
        "[]",
        "4",
        '{"nested":[NaN]}',
        '{"nested":{"n":Infinity}}',
        {"nested": [float("-inf")]},
    ),
}.items():
    for index, value in enumerate(values):
        INVALID[f"function-{field}-{index}"] = response(
            {"tool_calls": [{**TOOL, "function": {**TOOL["function"], field: value}}]}, "tool_calls"
        )


def make_provider(raw: dict[str, Any]) -> tuple[OpenAICompatibleProvider, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    async def transport(
        _url: str, _headers: dict[str, str], payload: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        calls.append(payload)
        return raw if len(calls) == 1 else response({"content": "real final answer"})

    return OpenAICompatibleProvider(
        router=ModelRouter.from_env({"GLM_API_KEY": "synthetic-only"}),
        transport=transport,
    ), calls


async def run_episode(raw: dict[str, Any]) -> dict[str, Any]:
    provider, calls = make_provider(raw)
    facts = await run_provider_episode(provider)
    return {**facts, "provider_calls": len(calls)}


async def run_provider_episode(provider: OpenAICompatibleProvider) -> dict[str, Any]:
    effects: list[str] = []
    registry = ToolRegistry()

    def touch(_arguments: Any, _context: Any) -> ToolExecutionResult:
        effects.append("touch")
        return ToolExecutionResult.ok("recorded")

    registry.register_function(
        name="probe.touch",
        description="count a local effect",
        input_schema={"type": "object"},
        handler=touch,
    )
    workflow = WorkflowBlueprint(
        name="p002-wire",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="executor",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"tools": ["probe.touch"]},
            ),
        ),
    )
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    agent = OrchestratorAgent(
        provider,
        control,
        workflow,
        tool_provider=WorkflowToolProvider(workflow, registry),
        tool_runner=registry,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    # A provider rejection is a runtime error, never an episode result
    # (ADR-0015 D6): it propagates and Control aborts the execution.
    raised: ProviderInvocationError | None = None
    decision = None
    try:
        decision = await agent.run_session(session.id)
    except ProviderInvocationError as exc:
        raised = exc
    stored = await service.get_session(session.id)
    node = stored.nodes["work"]
    attempt = node.latest_attempt()
    assert attempt is not None
    outcome = attempt.admitted_outcome
    gate = attempt.committed_gate_result
    return {
        "effects": effects,
        "decision": None if decision is None else decision.kind.value,
        "raised": None if raised is None else raised.failure.kind.value,
        "attempt": attempt.status.value,
        "session": stored.status.value,
        "node": node.status.value,
        "authorized": None
        if gate is None
        or outcome is None
        or not any(p.kind.value == "complete" for p in outcome.proposed_transitions)
        else gate.authorized_proposal_digest,
        "complete_proposals": []
        if outcome is None
        else [p.kind.value for p in outcome.proposed_transitions if p.kind.value == "complete"],
        "failure": None if outcome is None else outcome.failure.value,
        "proposals": []
        if outcome is None
        else [p.kind.value for p in outcome.proposed_transitions],
        "gate_recorded": gate is not None,
        "transition_authorizations": len(attempt.transition_authorizations),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("case", INVALID)
async def test_invalid_wire_never_becomes_success(case: str) -> None:
    facts = await run_episode(INVALID[case])
    assert facts["session"] != "completed", facts
    assert facts["node"] != "completed", facts
    assert facts["authorized"] is None, facts
    assert facts["complete_proposals"] == [], facts
    assert facts["effects"] == [], facts
    assert facts["provider_calls"] == 1, facts
    assert_aborted_by_response_failure(facts)


def assert_aborted_by_response_failure(facts: dict[str, Any]) -> None:
    """The rejection propagates; Control aborts and requeues, writing no result."""

    assert facts["raised"] == ProviderFailureKind.RESPONSE.value, facts
    assert facts["session"] == "running", facts
    assert facts["node"] == "queued", facts
    assert facts["attempt"] == "aborted", facts
    assert facts["proposals"] == [], facts
    assert not facts["gate_recorded"], facts
    assert facts["transition_authorizations"] == 0, facts


@pytest.mark.asyncio
@pytest.mark.parametrize("case", INVALID)
async def test_invalid_wire_has_nonretryable_response_failure(case: str) -> None:
    provider, calls = make_provider(INVALID[case])
    error = None
    try:
        await provider.complete([Message(role=MessageRole.USER, content="work")], role="executor")
    except ProviderInvocationError as exc:
        error = exc
    assert error is not None, f"{case}: malformed wire accepted after {len(calls)} call(s)"
    assert error.failure.kind is ProviderFailureKind.RESPONSE
    assert error.failure.retryable is False
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("with_tool", [False, True], ids=["text", "tool"])
async def test_length_does_not_authorize_success_or_downstream_tool(with_tool: bool) -> None:
    message: dict[str, Any] = {"content": "truncated"}
    if with_tool:
        message["tool_calls"] = [TOOL]
    facts = await run_episode(response(message, "length"))
    assert facts["effects"] == [], facts
    assert facts["session"] != "completed", facts
    assert facts["node"] != "completed", facts
    assert facts["authorized"] is None, facts
    assert facts["complete_proposals"] == [], facts
    assert facts["provider_calls"] == 1, facts


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_only", [False, True], ids=["text", "tool-only"])
async def test_valid_response_preserves_real_completion(tool_only: bool) -> None:
    raw = response({"content": "real final answer"})
    if tool_only:
        raw = response({"content": None, "tool_calls": [TOOL]}, "tool_calls")
    facts = await run_episode(raw)
    assert facts["session"] == "completed", facts
    assert facts["node"] == "completed", facts
    assert facts["provider_calls"] == (2 if tool_only else 1), facts
    assert facts["effects"] == (["touch"] if tool_only else []), facts


def make_http200_provider(
    body: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[OpenAICompatibleProvider, list[int]]:
    calls: list[int] = []

    def urlopen(*_args: Any, **_kwargs: Any) -> io.BytesIO:
        calls.append(1)
        return io.BytesIO(body)

    monkeypatch.setattr("hydramind.harness.openai_compatible.urllib.request.urlopen", urlopen)
    return OpenAICompatibleProvider(
        router=ModelRouter.from_env({"GLM_API_KEY": "synthetic-only"})
    ), calls


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"not JSON", b"[]", b"null", b"\xff"])
async def test_http200_invalid_json_is_response_failure(
    body: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, calls = make_http200_provider(body, monkeypatch)
    with pytest.raises(ProviderInvocationError) as excinfo:
        await provider.complete([Message(role=MessageRole.USER, content="work")], role="executor")
    assert excinfo.value.failure.kind is ProviderFailureKind.RESPONSE, excinfo.value.failure
    assert excinfo.value.failure.retryable is False
    assert len(calls) == 1


def decoder_rejection_body(case: str) -> bytes:
    wire = json.dumps(
        {
            **response({"content": None, "tool_calls": [TOOL]}, "tool_calls"),
            "model": "synthetic-private-response-value",
        }
    ).encode()
    rejected_value = b"9" * 5000 if case == "oversized-integer" else b"[" * 2000 + b"0" + b"]" * 2000
    return wire[:-1] + b', "usage": {"prompt_tokens": ' + rejected_value + b"}}"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["oversized-integer", "deep-array"])
async def test_http200_decoder_rejection_is_nonretryable_response_failure(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, calls = make_http200_provider(decoder_rejection_body(case), monkeypatch)
    with pytest.raises(ProviderInvocationError) as excinfo:
        await provider.complete([Message(role=MessageRole.USER, content="work")], role="executor")
    failure = excinfo.value.failure
    assert failure.kind is ProviderFailureKind.RESPONSE, failure
    assert failure.retryable is False
    assert failure.safe_message == "completion response body is not valid JSON"
    assert "synthetic-private-response-value" not in str(failure.trace_payload())
    decoded_error = excinfo.value.__cause__
    assert decoded_error is not None
    expected = ValueError if case == "oversized-integer" else RecursionError
    assert type(decoded_error.__cause__) is expected
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["oversized-integer", "deep-array"])
async def test_http200_decoder_rejection_never_becomes_success(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, calls = make_http200_provider(decoder_rejection_body(case), monkeypatch)
    facts = await run_provider_episode(provider)
    assert facts["session"] != "completed", facts
    assert facts["node"] != "completed", facts
    assert facts["authorized"] is None, facts
    assert facts["complete_proposals"] == [], facts
    assert facts["effects"] == [], facts
    assert_aborted_by_response_failure(facts)
    assert len(calls) == 1, facts


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [ValueError, RecursionError])
async def test_transport_rejection_is_not_reclassified_as_decoder_failure(
    error_type: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    error = error_type("synthetic transport failure")
    calls: list[int] = []

    def urlopen(*_args: Any, **_kwargs: Any) -> io.BytesIO:
        calls.append(1)
        raise error

    monkeypatch.setattr("hydramind.harness.openai_compatible.urllib.request.urlopen", urlopen)
    provider = OpenAICompatibleProvider(
        router=ModelRouter.from_env({"GLM_API_KEY": "synthetic-only"})
    )
    with pytest.raises(ProviderInvocationError) as excinfo:
        await provider.complete([Message(role=MessageRole.USER, content="work")], role="executor")
    assert excinfo.value.failure.kind is ProviderFailureKind.TRANSPORT
    assert excinfo.value.failure.retryable is True
    assert excinfo.value.__cause__ is error
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["stop", "end_turn", "tool_calls"])
async def test_valid_wire_preserves_reasoning_usage_model_and_tool_arguments(finish: str) -> None:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": "final text",
        "reasoning_content": "separate intermediate evidence",
    }
    if finish == "tool_calls":
        message.update(
            content=None,
            tool_calls=[
                {**TOOL, "function": {"name": "probe_touch", "arguments": '{"x":[1, true, null]}'}}
            ],
        )
    raw = {
        **response(message, finish),
        "model": "actual-vendor-model",
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 3,
            "cache_read_input_tokens": 4,
            "cache_creation_input_tokens": 2,
        },
    }
    provider, _ = make_provider(raw)
    result = await provider.complete(
        [Message(role=MessageRole.USER, content="work")],
        role="executor",
        tools=[ToolSpec(name="probe.touch", description="probe", input_schema={})],
    )
    assert result.reasoning_content == "separate intermediate evidence"
    assert result.model_id == "actual-vendor-model"
    assert result.provider_id == "glm"
    assert result.usage.input_tokens == 12
    assert result.usage.output_tokens == 3
    assert result.usage.cache_read_input_tokens == 4
    assert result.usage.cache_creation_input_tokens == 2
    if finish == "tool_calls":
        assert result.content == ""
        assert result.stop_reason is StopReason.TOOL_USE
        assert result.tool_calls[0].name == "probe.touch"
        assert result.tool_calls[0].arguments == {"x": [1, True, None]}
    else:
        assert result.content == "final text"
        assert result.stop_reason is StopReason.END_TURN


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["error-envelope", "usage", "arguments", "finish"])
async def test_response_failure_does_not_echo_wire_content(surface: str) -> None:
    secret = "synthetic-private-response-value"
    raw = {
        "error-envelope": {"error": {"message": secret, "token": secret}},
        "usage": {**response({"content": "final"}), "usage": {"prompt_tokens": secret}},
        "arguments": response(
            {"tool_calls": [{**TOOL, "function": {"name": "probe_touch", "arguments": secret}}]},
            "tool_calls",
        ),
        "finish": response({"content": "final"}, secret),
    }[surface]
    provider, _ = make_provider(raw)
    with pytest.raises(ProviderInvocationError) as excinfo:
        await provider.complete([Message(role=MessageRole.USER, content="work")], role="executor")
    assert secret not in str(excinfo.value)
    assert secret not in str(excinfo.value.failure.trace_payload())
