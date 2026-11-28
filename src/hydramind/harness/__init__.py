"""Model-provider substrate and vendor-agnostic wire types."""

from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    ModelHint,
    StopReason,
    StreamChunk,
    ToolCall,
    ToolResultBlock,
    ToolSpec,
    Usage,
)
from hydramind.harness.claude_sdk import ClaudeAgentSDKProvider
from hydramind.harness.factory import create_model_provider_from_env
from hydramind.harness.openai_compatible import OpenAICompatibleProvider
from hydramind.harness.provider import (
    LLMProvider,
    ModelProvider,
    ProviderFailure,
    ProviderFailureKind,
    ProviderInvocationError,
    ProviderRuntimeKind,
)
from hydramind.harness.routing import ModelRouter, ProviderProfile, RoleRoute, RouteRole

__all__ = [
    "ClaudeAgentSDKProvider",
    "InvocationResult",
    "LLMProvider",
    "Message",
    "MessageRole",
    "ModelHint",
    "ModelProvider",
    "ModelRouter",
    "OpenAICompatibleProvider",
    "ProviderFailure",
    "ProviderFailureKind",
    "ProviderInvocationError",
    "ProviderProfile",
    "ProviderRuntimeKind",
    "RoleRoute",
    "RouteRole",
    "StopReason",
    "StreamChunk",
    "ToolCall",
    "ToolResultBlock",
    "ToolSpec",
    "Usage",
    "create_model_provider_from_env",
]
