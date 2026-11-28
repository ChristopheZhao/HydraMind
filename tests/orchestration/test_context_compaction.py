"""P3 execution-harness context compaction tests."""

from __future__ import annotations

import pytest

from hydramind.control.episode_contracts import AgentExecutionTrace
from hydramind.harness import Message, MessageRole, StopReason, ToolCall, ToolResultBlock, ToolSpec
from hydramind.mas import AgentSpec
from hydramind.orchestration.execution_harness import (
    ContextCompactionRequest,
    ExecutionEpisodeRequest,
    ExecutionHarnessCapabilityError,
    ExecutionHarnessFeature,
    HydraMindExecutionHarness,
    ProviderExecutionHarnessRuntime,
    ToolRoundResult,
)
from hydramind.testing import MockProvider, ScriptedTurn


@pytest.mark.asyncio
async def test_compact_context_summarizes_older_messages_via_compactor_route() -> None:
    provider = MockProvider(
        scripted=[ScriptedTurn(content="- Decided on SQLite store\n- Wrote brief.md")]
    )
    runtime = ProviderExecutionHarnessRuntime(provider)
    assert runtime.capabilities.supports(ExecutionHarnessFeature.COMPACTION)

    messages = (
        Message(role=MessageRole.USER, content="A" * 400, name="user"),
        Message(role=MessageRole.ASSISTANT, content="B" * 400, name="worker"),
        Message(role=MessageRole.USER, content="keep-1"),
        Message(role=MessageRole.ASSISTANT, content="keep-2"),
    )
    result = await runtime.compact_context(
        ContextCompactionRequest(
            session_id="sess-compact",
            keep_last_n=2,
            messages=messages,
        )
    )

    assert result.session_id == "sess-compact"
    assert "SQLite store" in result.summary
    assert result.tokens_before > result.tokens_after > 0
    assert len(result.compacted_messages) == 3
    assert result.compacted_messages[0].name == "compactor"
    assert result.compacted_messages[1:] == messages[2:]
    assert len(provider.invocations) == 1
    assert provider.invocations[0]["role"] == "compactor"


@pytest.mark.asyncio
async def test_compact_context_noop_when_within_keep_last_n() -> None:
    provider = MockProvider()
    runtime = ProviderExecutionHarnessRuntime(provider)
    messages = (Message(role=MessageRole.USER, content="short"),)

    result = await runtime.compact_context(
        ContextCompactionRequest(
            session_id="sess-noop",
            keep_last_n=4,
            messages=messages,
        )
    )

    assert result.summary == ""
    assert result.compacted_messages == messages
    assert result.tokens_before == result.tokens_after
    assert provider.invocations == []


@pytest.mark.asyncio
async def test_compact_context_respects_disabled_capability_toggle() -> None:
    runtime = ProviderExecutionHarnessRuntime(MockProvider(), enable_compaction=False)
    assert not runtime.capabilities.supports(ExecutionHarnessFeature.COMPACTION)
    with pytest.raises(ExecutionHarnessCapabilityError, match="compaction"):
        await runtime.compact_context(ContextCompactionRequest(session_id="sess-off"))


@pytest.mark.asyncio
async def test_harness_auto_compacts_during_long_tool_loop_when_threshold_set() -> None:
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(ToolCall(id="c1", name="echo", arguments={"x": "1"}),),
                stop_reason=StopReason.TOOL_USE,
            ),
            # Compaction call (triggered after round 1 exceeds tiny threshold)
            ScriptedTurn(content="Compacted tool observation summary."),
            # Final turn after compaction
            ScriptedTurn(content="final compacted answer"),
        ]
    )
    harness = HydraMindExecutionHarness(
        provider=provider,
        max_tool_rounds=3,
        compact_threshold_tokens=20,
        compact_keep_last_n=1,
    )

    async def _exec_tools(
        calls: tuple[ToolCall, ...], *, round_no: int
    ) -> ToolRoundResult:
        del round_no
        return ToolRoundResult(
            tool_results=(
                ToolResultBlock(
                    tool_call_id=calls[0].id,
                    content="X" * 300,
                ),
            )
        )

    outcome = await harness.run_episode(
        ExecutionEpisodeRequest(
            agent=AgentSpec(id="worker", role="executor", tools=("echo",)),
            messages=(Message(role=MessageRole.USER, content="Y" * 200),),
            model_role="executor",
            tools=(ToolSpec(name="echo", description="echo", input_schema={}),),
            trace=AgentExecutionTrace(
                session_id="sess-auto",
                node_key="work",
                execution_id="att-1",
                trace_id="trace-1",
                assignment_id="assign-1",
            ),
            execute_tools=_exec_tools,
        )
    )

    assert outcome.invocation.content == "final compacted answer"
    assert len(provider.invocations) == 3
    assert provider.invocations[1]["role"] == "compactor"
    # Final model turn received compacted summary + intact ASSISTANT/TOOL pair (no orphan TOOL).
    final_messages = provider.invocations[2]["messages"]
    assert final_messages[0].name == "compactor"
    assert "Compacted tool observation summary." in final_messages[0].content
    assert final_messages[1].role is MessageRole.ASSISTANT
    assert len(final_messages[1].tool_calls) == 1
    assert final_messages[2].role is MessageRole.TOOL
    assert final_messages[2].tool_results[0].tool_call_id == "c1"


@pytest.mark.asyncio
async def test_compact_context_preserves_tool_pair_and_noops_when_uncompactable() -> None:
    provider = MockProvider(scripted=[ScriptedTurn(content="Prior turn summary.")])
    runtime = ProviderExecutionHarnessRuntime(provider)

    # 1. Backing up across a TOOL boundary keeps ASSISTANT(tool_calls) + TOOL together.
    messages_with_pair = (
        Message(role=MessageRole.USER, content="Initial user goal."),
        Message(
            role=MessageRole.ASSISTANT,
            content="",
            tool_calls=(ToolCall(id="c1", name="echo", arguments={"a": 1}),),
        ),
        Message(
            role=MessageRole.TOOL,
            tool_results=(ToolResultBlock(tool_call_id="c1", content="boom", is_error=True),),
        ),
    )
    res = await runtime.compact_context(
        ContextCompactionRequest(
            session_id="sess-pair",
            messages=messages_with_pair,
            keep_last_n=1,
        )
    )
    assert res.summary == "Prior turn summary."
    assert len(res.compacted_messages) == 3
    assert res.compacted_messages[0].name == "compactor"
    assert res.compacted_messages[1].role is MessageRole.ASSISTANT
    assert res.compacted_messages[2].role is MessageRole.TOOL

    # 2. If backing up reaches split_at == 0, return a clean no-op without calling provider.
    calls_before = len(provider.invocations)
    uncompactable = (
        Message(
            role=MessageRole.ASSISTANT,
            content="",
            tool_calls=(ToolCall(id="c2", name="echo", arguments={}),),
        ),
        Message(
            role=MessageRole.TOOL,
            tool_results=(ToolResultBlock(tool_call_id="c2", content="ok"),),
        ),
    )
    noop = await runtime.compact_context(
        ContextCompactionRequest(
            session_id="sess-noop",
            messages=uncompactable,
            keep_last_n=1,
        )
    )
    assert noop.summary == ""
    assert noop.compacted_messages == uncompactable
    assert len(provider.invocations) == calls_before
